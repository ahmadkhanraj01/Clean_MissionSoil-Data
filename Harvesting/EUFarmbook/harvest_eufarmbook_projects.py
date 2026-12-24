#!/usr/bin/env python3
"""
EU-FarmBook project harvester: Ingests Horizon Europe & Horizon 2020 projects
from EU-FarmBook DIRECTLY into the `harvest.projects` database table.
No intermediate JSON files — all data goes straight to DB.

Works seamlessly with:
  1. harvest_eufarmbook_projects.py        -> ingests all projects into harvest.projects
  2. harvest_cordis_project_metadata.py     -> enriches projects with CORDIS SPARQL metadata into harvest.items
  3. harvest_eufarmbook_contributions.py   -> harvests EU-FarmBook contributions directly into harvest.items

Usage:
  # Scrape live from EU-FarmBook and insert directly to DB:
  python harvest_eufarmbook_projects.py

  # Scrape only first N projects (for testing):
  python harvest_eufarmbook_projects.py --max 5

  # Show the browser window (for debugging selectors):
  python harvest_eufarmbook_projects.py --no-headless
"""

# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection, db_config  # noqa: E402,F401  (loads .env)
# --------------------------------------------------------------------------------------------
import sys, os, time, re, json, argparse
from pathlib import Path
from common.database import dbInit, dbQuery
from common.eufarmbook import USER_AGENT, PageUnavailable, last_page, open_page
from common.utils import report_shortfall, require_results
from psycopg2.extras import execute_values

GRANT_NUM_RE = re.compile(r"10\.3030/(\d+)")
PROJECT_LINK_RE = re.compile(r"/en/projects/([a-f0-9]{16,})")
BASE_URL = os.environ.get("EUFARMBOOK_BASE_URL", "https://eufarmbook.eu")   # a local server in tests
PROJECTS_URL = f"{BASE_URL}/en/projects"
RESULTS_RE = re.compile(r">\s*([\d.,]+)(?:\s|<!--.*?-->)*results\b")


def ensure_table():
    """Ensure harvest schema and projects table exist."""
    dbQuery("""
    CREATE SCHEMA IF NOT EXISTS harvest;
    CREATE TABLE IF NOT EXISTS harvest.projects (
        code character varying(99) NOT NULL,
        title text,
        funding character varying(99),
        website character varying(99),
        grantnr character varying(99) NOT NULL,
        source character varying(99)
    );
    ALTER TABLE harvest.projects ADD COLUMN IF NOT EXISTS eufarmbook_url text;
    CREATE UNIQUE INDEX IF NOT EXISTS idx_hrv_prj_grant_code ON harvest.projects (code, grantnr);
    """, hasoutput=False)


def get_best_grant(p):
    """
    Extract the most accurate CORDIS grant number.
    Handles:
      1. '10.3030/101000918'
      2. Plain numeric IDs: '101156076'
      3. Numeric IDs in CORDIS URL: 'https://cordis.europa.eu/project/id/227161'
      4. Known project corrections (e.g. BIKE -> 952872, LANDMARK -> 635201)
      5. Fallback for projects with '-' on EU-FarmBook (eufb-<hash>) so all 341 are preserved.
    """
    code = (p.get("title") or "").strip()
    gid = (p.get("grant_id") or "").strip()
    clink = (p.get("cordis_link") or "").strip()
    url = (p.get("eufarmbook_url") or "").strip()

    if code == "BIKE":
        return "952872"
    if "LANDMARK" in code:
        return "635201"

    # Pattern 1: 10.3030/(\d+)
    m1 = re.search(r"10\.3030/(\d+)", gid)
    if m1:
        return m1.group(1)

    # Pattern 2: Direct numeric grant_id
    m2 = re.search(r"^\d+$", gid)
    if m2:
        return m2.group(0)

    # Pattern 3: CORDIS link contains project id
    m3 = re.search(r"/project/id/(\d+)", clink)
    if m3:
        return m3.group(1)

    # Pattern 4: Fallback to EU-FarmBook project hash if EU-FarmBook displays '-'
    m4 = re.search(r"/projects/([a-f0-9]{10,})", url)
    if m4:
        return f"eufb-{m4.group(1)[:12]}"

    return None


def batch_insert_projects(projects):
    """Fast batch insert/update into harvest.projects in a single network round-trip."""
    rows = {}            # one row per key: PostgreSQL refuses to upsert the same row twice in one statement
    for p in projects:
        code = (p.get("title") or "").strip()[:99]
        title = (p.get("subtitle") or p.get("title") or "").strip()
        funding = (p.get("project_type") or "")[:99]
        website = (p.get("project_website") or "")[:99]
        eufarmbook_url = (p.get("eufarmbook_url") or "").strip()
        grantnr = get_best_grant(p)

        if code and grantnr:
            rows[(code, grantnr)] = (code, title, funding, website, grantnr, 'EU-FarmBook', eufarmbook_url)
    rows = list(rows.values())

    if not rows:
        return 0

    sql = """
        INSERT INTO harvest.projects
        (code, title, funding, website, grantnr, source, eufarmbook_url)
        VALUES %s
        ON CONFLICT (grantnr, code)
        DO UPDATE SET
            title = EXCLUDED.title,
            funding = EXCLUDED.funding,
            website = EXCLUDED.website,
            source = EXCLUDED.source,
            eufarmbook_url = EXCLUDED.eufarmbook_url
    """

    conn = dbInit()
    cur = conn.cursor()
    execute_values(cur, sql, rows)
    conn.commit()
    conn.close()

    return len(rows)





def collect_project_links(page, listing_url, max_projects=None):
    """(sorted project URLs, number of results the site says it has or None).

    Reads every page up to the last one in the pager. A page that does not load is retried by
    open_page and then reported: it is never taken for the end of the list."""
    links, total, last, page_num = set(), None, 1, 1
    while page_num <= last:
        url = listing_url if page_num == 1 else f"{listing_url}&page={page_num}"
        print(f"Fetching listing page {page_num}...")
        try:
            html = open_page(page, url, ready=PROJECT_LINK_RE.search)
        except PageUnavailable as e:
            print(f"Error on listing page {page_num}: {e}")
            if page_num == 1:
                break
        else:
            before = len(links)
            links.update(f"{BASE_URL}/en/projects/{h}" for h in PROJECT_LINK_RE.findall(html))
            last = max(last, last_page(html))
            m = RESULTS_RE.search(html)
            if m:
                total = int(re.sub(r"\D", "", m.group(1)))
            print(f"Collected {len(links)} links (+{len(links) - before}), page {page_num} of {last}")
        if max_projects and len(links) >= max_projects:
            break
        page_num += 1
    return sorted(links), total


def scrape_eufarmbook(project_types=("Horizon 2020", "Horizon Europe"), max_projects=None, headless=True):
    """Live harvest from EU-FarmBook website using Playwright."""
    from playwright.sync_api import sync_playwright
    from bs4 import BeautifulSoup
    from urllib.parse import quote

    listing_url = f"{PROJECTS_URL}?projectType={quote('_'.join(project_types))}"
    print(f"Connecting to EU-FarmBook: {listing_url}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        page = browser.new_page(user_agent=USER_AGENT)
        links, site_total = collect_project_links(page, listing_url, max_projects)

        print(f"Extracting details for {len(links)} projects...")
        all_items = []
        for i, url in enumerate(links, 1):
            if max_projects and i > max_projects:
                break
            try:
                soup = BeautifulSoup(open_page(page, url), "html.parser")

                h1 = soup.find("h1")
                code = h1.get_text(strip=True) if h1 else None
                nxt = h1.find_next(["p", "h2", "div"]) if h1 else None
                title = nxt.get_text(strip=True) if nxt else code

                grant_id = None
                grant_node = soup.find(string=re.compile(r"^\s*GRANT ID\s*$", re.I))
                if grant_node:
                    parent_text = grant_node.parent.find_next(string=True)
                    if parent_text:
                        grant_id = parent_text.strip()

                funding = "Horizon Europe"
                type_node = soup.find(string=re.compile(r"^\s*PROJECT TYPE\s*$", re.I))
                if type_node:
                    funding_text = type_node.parent.find_next(string=True)
                    if funding_text:
                        funding = funding_text.strip()

                website = None
                cordis_link = None
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    txt = a.get_text(strip=True).lower()
                    if "project website" in txt:
                        website = href
                    if "cordis" in txt or "cordis.europa.eu" in href:
                        cordis_link = href

                item = {
                    "eufarmbook_url": url,
                    "title": code,
                    "subtitle": title,
                    "project_type": funding,
                    "project_website": website,
                    "grant_id": grant_id,
                    "cordis_link": cordis_link
                }
                all_items.append(item)
                print(f"[{i}/{len(links)}] Parsed: {code}")
            except Exception as e:
                print(f"Error on {url}: {e}")

        browser.close()

    require_results(all_items, "EU-FarmBook projects scraped")

    # Insert directly to DB — no JSON file
    count = batch_insert_projects(all_items)
    if not max_projects:
        report_shortfall(count, site_total, "EU-FarmBook projects stored")
    print(f"Done! Scraped {len(all_items)} projects, inserted {count} directly to harvest.projects.")
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scrape EU-FarmBook projects and insert directly into harvest.projects.")
    parser.add_argument("--max", type=int, default=None, help="Max projects to scrape (for testing)")
    parser.add_argument("--no-headless", dest="headless", action="store_false", default=True,
                        help="Show browser window (useful for debugging)")
    args = parser.parse_args()

    ensure_table()
    scrape_eufarmbook(max_projects=args.max, headless=args.headless)
