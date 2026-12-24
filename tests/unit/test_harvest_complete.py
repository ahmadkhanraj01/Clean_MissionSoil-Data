"""HC1 to HC21: harvest steps 2, 3, 5 and 12 read the whole list and say so when they could not (2026-12-24)."""
import asyncio
import importlib.util
import json

import pytest

from common import eufarmbook as fb
from tests.conftest import ROOT

pytestmark = pytest.mark.unit


def load(path):
    spec = importlib.util.spec_from_file_location(path.split("/")[-1][:-3], ROOT / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def projects():
    return load("Harvesting/EUFarmbook/harvest_eufarmbook_projects.py")


@pytest.fixture(scope="module")
def contribs():
    return load("Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py")


@pytest.fixture(scope="module")
def cap():
    return load("Harvesting/EUCAP/harvest_eucap_projects.py")


@pytest.fixture(scope="module")
def practices():
    return load("Harmonize/insert_eucap_practices.py")


UNAVAILABLE = "<h1>Projects</h1><p>This page is temporarily unavailable</p>"


class FakePage:
    """Playwright page: `site` maps a URL to an HTML text or a list of (status, html), one per request."""

    def __init__(self, site):
        self.site, self.opened, self.html = site, [], ""

    def goto(self, url, **kw):
        self.opened.append(url)
        answer = self.site[url]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        status, self.html = answer if isinstance(answer, tuple) else (200, answer)
        return type("Response", (), {"status": status})()

    def content(self):
        return self.html


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(fb.time, "sleep", lambda s: None)


def pid(n):
    return f"{n:016x}"


def listing(ids, last, total=25):
    links = "".join(f'<a href="/en/projects/{pid(i)}">x</a>' for i in ids)
    pager = "".join(f'<a href="/en/projects?projectType=H&amp;page={n}">{n}</a>' for n in (2, last))
    return f"<h1>Projects</h1><p>2382 projects published</p><p>{total}<!-- --> results</p>{links}{pager}"


L = "https://eufarmbook.eu/en/projects?projectType=H"


def test_hc1_an_http_500_in_the_middle_does_not_end_the_project_list(projects):
    page = FakePage({L: listing(range(10), 3), f"{L}&page=2": [(500, UNAVAILABLE), (200, listing(range(10, 20), 3))],
                     f"{L}&page=3": listing(range(20, 25), 3)})
    links, total = projects.collect_project_links(page, L)
    assert len(links) == 25 and total == 25


def test_hc2_a_page_that_never_loads_is_reported_and_the_next_one_still_read(projects, capsys):
    page = FakePage({L: listing(range(10), 3), f"{L}&page=2": (500, UNAVAILABLE), f"{L}&page=3": listing(range(20, 25), 3)})
    links, total = projects.collect_project_links(page, L)
    assert len(links) == 15 and "Error on listing page 2" in capsys.readouterr().out
    assert page.opened.count(f"{L}&page=2") == 4


def test_hc3_error_pages_are_never_returned_as_content():
    with pytest.raises(fb.PageUnavailable, match="HTTP 500, page temporarily unavailable"):
        fb.open_page(FakePage({"u": (500, UNAVAILABLE)}), "u")
    with pytest.raises(fb.PageUnavailable, match="temporarily unavailable"):
        fb.open_page(FakePage({"u": (200, UNAVAILABLE)}), "u")


def test_hc4_the_bot_check_is_waited_for():
    class Slow(FakePage):
        def content(self):
            self.n = getattr(self, "n", 0) + 1
            return "Protected by EU-FarmBook BotStopper Anubis" if self.n < 4 else "<h1>\n<span>AIR</span></h1>"
    assert "AIR" in fb.open_page(Slow({"u": (403, "")}), "u")


def test_hc5_duplicate_projects_become_one_row(projects, monkeypatch):
    sent = []

    class Conn:
        def cursor(self): return None
        def commit(self): pass
        def close(self): pass
    monkeypatch.setattr(projects, "dbInit", Conn)
    monkeypatch.setattr(projects, "execute_values", lambda cur, sql, rows: sent.extend(rows))
    one = {"title": "AIR", "cordis_link": "https://cordis.europa.eu/project/id/123456", "eufarmbook_url": "u1"}
    assert projects.batch_insert_projects([one, dict(one, eufarmbook_url="u2")]) == 1 and len(sent) == 1


class FakeBrowsers:
    """playwright.chromium: counts the browsers started and the ones open at the same time."""

    def __init__(self):
        self.started = self.open = self.most = 0
        self.cookies, self.handlers, self.chromium = [], {}, self

    def launch(self, headless):
        self.started += 1; self.open += 1; self.most = max(self.most, self.open)
        self.connected = True
        return self

    def is_connected(self): return self.connected
    def close(self): self.open -= 1
    def new_context(self, user_agent, storage_state):
        self.cookies.append(storage_state); return self

    def new_page(self): return self
    def on(self, event, handler): self.handlers[event] = handler
    def storage_state(self): return "cookies"
    def goto(self, url, **kw): return url
    @property
    def context(self): return self


def test_hc20_the_browser_is_restarted_so_its_memory_cannot_fill_the_server():
    pw = FakeBrowsers()
    with fb.BrowserPage(pw, pages=40) as page:
        for i in range(100):
            assert page.goto(str(i)) == str(i)
        assert (pw.started, pw.most, pw.cookies) == (3, 1, [None, "cookies", "cookies"])
        pw.handlers["crash"](None); page.goto("after a crash")
        assert pw.started == 4
        pw.connected = False; page.goto("after the browser was killed")
        assert pw.started == 5
    assert pw.open == 0


# --- step 5
def crawl(contribs, site, known=(), max_new=1500, bad=()):
    stored, opened = [], []

    def list_page(url, n):
        opened.append((url, n))
        answer = site[url][n - 1]
        if answer is None:
            raise fb.PageUnavailable("HTTP 500")
        return answer, len(site[url])

    def read(cid, proj):
        return {"identifier": cid, "title": None if cid in bad else cid}
    done = contribs.crawl_contributions([{"title": u, "eufarmbook_url": u} for u in site], set(known), list_page,
                                        read, stored.extend, max_new=max_new)
    return done, [i["identifier"] for i in stored], opened


def test_hc6_all_pages_of_a_project_are_read_first_pages_first(contribs):
    done, stored, _ = crawl(contribs, {"big": [["a1", "a2"], ["a3"], ["a4"]], "small": [["b1"]], "none": [[]]})
    assert stored == ["a1", "a2", "b1", "a3", "a4"] and done["seen"] == 5 and not done["failed"]


def test_hc7_the_limit_stops_the_run_and_the_next_run_continues(contribs):
    site = {"big": [["a1", "a2"], ["a3"], ["a4"]], "small": [["b1"]]}
    done, first, _ = crawl(contribs, site, max_new=3)
    assert first == ["a1", "a2", "b1"] and done["limit"]
    done, second, _ = crawl(contribs, site, known=first, max_new=3)
    assert second == ["a3", "a4"] and not done["limit"] and done["new"] == 2


def test_hc21_a_slow_site_ends_the_run_normally_and_keeps_what_was_read(contribs, monkeypatch):
    clock = iter(range(0, 10**6, 1000))         # every look at the clock is 1,000 s later: 5 h = 18 looks
    monkeypatch.setattr(contribs.time, "monotonic", lambda: next(clock))
    ids = [f"a{i}" for i in range(50)]
    done, stored, _ = crawl(contribs, {"big": [ids], "next": [["b1"]]})
    assert done["limit"] == "5 hours" and stored == ids[:len(stored)] and 10 < len(stored) < 20


def test_hc8_a_page_without_a_title_is_not_stored(contribs, capsys):
    done, stored, _ = crawl(contribs, {"p": [["a1", "a2"]]}, bad=["a1"])
    assert stored == ["a2"] and done["failed"] == 1 and "Error on a1" in capsys.readouterr().out


def test_hc9_a_failed_list_page_does_not_hide_the_following_ones(contribs):
    done, stored, _ = crawl(contribs, {"p": [["a1"], None, ["a3"]], "q": [None]})
    assert stored == ["a1", "a3"] and done["failed"] == 2


def test_hc10_contribution_ids_and_last_page(contribs, monkeypatch):
    monkeypatch.setattr(contribs, "PAUSE", 0)
    c = "".join(f'<a href="/en/contributions/{pid(i)}">t</a><a href="/bg/projects/x/contributions?page=3">3</a>' for i in (1, 2, 1))
    page = FakePage({"P/contributions?page=2": "<h1>AIR</h1>" + c, "P/contributions": "<h1>AIR</h1>"})
    assert contribs.list_contributions(page, "P/", 2) == ([pid(1), pid(2)], 3)
    assert contribs.list_contributions(page, "P") == ([], 1)


# --- step 3
def test_hc11_projects_come_from_the_search_with_all_its_pages(cap, monkeypatch):
    pages = {0: ["a", "b"], 1: ["c", "d"], 2: ["e"]}

    async def fetch(client, url, retries=5, gate=None):
        if "/projects/search_en" in url:
            assert "main_funding_source%3Ah2020" in url
            links = "".join(f'<a href="/projects/{s}_en">x</a>' for s in pages[int(url.rsplit("=", 1)[1])])
            return f'<main>{links}</main><a href="?page=2">3</a>'
        return None if url.endswith("/d_en") else f"<h1>Title of {url[-4]}</h1><dl><dt>Project acronym</dt><dd>AC{url[-4]}</dd></dl>"

    async def no_sleep(s): pass
    monkeypatch.setattr(cap.portal, "fetch_with_retry", fetch)
    monkeypatch.setattr(cap.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(cap, "load_pa_lookup", dict)
    got, found = asyncio.run(cap.scrape_projects())
    assert found == 5 and [p["acronym"] for p in got] == ["ACa", "ACb", "ACc", "ACe"]


def test_hc12_a_broken_search_fails_the_step(cap, monkeypatch):
    async def broken(*a, **k): raise cap.portal.ListingBroken("same page")
    async def no_sleep(s): pass
    monkeypatch.setattr(cap.portal, "discover_project_urls", broken)
    monkeypatch.setattr(cap.asyncio, "sleep", no_sleep)
    with pytest.raises(SystemExit) as e:
        asyncio.run(cap.scrape_projects())
    assert e.value.code == 1


def test_hc13_grant_number_from_the_cordis_link(cap):
    p = cap.parse_project_page('<h1>T</h1><dl><dt>Project acronym</dt><dd>FORSAID</dd></dl>'
                               '<a href="https://cordis.europa.eu/project/id/101134200">CORDIS</a>', "u")
    assert (p["acronym"], p["grant_number"]) == ("FORSAID", "101134200") and p["cordis_url"].endswith("101134200")


@pytest.mark.parametrize("title,name", [
    ("PoshBee: Pan-european assessment of bees", "PoshBee"),
    ("DiverIMPACTS - Diversification through Rotation", "DiverIMPACTS"),
    ("COllaborative lAnd-Sea inTegrAtion pLatform (COASTAL)", "COASTAL"),
    ("Crop diversification and low-input farming across Europe: from practitioners", None),
    ("Shared Innovation Space for Sustainable Productivity of Grasslands in Europe", None),
    # seen in the live run of 2026-12-24
    ("NEWBIE  New Entrant netWork: Business models for Innovation (1 of 2)", "NEWBIE"),
    ("SUWANU EUROPE- Network for effective knowledge transfer (2 of 2)", "SUWANU EUROPE"),
    ("Boosting RurAl Bioeconomy Networks following multi-actor approaCHES - BRANCHES", "BRANCHES"),
    ("Innovative solutions for FAIRer dairy value CHAINs’ — ‘FAIRCHAIN", "FAIRCHAIN"),
    ("CLEARFARM Co-designed welfare monitoring platform", "CLEARFARM"),
    ("SMARTCHAIN (Towards Innovation - driven and smart solutions)", "SMARTCHAIN"),
    ("SMART agriculture for innovative vegetable crop PROTECTion", None),
    ("BIOMASS VALORIZATION FOR SUSTAINABLE FIBER MATERIALS", None)])
def test_hc14_name_from_title(cap, title, name):
    assert cap.name_from_title(title) == (name or title[:99])


def test_hc15_a_project_uses_the_row_that_already_exists(cap):
    existing = [("Inno4Grass", "727368", "Shared Innovation Space for Sustainable Productivity of Grasslands in Europe"),
                ("AgriLink", "727577", "x"), ("EuroSheep", "eufb-1", ""), ("Fliara", "eufb-2", "")]
    p = [{"title": "Shared innovation space for sustainable productivity of grasslands in Europe", "url": "1"},
         {"title": "Other", "acronym": "AGRILINK", "grant_number": "727577", "url": "2"},
         {"title": "EuroSheep: European network", "url": "3"},
         {"title": "Shared Innovation Space", "url": "4"},                     # only part of the title: not the same project
         {"title": "New one", "acronym": "NEW", "grant_number": "999999", "url": "5"},
         {"title": "x", "acronym": "FLIARA", "grant_number": "101084234", "url": "6"}]    # EU-FarmBook had no number
    cap.assign_keys(p, existing)
    keys = [(x["code"], x["grantnr"]) for x in p]
    assert keys[:3] == [("Inno4Grass", "727368"), ("AgriLink", "727577"), ("EuroSheep", "eufb-1")]
    assert keys[3][0] == "Shared Innovation Space" and keys[3][1].startswith("eucap-") and keys[4] == ("NEW", "999999")
    assert keys[5] == ("Fliara", "101084234")


def test_hc17_the_abstracts_file_is_believed_only_when_the_title_agrees(cap):
    def resolve(title, acronym):
        return cap.resolve_project_identifiers({"title": title, "url": "u"},
                                               {"u": {"grant": "838711", "acronym": acronym, "cordis": ""}})["grant_number"]
    assert resolve("INCREdible - Innovation Networks of Cork - Cork iNet", "iNet") == ""
    assert resolve("Fork-to-farm agent-based simulation tool", "AGENT") == ""
    assert resolve("SheepNet : SHaring Expertise", "SheepNet") == "838711"


def test_hc18_the_row_with_the_same_spelling_is_used(cap):
    p = [{"title": "Linking soil", "acronym": "BIOservicES", "grant_number": "101112374", "url": "1"}]
    cap.assign_keys(p, [("BIOservisES", "101112374", ""), ("BIOservicES", "101112374", "")])
    assert p[0]["code"] == "BIOservicES"


def test_hc19_long_titles_that_differ_at_the_start_or_end_are_one_project(cap):
    t = "Soil biodiversity enhancement in European agroecosystems to promote their stability"
    p = [{"title": f"SoildiverAgro-{t}", "url": "1"}, {"title": t + " and resilience", "url": "2"},
         {"title": "Soil biodiversity enhancement in forests", "url": "3"},
         {"title": "SoildiverAgro-Soil life in other words", "url": "4"}]
    cap.assign_keys(p, [("SoildiverAgro", "817819", t)])
    assert [x["grantnr"][:6] for x in p] == ["817819", "817819", "eucap-", "817819"]


# --- step 12
def test_hc16_abstracts_are_linked_by_project_page_then_by_acronym(practices, cap, tmp_path):
    f = tmp_path / "eucap_projects.json"
    cap.save_project_map([{"url": "u1", "code": "Inno4Grass"}], f)
    assert cap.save_project_map([{"url": "u2", "code": "Gone"}], f) == 2          # earlier pages stay
    conn = type("C", (), {"cursor": lambda self: None})()
    for project_map, expected in ((practices.load_project_map(f), ["i4g", "smart", "i4g", None]),
                                  (practices.load_project_map(tmp_path / "missing.json"), [None, "smart", None, None])):
        ins = practices.PracticeInserter(conn, project_map)
        ins.projects_by_acronym = {"inno4grass": "i4g", "smart": "smart"}
        items = [{"project_url": "u1"}, {"project_url": "u2", "project_acronym": "SMART"},
                 {"project_url": "u1", "project_acronym": "SMARTER"}, {"project_url": "u3"}]
        assert [ins.find_project(i) for i in items] == expected
    assert json.loads(f.read_text())["u1"] == "Inno4Grass"
