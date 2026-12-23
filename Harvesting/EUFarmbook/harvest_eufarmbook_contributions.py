#!/usr/bin/env python3
"""
EU-FarmBook contributions harvester: for every project already ingested into
`harvest.projects` (by harvest_eufarmbook_projects.py), visits that project's
Contributions tab on EU-FarmBook, collects every contribution, opens each
contribution's detail page, and extracts structured fields.

Inserts contributions DIRECTLY into `harvest.items` — no JSON files at any stage.
Projects are loaded from harvest.projects table (DB), not from any file.

Usage:
  # Scrape all projects and insert contributions directly to DB:
  python harvest_eufarmbook_contributions.py

  # Scrape only first N projects (useful for testing):
  python harvest_eufarmbook_contributions.py --max-projects 3

  # Show the browser window (for debugging selectors):
  python harvest_eufarmbook_contributions.py --no-headless

  # Repair the creation date of contributions already in harvest.items (no browser; dry run
  # unless --commit). Before 2026-12-18 "Oct 31, 2023" was split at the comma and only "Oct 31"
  # was stored, so the harmonizer found no date for any EU-FarmBook contribution.
  python harvest_eufarmbook_contributions.py --fix-dates [--commit]

Creation date: from the contribution API's "creationDate" (ISO), else the page's CREATED ON text
parsed as a date; stored as YYYY-MM-DD in resultobject.dateCreated and the `date` column, which
the harmonizer (step 11) uses as publication_date.
"""

# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection, db_config  # noqa: E402,F401  (loads .env)
# --------------------------------------------------------------------------------------------
import sys, os, time, re, json, argparse, hashlib, requests
from pathlib import Path
from datetime import datetime
from typing import Optional
from common.database import dbInit
from common.utils import require_results
from psycopg2.extras import execute_values


BASE_URL = os.environ.get("EUFARMBOOK_BASE_URL", "https://eufarmbook.eu")   # a local server in tests
CONTRIB_LINK_RE = re.compile(r"/en/contributions/([a-f0-9]{16,})")
PROJECT_LINK_RE = re.compile(r"/en/projects/([a-f0-9]{16,})")

SOURCE_NAME = "EUFARMBOOK"

INSERT_SQL = """
    INSERT INTO harvest.items
        (identifier, identifiertype, uri, resultobject, resulttype,
         itemtype, title, source, project, date, hash)
    VALUES %s
    ON CONFLICT (hash) DO UPDATE SET
        resultobject = EXCLUDED.resultobject,
        resulttype   = EXCLUDED.resulttype,
        date         = COALESCE(EXCLUDED.date, harvest.items.date)
"""
# `date` was not updated on conflict before 2026-12-18, so a re-harvest kept the old "Oct 31"
# there, and the harmonizer takes publication_date from it.

# the page-level tags describe the contribution itself; "creationDate" also appears for the related
# contributions listed further down the page (the contribution's own comes first)
_DATE_IN_API = (re.compile(r'article:published_time\\?"\s*,\s*\\?"content\\?"\s*:\s*\\?"(\d{4}-\d{2}-\d{2})'),
                re.compile(r'datePublished\\?"\s*:\s*\\?"(\d{4}-\d{2}-\d{2})'),
                re.compile(r'creationDate\\?"\s*:\s*\\?"\$?D?(\d{4}-\d{2}-\d{2})'))
_DATE_FORMATS = ("%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y")


def api_creation_date(api_text: str) -> Optional[str]:
    """The contribution's date from /api/contributions/<id>, a Next.js page (escaped JSON inside), as
    YYYY-MM-DD: its article:published_time meta tag, else its JSON-LD datePublished, else the first
    creationDate (the contribution's own). All three are the CREATED ON date of the page."""
    for rx in _DATE_IN_API:
        m = rx.search(api_text or "")
        if m:
            return m.group(1)
    return None


def same_day(stored: Optional[str], iso: str) -> bool:
    """Does the date found agree with what was stored before ("Oct 31" -> 10-31)? True when the stored
    text has no month and day to compare."""
    s = re.sub(r"[,\s]+", " ", str(stored or "")).strip()
    for fmt in ("%b %d", "%B %d", "%d %b", "%d %B"):
        try:
            d = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return iso[5:] == f"{d.month:02d}-{d.day:02d}"
    return True


def parse_created_on(text) -> Optional[str]:
    """The page's CREATED ON value ("Oct 31, 2023", "31 October 2023", "2023-10-31") as YYYY-MM-DD.
    None when there is no year: "Oct 31" alone is not a date."""
    if isinstance(text, list):
        text = " ".join(str(x) for x in text)
    s = re.sub(r"[,\s]+", " ", str(text or "")).strip()
    s = re.sub(r"^(\d{4}-\d{2}-\d{2})T.*$", r"\1", s)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def fetch_api_text(contrib_id: str, timeout: int = 10) -> str:
    """The contribution API answer ('' on failure). Plain HTTP: this endpoint has no bot check. It answers
    HTTP 404 with the contribution's full page (checked 2026-12-18), so the body is read whatever the
    status: before, `if api_resp.ok` meant neither the file link nor the date was ever taken from it."""
    try:
        r = requests.get(f"{BASE_URL}/api/contributions/{contrib_id}", headers={"User-Agent": "Mozilla/5.0"},
                         timeout=timeout)
        return r.text if contrib_id in r.text else ""
    except requests.exceptions.RequestException as e:
        print(f"    API call failed for {contrib_id}: {e}")
        return ""


def to_schema_org(contrib: dict) -> dict:
    """
    Convert a raw EU-FarmBook contribution dict into a schema.org-shaped JSON
    object. process.py routes resulttype='schema.org' to
    import_metadata('schema-org', txt), which expects this shape.
    """
    authors = contrib.get("authors") or []
    if isinstance(authors, str):
        authors = [authors]

    keywords = contrib.get("keywords") or []
    if isinstance(keywords, str):
        keywords = [keywords]

    schema = {
        "@context": "https://schema.org",
        "@type":    "CreativeWork",
        "identifier": contrib.get("identifier") or contrib.get("doi", ""),
        "@id":        contrib.get("doi") or contrib.get("identifier", ""),
        "url":        contrib.get("doi"),
        "name":       contrib.get("title"),
        "description": contrib.get("description"),
        "keywords":   keywords,
        "inLanguage": contrib.get("language"),
        "dateCreated": contrib.get("creation_date"),
        "license":    contrib.get("license"),
        "contentUrl": contrib.get("file_type_link"),
        "about":      contrib.get("purpose"),
        "spatialCoverage": contrib.get("location"),
    }

    res_type = contrib.get("resource_type")
    if res_type:
        schema["additionalType"] = res_type
        schema["genre"]          = res_type
        schema["resource_type"]  = res_type

    if authors:
        schema["author"] = [
            {"@type": "Person", "name": a} for a in authors
        ]

    return {k: v for k, v in schema.items() if v not in (None, [], "")}


def insert_contributions_to_db(contributions: list) -> int:
    """
    Batch-insert a list of raw contribution dicts into harvest.items
    as schema.org JSON in a single DB round-trip.
    Returns the number of rows inserted/updated.
    """
    rows = []
    for contrib in contributions:
        identifier = contrib.get("identifier") or contrib.get("doi", "")
        if not identifier:
            continue

        schema_obj = to_schema_org(contrib)
        h = hashlib.md5(f"{identifier}{SOURCE_NAME}".encode()).hexdigest()

        rows.append((
            identifier,
            "eufarmbook_id",
            contrib.get("doi"),
            json.dumps(schema_obj, ensure_ascii=False),  # resultobject
            "schema.org",                                # resulttype
            contrib.get("resource_type") or "contribution",  # itemtype
            contrib.get("title"),
            SOURCE_NAME,
            contrib.get("project_grantnr"),              # links to parent project
            contrib.get("creation_date"),
            h,
        ))

    if not rows:
        return 0

    conn = dbInit()
    cur = conn.cursor()
    execute_values(cur, INSERT_SQL, rows)
    conn.commit()
    conn.close()
    return len(rows)



def load_projects_from_db():
    """Load all EU-FarmBook projects from harvest.projects table."""
    conn = dbInit()
    with conn.cursor() as cur:
        cur.execute("""
            SELECT code, grantnr, coalesce(nullif(eufarmbook_url, ''), website) AS project_url
            FROM harvest.projects
            WHERE source = 'EU-FarmBook'
              AND coalesce(nullif(eufarmbook_url, ''), website, '') != ''
            ORDER BY grantnr
        """)
        rows = cur.fetchall()
    conn.close()

    projects = [
        {
            "title":        r[0],
            "grant_number": r[1],
            "eufarmbook_url": r[2],
        }
        for r in rows
    ]
    print(f"Loaded {len(projects)} EU-FarmBook projects from harvest.projects")
    return projects


def scrape_eufarmbook_contributions(projects, max_projects=None, headless=True):
    """Live harvest: for each project, collect + parse all its contributions."""
    from playwright.sync_api import sync_playwright
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin

    def safe_content(page):
        for _ in range(5):
            try:
                return page.content()
            except Exception:
                time.sleep(0.5)
        return page.content()

    def wait_past_anubis(page, timeout_s=30, expect_text=None):
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            content = safe_content(page)
            if "Protected by EU-FarmBook BotStopper" not in content and "Anubis" not in content:
                if expect_text is None or expect_text in content:
                    return True
            time.sleep(0.8)
        return False

    def values_after_label(soup, label, split=True):
        """Find a label like 'AUTHORS' / 'PURPOSE' by visible text and
        return ALL following values as a list. Handles both cases:
        - multiple separate tagged elements (like Keywords)
        - one comma-separated text node (e.g. "Andrea Marescotti, Matteo
          Mengoni, Giovanni Belletti") which gets split into a real list."""
        node = soup.find(string=re.compile(rf"^\s*{re.escape(label)}\s*$", re.I))
        if not node:
            return []
        label_tag = node.find_parent(["div", "span", "dt", "p"]) or node.parent
        container = label_tag.find_next_sibling() if label_tag else None
        if not container:
            return []
        raw_values = [v.strip() for v in container.stripped_strings if v.strip()]
        if not split:                       # a date: "Oct 31, 2023" is one value, not two
            return raw_values
        # split any comma-separated entries into individual values
        values = []
        for v in raw_values:
            values.extend([part.strip() for part in v.split(",") if part.strip()])
        return values

    def text_after_label(soup, label):
        """Single-value convenience wrapper around values_after_label."""
        vals = values_after_label(soup, label)
        return vals[0] if vals else None

    def one_or_list(values):
        """Per request: single value stays a plain string, multiple values
        become a list."""
        if not values:
            return None
        if len(values) == 1:
            return values[0]
        return values
    def get_view_button_link(page):
        """
        The 'View document' / 'View slideshow/presentation' / 'View image'
        button is JS-driven (no static href in the DOM) - so instead of
        parsing HTML, we click it and capture where it actually navigates:
        either a new browser tab opens (most common for file viewers), or
        the current page's URL changes in place.
        """
        try:
            btn = page.locator(
                "button:has-text('View'), a:has-text('View')"
            ).first
            if btn.count() == 0:
                return None
 
            context = page.context
            before_url = page.url
 
            try:
                with context.expect_page(timeout=5000) as new_page_info:
                    btn.click(timeout=5000)
                new_page = new_page_info.value
                new_page.wait_for_load_state("domcontentloaded", timeout=10000)
                link = new_page.url
                new_page.close()
                return link
            except Exception:
                # no new tab opened - maybe it navigated the same tab instead
                page.wait_for_timeout(1500)
                after_url = page.url
                if after_url != before_url:
                    link = after_url
                    page.go_back(wait_until="domcontentloaded", timeout=10000)
                    return link
        except Exception:
            pass
        return None
    all_contributions = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        page = browser.new_page(
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/124.0.0.0 Safari/537.36")
        )

        projects_to_process = projects[:max_projects] if max_projects else projects

        for pi, proj in enumerate(projects_to_process, 1):
            proj_url = proj.get("eufarmbook_url") or proj.get("website") or ""
            proj_title = proj.get("title") or proj.get("code") or proj_url
            if not proj_url:
                continue
            contributions_url = proj_url.rstrip('/') + '/contributions'
            project_contributions = []  # per-project batch for direct DB insert
            print(f"[{pi}/{len(projects_to_process)}] Project: {proj_title}")

            try:
                page.goto(contributions_url, wait_until="domcontentloaded", timeout=30000)
                wait_past_anubis(page)
            except Exception as e:
                print(f"  Failed to open contributions page: {e}")
                continue

            links = set()
            stable_rounds = 0
            while stable_rounds < 3:
                soup = BeautifulSoup(safe_content(page), "html.parser")
                before = len(links)
                for a in soup.find_all("a", href=True):
                    m = CONTRIB_LINK_RE.search(a["href"])
                    if m:
                        links.add(urljoin(BASE_URL, "/en/contributions/" + m.group(1)))
                if len(links) == before:
                    stable_rounds += 1
                else:
                    stable_rounds = 0
                page.mouse.wheel(0, 3000)
                time.sleep(1.0)

            print(f"  Found {len(links)} contributions")

            for ci, link in enumerate(sorted(links), 1):
                try:
                    page.goto(link, wait_until="domcontentloaded", timeout=30000)
                    wait_past_anubis(page)
                    soup = BeautifulSoup(safe_content(page), "html.parser")

                    contrib_id = link.rstrip('/').split('/')[-1]

                    # Get file URL (and the creation date) directly from the REST API
                    file_type_link = None
                    api_text = fetch_api_text(contrib_id)
                    # extract files[].src S3 URL from Next.js escaped JSON
                    src_matches = re.findall(r'https://ugent-dict-farmbook[^ "\\]+', api_text)
                    if src_matches:
                        file_type_link = src_matches[0]

                    h1 = soup.find("h1")
                    title = h1.get_text(strip=True) if h1 else None

                    desc_heading = soup.find(
                        string=re.compile(r"^\s*Detail description\s*$", re.I))
                    description = None
                    if desc_heading:
                        # Collect text from every sibling paragraph/element
                        # after the heading, stopping once we hit the next
                        # section heading (e.g. an image, or the info panel).
                        # This handles descriptions split across multiple
                        # <p> tags instead of just one.
                        heading_tag = desc_heading.find_parent(["h1", "h2", "h3", "h4"])
                        parts = []
                        if heading_tag:
                            for sib in heading_tag.find_next_siblings():
                                if sib.name in ["h1", "h2", "h3", "h4"]:
                                    break
                                if sib.name == "img":
                                    break
                                txt = sib.get_text(" ", strip=True)
                                if txt:
                                    parts.append(txt)
                                # stop once we've collected a reasonable
                                # amount and hit a non-text container (like
                                # the image gallery below the description)
                                if sib.find("img"):
                                    break
                        description = " ".join(parts).strip() or None

                    project_name = None
                    proj_link_tag = soup.find("a", href=PROJECT_LINK_RE)
                    if proj_link_tag:
                        project_name = proj_link_tag.get_text(strip=True)
                    project_id = proj.get("grant_id")
                    project_grantnr=proj.get("grant_number")

                    location = text_after_label(soup, "LOCATION")
                    language = text_after_label(soup, "ORIGIN LANGUAGE")
                    created_on = values_after_label(soup, "CREATED ON", split=False)
                    creation_date = (api_creation_date(api_text) or parse_created_on(created_on)
                                     or (" ".join(created_on) or None))
                    authors = values_after_label(soup, "AUTHORS")
                    purpose = values_after_label(soup, "PURPOSE")

                    file_type = text_after_label(soup, "FILE TYPE")
                    license_ = text_after_label(soup, "LICENSE")

                    keywords = []
                    kw_heading = soup.find(string=re.compile(r"^\s*KEYWORDS\s*$", re.I))
                    if kw_heading:
                        kw_container = kw_heading.find_next(["div", "ul"])
                        if kw_container:
                            keywords = [
                                t.strip() for t in kw_container.stripped_strings
                                if t.strip()
                            ]

                    file_type_link = None
                    file_url_pattern = re.compile(
                        r"(s3\.ugent\.be|knowledge-object|\.pdf($|\?)|\.docx?($|\?)|"
                        r"\.pptx?($|\?)|\.mp4($|\?)|\.jpg($|\?)|\.jpeg($|\?)|\.png($|\?))",
                        re.I)
                    candidates = []
                    for tag in soup.find_all(["a", "button"]):
                        for attr in ["href", "data-href", "data-url", "data-file",
                                     "data-src", "data-download-url"]:
                            val = tag.get(attr)
                            if val:
                                candidates.append(val)
                    for val in candidates:
                        if file_url_pattern.search(val):
                            file_type_link = urljoin(BASE_URL, val)
                            break
                    if not file_type_link:
                        for a_tag in soup.find_all("a", href=True):
                            if "download" in a_tag.get_text(" ", strip=True).lower():
                                file_type_link = urljoin(BASE_URL, a_tag["href"])
                                break
 
                    # Fallback: the "View document"/"View slideshow"/"View image"
                    # button has no static href - it's JS-driven. Actually click
                    # it and capture where it navigates.
                    if not file_type_link:
                        file_type_link = get_view_button_link(page)


                    item = {
                        "identifier": contrib_id,
                        "doi": link,
                        "title": title,
                        "description": description,
                        "location": location,
                        "language": language,
                        "keywords": keywords,
                        "creation_date": creation_date,
                        "authors": authors,
                        "purpose": purpose,
                        "resource_type": file_type,
                        "file_type_link": file_type_link,
                        "license": license_,
                        "source": SOURCE_NAME,
                        "project": project_name or proj_title,
                        "project_id": project_id,
                        "project_grantnr": project_grantnr,
                    }
                    all_contributions.append(item)
                    project_contributions.append(item)
                    print(f"    [{ci}/{len(links)}] {title}")

                except Exception as e:
                    print(f"    Error on {link}: {e}")

                time.sleep(1.0)

            # --- Insert this project's contributions directly to DB ---
            if project_contributions:
                n_inserted = insert_contributions_to_db(project_contributions)
                print(f"  ✅ Inserted {n_inserted}/{len(project_contributions)} contributions to harvest.items")

        browser.close()

    total = len(all_contributions)
    require_results(total, "EU-FarmBook contributions scraped")
    print(f"Done! Scraped {total} contributions, all inserted directly to harvest.items.")
    return total


def fix_dates(commit: bool) -> int:
    """Repair dateCreated / date of contributions already in harvest.items from the API, without a
    browser. Only rows whose date does not start with a year; nothing else is changed."""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""SELECT hash, identifier, date, resultobject FROM harvest.items
                   WHERE source = %s AND resulttype = 'schema.org' AND coalesce(date, '') !~ '^[0-9]{4}'
                   ORDER BY identifier""", (SOURCE_NAME,))
    rows = cur.fetchall()
    conn.rollback()
    conn.close()                                # no transaction held open during the HTTP requests
    print(f"{len(rows)} {SOURCE_NAME} items without a usable date")
    updates, missed, disagree = [], [], []
    for i, (h, ident, old, robj) in enumerate(rows, 1):
        new = api_creation_date(fetch_api_text(ident, timeout=30))
        time.sleep(float(os.environ.get("EUFARMBOOK_PACE", "1.0")))
        if not new:
            missed.append(ident)
            continue
        if not same_day(old, new):              # not the date the page showed before: leave it
            disagree.append(f"{ident} ({old!r} vs {new})")
            continue
        obj = json.loads(robj) if isinstance(robj, str) else (robj or {})
        obj["dateCreated"] = new
        updates.append((h, new, json.dumps(obj, ensure_ascii=False)))
        if i <= 5 or i % 25 == 0:
            print(f"  [{i}/{len(rows)}] {ident}: {old!r} -> {new}")
    print(f"Dates found: {len(updates)}; not found: {len(missed)}" + (f" ({', '.join(missed[:5])} ...)" if missed else ""))
    if disagree:
        print(f"Left out, month/day differ from the stored value: {len(disagree)}: {'; '.join(disagree[:5])}")
    if not commit:
        print("DRY RUN: nothing written. Use --fix-dates --commit to apply.")
        return 0
    conn = get_connection()
    cur = conn.cursor()
    execute_values(cur, """UPDATE harvest.items h SET date = u.d, resultobject = u.robj
                           FROM (VALUES %s) AS u(hash, d, robj) WHERE h.hash = u.hash""", updates, page_size=500)
    conn.commit()
    conn.close()
    print(f"COMMITTED: {len(updates)} items updated.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Scrape EU-FarmBook contributions and insert directly into harvest.items (no JSON).")
    parser.add_argument("--max-projects", type=int, default=None,
                        help="Max number of projects to scrape (for testing)")
    parser.add_argument("--no-headless", dest="headless", action="store_false", default=True,
                        help="Show the browser window (useful for debugging selectors)")
    parser.add_argument("--fix-dates", action="store_true",
                        help="Only repair the creation date of contributions already in harvest.items, from the API "
                             "(no browser). Dry run unless --commit")
    parser.add_argument("--commit", action="store_true", help="With --fix-dates: write")
    args = parser.parse_args()
    if args.fix_dates:
        sys.exit(fix_dates(args.commit))

    projects = load_projects_from_db()
    if not projects:
        print("No EU-FarmBook projects found in harvest.projects. Run harvest_eufarmbook_projects.py first.")
        sys.exit(1)
    scrape_eufarmbook_contributions(projects, max_projects=args.max_projects, headless=args.headless)