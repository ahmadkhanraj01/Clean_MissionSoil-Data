"""Shared test setup. Tests never read stage or dev credentials."""
import csv
import difflib
import importlib.util
import io
import json
import pathlib
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CODE_DIRS = ["Harvesting", "Harmonize", "Augmentation", "Migration", "Pipeline", "common", "deploy"]


class LocalApi:
    """Small in-process HTTP server that replays synthetic API replies.

    Nothing here is real stage/dev data: tests put their own documents in
    ``solr_docs`` / ``crossref`` / ``datacite`` / ``openaire``.
    """

    def __init__(self):
        self.solr_docs = []
        self.solr_fail_from = None      # answer HTTP 500 from this offset on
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
        self.crossref_works_url = ""
        self.openalex_works_url = ""
        self.datacite_works_url = ""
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

    def _list_reply(self, api, path, query):
        """Crossref / OpenAlex list endpoints (filter=doi:a,doi:b / doi:a|b), built from the
        same per-DOI tables. A non-200 entry makes the whole list request answer that status."""
        flt = (query.get("filter") or [""])[0]
        if path == "/crossref-works":
            dois = [p[len("doi:"):] for p in flt.split(",") if p.startswith("doi:")]
            table = api.crossref
        elif path == "/datacite-works":
            dois = re.findall(r'doi:"([^"]+)"', (query.get("query") or [""])[0])
            table = api.datacite
        else:
            dois = flt[len("doi:"):].split("|") if flt.startswith("doi:") else []
            table = api.openalex
        hits = [(d, table[d]) for d in dois if d in table]
        bad = [int(e.get("status", 200)) for _, e in hits if int(e.get("status", 200)) != 200]
        if bad:
            self._reply(bad[0], {"error": "recorded status"})
            return
        if path == "/crossref-works":
            items = [dict(DOI=d, **{k: v for k, v in (e.get("body", {}).get("message") or {}).items()
                                    if k == "abstract"}) for d, e in hits]
            self._reply(200, {"message": {"items": items}})
        elif path == "/datacite-works":
            data = [dict(e.get("body", {}).get("data") or {}, id=d) for d, e in hits]
            self._reply(200, {"data": data})
        else:
            results = [{"doi": "https://doi.org/" + d,
                        "abstract_inverted_index": e.get("body", {}).get("abstract_inverted_index")} for d, e in hits]
            self._reply(200, {"results": results})

    def do_POST(self):
        api = self.server.api
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        api.requests.append(("POST", self.path, payload))
        if urlsplit(self.path).path.rstrip("/") == "/solr":
            docs = api.solr_docs
            offset = int(payload.get("offset") or 0)
            limit = int(payload.get("limit") or len(docs) or 1)
            if api.solr_fail_from is not None and offset >= api.solr_fail_from:
                self._reply(500, {"error": "recorded failure"})
                return
            self._reply(200, {"response": {"numFound": len(docs), "docs": docs[offset:offset + limit]}})
            return
        self._reply(404, {"error": "not found"})

    def do_GET(self):
        api = self.server.api
        parsed = urlsplit(self.path)
        path = parsed.path
        api.requests.append(("GET", self.path, dict(parse_qs(parsed.query))))
        if path.rstrip("/") in ("/crossref-works", "/openalex-works", "/datacite-works"):
            self._list_reply(api, path.rstrip("/"), parse_qs(parsed.query))
            return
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
    api.crossref_works_url = api.base + "/crossref-works"
    api.openalex_works_url = api.base + "/openalex-works"
    api.datacite_works_url = api.base + "/datacite-works"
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
