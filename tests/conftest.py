"""Shared test setup. Tests never read stage or dev credentials."""
import csv
import difflib
import importlib.util
import io
import json
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CODE_DIRS = ["Harvesting", "Harmonize", "Augmentation", "Migration", "Pipeline", "common"]


class LocalApi:
    """Small in-process HTTP server that replays synthetic API replies.

    Nothing here is real stage/dev data: tests put their own documents in
    ``solr_docs`` / ``crossref`` / ``datacite`` / ``openaire``.
    """

    def __init__(self):
        self.solr_docs = []
        self.crossref = {}
        self.datacite = {}
        self.openalex = {}
        self.openaire = []
        self.requests = []
        self.base = ""
        self.solr_url = ""
        self.crossref_template = ""
        self.datacite_template = ""
        self.openalex_template = ""
        self.openaire_url = ""


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):          # keep the test output quiet
        pass

    def _reply(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        api = self.server.api
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        api.requests.append(("POST", self.path, payload))
        if urlsplit(self.path).path.rstrip("/") == "/solr":
            docs = api.solr_docs
            offset = int(payload.get("offset") or 0)
            limit = int(payload.get("limit") or len(docs) or 1)
            self._reply(200, {"response": {"numFound": len(docs), "docs": docs[offset:offset + limit]}})
            return
        self._reply(404, {"error": "not found"})

    def do_GET(self):
        api = self.server.api
        parsed = urlsplit(self.path)
        path = parsed.path
        api.requests.append(("GET", self.path, dict(parse_qs(parsed.query))))
        for prefix, table in (("/crossref/", api.crossref), ("/datacite/", api.datacite),
                              ("/openalex/", api.openalex)):
            if path.startswith(prefix):
                doi = path[len(prefix):]
                entry = table.get(doi)
                if entry is None:
                    self._reply(404, {"error": "not found"})
                else:
                    self._reply(int(entry.get("status", 200)), entry.get("body", {}))
                return
        if path.rstrip("/") == "/openaire":
            title = (parse_qs(parsed.query).get("mainTitle") or [""])[0]
            hits = [r for r in api.openaire if r.get("mainTitle") == title]
            self._reply(200, {"results": hits})
            return
        self._reply(404, {"error": "not found"})


@pytest.fixture
def local_api():
    """A throwaway local API server; pass its URLs through the environment overrides."""
    api = LocalApi()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.api = api
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    api.base = f"http://127.0.0.1:{server.server_port}"
    api.solr_url = api.base + "/solr"
    api.crossref_template = api.base + "/crossref/{doi}"
    api.datacite_template = api.base + "/datacite/{doi}"
    api.openalex_template = api.base + "/openalex/{doi}"
    api.openaire_url = api.base + "/openaire"
    try:
        yield api
    finally:
        server.shutdown()
        server.server_close()


def pytest_addoption(parser):
    parser.addoption("--update-golden", action="store_true", default=False,
                     help="rewrite tests/golden/ from the current run instead of comparing")


class Golden:
    """Compare a step's output with a file under tests/golden/.

    ``pytest --update-golden`` rewrites the files. A mismatch shows a unified diff.
    CSV rows are sorted by every field, so database row order cannot make a test flaky.
    """

    def __init__(self, update):
        self.dir = ROOT / "tests" / "golden"
        self.update = update

    def _compare(self, name, text):
        path = self.dir / name
        text = text.rstrip("\n") + "\n"
        if self.update:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            return
        expected = path.read_text(encoding="utf-8") if path.exists() else ""
        if expected != text:
            diff = "".join(difflib.unified_diff(
                expected.splitlines(True), text.splitlines(True),
                fromfile=f"golden/{name} (expected)", tofile=f"golden/{name} (current)"))
            pytest.fail(f"{name} differs from the golden file "
                        f"(run `pytest --update-golden` to accept it):\n{diff}")

    def text(self, name, text):
        self._compare(name, text)

    def json(self, name, obj):
        self._compare(name, json.dumps(obj, indent=2, sort_keys=True, default=str))

    def csv(self, name, rows):
        buf = io.StringIO()
        if rows:
            fields = list(rows[0])
            writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(sorted(rows, key=lambda r: tuple(str(r.get(k, "")) for k in fields)))
        self._compare(name, buf.getvalue())


@pytest.fixture
def golden(request):
    return Golden(request.config.getoption("--update-golden"))


@pytest.fixture(scope="session")
def root():
    return ROOT


@pytest.fixture(scope="session")
def runner():
    """Pipeline/run_pipeline.py as a module (importing it opens no connection)."""
    spec = importlib.util.spec_from_file_location("run_pipeline", ROOT / "Pipeline" / "run_pipeline.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
