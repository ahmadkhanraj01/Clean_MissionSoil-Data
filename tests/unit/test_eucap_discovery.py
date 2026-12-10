"""EC1 to EC8: EU CAP practice-abstract crawler (step 6) without the network.
Discovery stop rule, the shared 429 cooldown and the batched saves."""
import asyncio
import importlib.util
import json
import re

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def ec():
    spec = importlib.util.spec_from_file_location(
        "harvest_eucap_practice_abstracts", ROOT / "Harvesting/EUCAP/harvest_eucap_practice_abstracts.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def listing(projects, last_page=620):
    """A synthetic search page: some project links, the pager and a social-media link."""
    links = "".join(f'<a href="/projects/{p}_en">{p}</a>' for p in projects)
    return (f'<html><body><main>{links}<a href="/projects/practice-abstracts/x_en">pa</a></main>'
            f'<nav><a href="?page=1">2</a><a href="?page={last_page}">last</a></nav>'
            f'<a href="https://social-media.example/?page=9999">share</a></body></html>')


def fake_fetch(pages):
    """pages: {page number: list of project slugs}; pages not listed repeat the last real page."""
    fetched = []
    last = max(pages)

    async def fetch(client, url, retries=5, gate=None):
        n = int(re.search(r"page=(\d+)", url)[1])
        fetched.append(n)
        return listing(pages.get(n, pages[last]))
    return fetch, fetched


def test_ec1_discovery_stops_when_pages_bring_nothing_new(ec, monkeypatch):
    """The pager claims 621 pages (as on 2026-12-03); only pages 0-4 hold projects."""
    pages = {n: [f"p{n}-{i}" for i in range(10)] for n in range(5)}
    fetch, fetched = fake_fetch(pages)
    monkeypatch.setattr(ec, "fetch_with_retry", fetch)
    slugs = asyncio.run(ec.discover_project_urls(None, page_delay=0, concurrency=3))
    assert slugs == [f"/projects/p{n}-{i}_en" for n in range(5) for i in range(10)]
    assert max(fetched) < 9           # stopped right after two pages without new projects, not at 620


def test_ec2_a_failed_page_does_not_end_discovery(ec, monkeypatch):
    pages = {n: [f"p{n}"] for n in range(6)}
    fetch, fetched = fake_fetch(pages)

    async def flaky(client, url, retries=5, gate=None):
        if url.endswith("page=2") or url.endswith("page=3"):
            fetched.append(int(url.rsplit("=", 1)[1]))
            return None               # two failures in a row must not look like "the end"
        return await fetch(client, url)
    monkeypatch.setattr(ec, "fetch_with_retry", flaky)
    slugs = asyncio.run(ec.discover_project_urls(None, page_delay=0, concurrency=2))
    assert "/projects/p5_en" in slugs


def test_ec3_max_projects_still_limits(ec, monkeypatch):
    pages = {n: [f"p{n}-{i}" for i in range(10)] for n in range(5)}
    fetch, _ = fake_fetch(pages)
    monkeypatch.setattr(ec, "fetch_with_retry", fetch)
    slugs = asyncio.run(ec.discover_project_urls(None, max_projects=15, page_delay=0))
    assert len(slugs) == 15


def test_ec4_a_429_pauses_every_worker(ec):
    async def scenario():
        gate = ec.RateGate()
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        gate.pause(0.2)
        await asyncio.gather(gate.wait(), gate.wait())
        return loop.time() - t0
    assert asyncio.run(scenario()) >= 0.19


def test_ec5_output_is_saved_in_batches_and_at_the_end(ec, monkeypatch, tmp_path):
    saves = []
    monkeypatch.setattr(ec, "save_output", lambda path, data: saves.append(len(data)))

    async def fetch(client, url, retries=5, gate=None):
        return "<html></html>"
    monkeypatch.setattr(ec, "fetch_with_retry", fetch)
    monkeypatch.setattr(ec, "parse_project_and_practice_abstracts",
                        lambda html, url, db: [{"project_url": url, "id": url}])
    slugs = [f"/projects/p{i}_en" for i in range(25)]
    out = asyncio.run(ec.crawl_all_projects_sequentially(slugs, [], tmp_path / "o.json",
                                                         request_delay=0, concurrency=4, save_every=10))
    assert len(out) == 25
    assert saves == [10, 20, 25]      # two batch saves, one final save


def test_ec6_resume_skips_projects_already_in_the_file(ec, monkeypatch, tmp_path):
    out = tmp_path / "o.json"
    out.write_text(json.dumps([{"project_url": ec.BASE_URL + "/projects/p0_en", "id": "old"}]))
    asked = []

    async def fetch(client, url, retries=5, gate=None):
        asked.append(url)
        return "<html></html>"
    monkeypatch.setattr(ec, "fetch_with_retry", fetch)
    monkeypatch.setattr(ec, "parse_project_and_practice_abstracts",
                        lambda html, url, db: [{"project_url": url, "id": url}])
    res = asyncio.run(ec.crawl_all_projects_sequentially(["/projects/p0_en", "/projects/p1_en"], [], out,
                                                         request_delay=0))
    assert asked == [ec.BASE_URL + "/projects/p1_en"]
    assert len(json.loads(out.read_text())) == len(res) == 2


def test_ec7_failed_pages_get_one_more_pass_at_the_end(ec, monkeypatch, tmp_path):
    tries = {}

    async def fetch(client, url, retries=5, gate=None):
        tries[url] = tries.get(url, 0) + 1
        if url.endswith("p1_en") and tries[url] == 1:
            return None                       # gave up in the main pass (e.g. 429 storm)
        if url.endswith("p2_en"):
            return None                       # fails both passes
        return "<html></html>"
    monkeypatch.setattr(ec, "fetch_with_retry", fetch)
    monkeypatch.setattr(ec, "save_output", lambda path, data: None)
    monkeypatch.setattr(ec, "parse_project_and_practice_abstracts",
                        lambda html, url, db: [{"project_url": url, "id": url}])
    out = asyncio.run(ec.crawl_all_projects_sequentially(
        ["/projects/p0_en", "/projects/p1_en", "/projects/p2_en"], [], tmp_path / "o.json",
        request_delay=0, retry_pause=0))
    assert sorted(x["project_url"].rsplit("/", 1)[1] for x in out) == ["p0_en", "p1_en"]
    assert tries[ec.BASE_URL + "/projects/p2_en"] == 2


def test_ec8_a_listing_that_repeats_page_0_is_reported_not_crawled(ec, monkeypatch):
    """2026-12-10: the portal ignored filter and page; every page was page 0 (pager: 621 pages)."""
    fetched = []

    async def fetch(client, url, retries=5, gate=None):
        fetched.append(url)
        return listing([f"same-{i}" for i in range(10)])
    monkeypatch.setattr(ec, "fetch_with_retry", fetch)
    with pytest.raises(ec.ListingBroken):
        asyncio.run(ec.discover_project_urls(None, page_delay=0))
    assert len(fetched) == 2          # page 0 and page 1, nothing more
