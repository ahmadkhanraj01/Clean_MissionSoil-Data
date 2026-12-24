#!/usr/bin/env python3
"""
harvest_eucap_projects.py (pipeline step 3)

Horizon 2020 / Horizon Europe projects of the EU CAP Network -> harvest.projects.
1. Finds the projects with the same search, paging and rate limits as step 6
   (harvest_eucap_practice_abstracts.py), then reads every project page.
2. Resolves acronym, grant number and CORDIS URL (resolve_project_identifiers, assign_keys).
3. Upserts harvest.projects. A project another step already stored keeps its row; only empty fields are filled.
4. Writes data/eucap_projects.json (project page -> project code), which step 12 uses to link the
   practice abstracts, because many pages show no acronym.

CORDIS metadata (harvest.items) is step 4's work, for every grant number in harvest.projects.

Usage:
  python harvest_eucap_projects.py                      # live scrape
  python harvest_eucap_projects.py --dry-run --limit 5  # rolls back
  python harvest_eucap_projects.py --seed-json FILE     # projects from a file instead of the site
"""

# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection, db_config  # noqa: E402,F401  (loads .env)
# --------------------------------------------------------------------------------------------
import asyncio
import os
import sys
import re
import json
import random
import hashlib
import argparse
import logging
from typing import Any, Dict, List, Optional, Tuple
from pathlib import Path

import httpx
import psycopg2
from psycopg2.extras import execute_values
from bs4 import BeautifulSoup

from common.utils import report_shortfall, require_results
sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
import harvest_eucap_practice_abstracts as portal  # noqa: E402  (discovery, rate limits)

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("harvest_eucap_projects")

# Environment is loaded by common.db (repo-root .env); data files live in <repo>/data

DEFAULT_HOST     = os.getenv("DB_HOST") or os.getenv("POSTGRES_HOST")
DEFAULT_PORT     = int(os.getenv("DB_PORT") or os.getenv("POSTGRES_PORT") or 5432)
DEFAULT_DBNAME   = os.getenv("DB_NAME") or os.getenv("POSTGRES_DB")
DEFAULT_USER     = os.getenv("DB_USER") or os.getenv("POSTGRES_USER")
DEFAULT_PASSWORD = os.getenv("DB_PASSWORD") or os.getenv("POSTGRES_PASSWORD")

PROJECT_MAP_PATH = DATA_DIR / "eucap_projects.json"
SOURCE = "EU CAP Network"
CONCURRENCY = 6         # project pages fetched at once

# Authoritative CORDIS Grant ID & Acronym mappings for EU CAP projects
SUPPLEMENTAL_MAPPING = {
    "PLAID Peer-to-Peer learning:accessing innovation through demonstration": {
        "acronym": "PLAID", "grant": "727388", "cordis": "https://cordis.europa.eu/project/id/727388"
    },
    "Strengthening Organic Farming Competitiveness Via Organic Seeds Breeding Production and Availability   ORGAFARM": {
        "acronym": "LIVESEED", "grant": "727230", "cordis": "https://cordis.europa.eu/project/id/727230"
    },
    "Best markets for the exploitation of innovative sustainable food packaging solutions": {
        "acronym": "MYPACK", "grant": "774265", "cordis": "https://cordis.europa.eu/project/id/774265"
    },
    "Sino-EU Soil Observatory for intelligent Land Use Management": {
        "acronym": "SIEUSOIL", "grant": "818346", "cordis": "https://cordis.europa.eu/project/id/818346"
    },
    "TECH4EFFECT - Knowledge and Technologies for Effective Wood Procurement": {
        "acronym": "TECH4EFFECT", "grant": "720757", "cordis": "https://cordis.europa.eu/project/id/720757"
    },
    "Pro-Enrich: Development of novel functional proteins and bioactive ingredients from rapeseed, olive, tomato and citrus fruit side streams.": {
        "acronym": "Pro-Enrich", "grant": "792050", "cordis": "https://cordis.europa.eu/project/id/792050"
    },
    "SUSFERT - Sustainable, multifunctional fertilisers for plant phosphorus and iron supply fitting into existing production process.": {
        "acronym": "SUSFERT", "grant": "792021", "cordis": "https://cordis.europa.eu/project/id/792021"
    },
    "EcoStack - Stacking of ecosystem services: mechanisms and interactions for optimal crop protection, pollination enhancement, and productivity": {
        "acronym": "EcoStack", "grant": "773554", "cordis": "https://cordis.europa.eu/project/id/773554"
    },
    "Organic Farming Innovations Network Europe": {
        "acronym": "OH-FINE", "grant": "101183127", "cordis": "https://cordis.europa.eu/project/id/101183127"
    },
    "Waste Avoidance Strategies for Environmental Sustainability": {
        "acronym": "WASTEWISE", "grant": "101181915", "cordis": "https://cordis.europa.eu/project/id/101181915"
    },
    "FORest PEATland ecosystem assessment and targeted management for enhanced carbon sequestration, biodiversity and water quality": {
        "acronym": "ForPeat", "grant": "101219060", "cordis": "https://cordis.europa.eu/project/id/101219060"
    },
    "Accelerating collection and use of soil health information using AI technology to support the Soil Deal for Europe and EU Soil Observatory": {
        "acronym": "AI4SoilHealth", "grant": "101086179", "cordis": "https://cordis.europa.eu/project/id/101086179"
    },
    "UpSCALing Efficient alternatives for contentious InpuTs in organic farming": {
        "acronym": "SCALE-it", "grant": "101181496", "cordis": "https://cordis.europa.eu/project/id/101181496"
    },
    "Minor Root & Tuber Crops Fostering Agrobiodiversity & Ecosystem Services": {
        "acronym": "ROTATES", "grant": "101181532", "cordis": "https://cordis.europa.eu/project/id/101181532"
    },
    "COMBATTING DIET RELATED NON-COMMUNICABLE DISEASE THROUGH ENHANCED SURVEILLANCE": {
        "acronym": "CoDiet", "grant": "101084642", "cordis": "https://cordis.europa.eu/project/id/101084642"
    },
    "AGRI4POL- Promoting sustainable agriculture for pollinators": {
        "acronym": "AGRI4POL", "grant": "101181146", "cordis": "https://cordis.europa.eu/project/id/101181146"
    },
    "EU-FarmBook": {
        "acronym": "EU-FarmBook", "grant": "101060382", "cordis": "https://cordis.europa.eu/project/id/101060382"
    },
    "FOODMISSION: Engaging citizens as agents of change for sustainable food system transition with a novel gamified educational citizen science platform": {
        "acronym": "FOODMISSION", "grant": "101181774", "cordis": "https://cordis.europa.eu/project/id/101181774"
    },
    "VIROPLANT- VIROME NGS ANALYSIS OF PESTS AND PATHOGENS FOR PLANT PROTECTION": {
        "acronym": "VIROPLANT", "grant": "773567", "cordis": "https://cordis.europa.eu/project/id/773567"
    },
    "AGROinLOG - Demonstration of innovative integrated biomass logistics centres for the Agro-industry sector in Europe": {
        "acronym": "AGROinLOG", "grant": "727961", "cordis": "https://cordis.europa.eu/project/id/727961"
    },
    "Best4Soil": {
        "acronym": "BEST4SOIL", "grant": "817696", "cordis": "https://cordis.europa.eu/project/id/817696"
    },
    "SheepNet : SHaring Expertise and Experience towards sheep Productivity through NETworking (2 of 2)": {
        "acronym": "SheepNet", "grant": "727895", "cordis": "https://cordis.europa.eu/project/id/727895"
    },
    "Grape monitoring robot to help winegrowers manage their vineyards and find the best time to harvest": {
        "acronym": "VineScout", "grant": "737669", "cordis": "https://cordis.europa.eu/project/id/737669"
    },
    "BRIZONDER": {
        "acronym": "BRIZONDER", "grant": "POP3-NL-SOIL", "cordis": ""
    },
    "mEATquality - Linking extensive husbandry practices to the intrinsic quality of pork and broiler meat": {
        "acronym": "mEATquality", "grant": "101000344", "cordis": "https://cordis.europa.eu/project/id/101000344"
    },
    "TErrestrial Resilience and RestorAtion Strategies for (semi) Arid and Fragile Ecosystems through a multi-actor approach": {
        "acronym": "TERRASAFE", "grant": "101157373", "cordis": "https://cordis.europa.eu/project/id/101157373"
    },
    "TRANSFORM": {
        "acronym": "TRANSFORM", "grant": "101155748", "cordis": "https://cordis.europa.eu/project/id/101155748"
    },
    "Promoting Green Nudging for Sustainable Agriculture and Forestry": {
        "acronym": "PRUDENT", "grant": "101134051", "cordis": "https://cordis.europa.eu/project/id/101134051"
    },
    "Catalysing scientific innovation into food safety action": {
        "acronym": "CATALYSE", "grant": "101183092", "cordis": "https://cordis.europa.eu/project/id/101183092"
    },
    "Circular systemic solutions for regenerative agriculture, local food systems, and reusable packaging in cities and regions": {
        "acronym": "CIRCULANDIA", "grant": "101135275", "cordis": "https://cordis.europa.eu/project/id/101135275"
    },
    "Maximising the CO-benefits of agricultural Digitalisation through conducive digital ECoSystems": {
        "acronym": "CODECS", "grant": "101060179", "cordis": "https://cordis.europa.eu/project/id/101060179"
    },
    "DRAGONS develops and tests practical, co-created biodiversity innovations across diverse land-use contexts—including rural restoration and forest management—by combining behavioural science, inclusive governance, and stakeholder champion network": {
        "acronym": "DRAGONS", "grant": "101291624", "cordis": "https://cordis.europa.eu/project/id/101291624"
    },
    "Propelling health and sustainability through innovative food products and processes": {
        "acronym": "Sustain-a-bite", "grant": "101180399", "cordis": "https://cordis.europa.eu/project/id/101180399"
    },
    "Fostering agroecology transition in North Africa through multi-actor, evaluation, and networking": {
        "acronym": "NATAE", "grant": "101084647", "cordis": "https://cordis.europa.eu/project/id/101084647"
    },
    "LANDSUPPORT - Web-Based Land Decision Support System": {
        "acronym": "LANDSUPPORT", "grant": "787128", "cordis": "https://cordis.europa.eu/project/id/787128"
    },
    "WeLASER-SUSTAINABLE WEED MANAGEMENT IN AGRICULTURE WITH LASER-BASED AUTONOMOUS TOOLS": {
        "acronym": "WeLASER", "grant": "101000256", "cordis": "https://cordis.europa.eu/project/id/101000256"
    },
    "SheepNet : SHaring Expertise and Experience towards sheep Productivity through NETworking": {
        "acronym": "SheepNet", "grant": "727895", "cordis": "https://cordis.europa.eu/project/id/727895"
    },
    "HNV-Link - High Nature Value Farming: Learning, Innovation and Knowledge.": {
        "acronym": "HNV-Link", "grant": "696391", "cordis": "https://cordis.europa.eu/project/id/696391"
    },
    "Improving pig health and welfare in organic farms by preventing or rapidly detecting diseases or welfare problems": {
        "acronym": "ProPIG", "grant": "CORE-ORGANIC-291823", "cordis": "https://orgprints.org/id/eprint/22880/"
    },
    "Improving the stability of high-quality traits of berry in different environments and cultivation systems for the benefit of European farmer/consumer": {
        "acronym": "GoodBerry", "grant": "679303", "cordis": "https://cordis.europa.eu/project/id/679303"
    },
    "Smart beekeeping kept simple": {
        "acronym": "BPRACTICES", "grant": "696231", "cordis": "https://cordis.europa.eu/project/id/696231"
    },
    "Turn agrarian woody residues into valuable biomass": {
        "acronym": "uP_running", "grant": "691748", "cordis": "https://cordis.europa.eu/project/id/691748"
    },
    "Emergent soil, plant and food onsite digital services on chemical and biological contaminants": {
        "acronym": "E-SPFdigit", "grant": "101157922", "cordis": "https://cordis.europa.eu/project/id/101157922"
    },
    "Transforming Access to Excellence with Successful Alliances of Higher Education in Digital Agriculture": {
        "acronym": "TALLHEDA", "grant": "101136578", "cordis": "https://cordis.europa.eu/project/id/101136578"
    },
    "OLEAF4VALUE: Olive leaf multi-product cascade based biorefinery": {
        "acronym": "OLEAF4VALUE", "grant": "101023256", "cordis": "https://cordis.europa.eu/project/id/101023256"
    },
    "Innovative practices, tools and products to boost soil fertility and peat substitution in horticultural crops": {
        "acronym": "SPIN-FERT", "grant": "101157265", "cordis": "https://cordis.europa.eu/project/id/101157265"
    },
    "ZeroW - Systemic Innovations Towards a Zero Food Waste Supply Chain": {
        "acronym": "ZeroW", "grant": "101036388", "cordis": "https://cordis.europa.eu/project/id/101036388"
    },
    "Future-Proofing Food: Transforming Risk Analysis for a better and more adaptive food system": {
        "acronym": "HOLiFOOD", "grant": "101059813", "cordis": "https://cordis.europa.eu/project/id/101059813"
    },
    "Breeding European Legumes for Increased Sustainability": {
        "acronym": "BELIS", "grant": "101081878", "cordis": "https://cordis.europa.eu/project/id/101081878"
    },
    "Scalable CO₂-based precision fermentation for functional food ingredients": {
        "acronym": "FERM4FOOD", "grant": "101262970", "cordis": "https://cordis.europa.eu/project/id/101262970"
    },
    "New business for farmers and cooperatives in rural areas by local upcycling solutions using underutilized agricultural feedstocks": {
        "acronym": "PRIMARY", "grant": "101180167", "cordis": "https://cordis.europa.eu/project/id/101180167"
    },
    "CLImate Mitigation and Bioeconomy pathways for sustainable FORESTry": {
        "acronym": "CLIMB-FOREST", "grant": "101059888", "cordis": "https://cordis.europa.eu/project/id/101059888"
    }
}


def ensure_tables(conn):
    """Ensure harvest schema, harvest.projects, and harvest.items tables exist."""
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA IF NOT EXISTS harvest;")
        
        # 1. harvest.projects
        cur.execute("""
            CREATE TABLE IF NOT EXISTS harvest.projects (
                code character varying(99) NOT NULL,
                title text,
                funding character varying(255),
                website text,
                grantnr character varying(99) NOT NULL,
                source character varying(99),
                keywords text[],
                description text,
                cordis_url text
            );
        """)
        cur.execute("""
            ALTER TABLE harvest.projects ADD COLUMN IF NOT EXISTS keywords text[];
            ALTER TABLE harvest.projects ADD COLUMN IF NOT EXISTS description text;
            ALTER TABLE harvest.projects ADD COLUMN IF NOT EXISTS cordis_url text;
        """)
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_hrv_prj_grant_code 
            ON harvest.projects (code, grantnr);
        """)

        # 2. harvest.items
        cur.execute("""
            CREATE TABLE IF NOT EXISTS harvest.items (
                identifier text,
                identifiertype text,
                uri text,
                resultobject text,
                resulttype text,
                doimetadata text,
                hash text,
                source text,
                insert_date timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
                itemtype text,
                title text,
                language text,
                date text,
                project text,
                turtle text,
                error text
            );
        """)
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_hrv_items_hash 
            ON harvest.items (hash);
        """)
    conn.commit()
    logger.info("✓ Database tables verified: harvest.projects and harvest.items.")


def load_pa_lookup() -> Dict[str, Dict[str, str]]:
    """Loads Practice Abstracts lookup if available to map URLs to grant numbers."""
    pa_path = DATA_DIR / "eu_cap_practice_abstracts.json"
    lookup = {}
    if pa_path.exists():
        try:
            with open(pa_path, "r", encoding="utf-8") as f:
                pa_list = json.load(f)
            for x in pa_list:
                u = x.get("project_url")
                g = x.get("project_grant_number")
                acr = x.get("project_acronym")
                cordis = x.get("cordis_url")
                if u and g and u not in lookup:
                    lookup[u] = {"grant": str(g).strip(), "acronym": (acr or "").strip(), "cordis": cordis or ""}
        except Exception as e:
            logger.warning(f"Could not load practice abstracts for lookup: {e}")
    return lookup


def resolve_project_identifiers(p: Dict[str, Any], pa_lookup: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    """Resolves authoritative acronym, grant agreement ID, and CORDIS link."""
    title = (p.get("title") or "").strip()
    url = (p.get("url") or "").strip()
    acronym = (p.get("acronym") or "").strip()
    grant = str(p.get("grant_number") or "").strip()
    cordis = (p.get("cordis_url") or "").strip()

    # Priority 1: Supplemental Mapping
    if title in SUPPLEMENTAL_MAPPING:
        m = SUPPLEMENTAL_MAPPING[title]
        return {
            **p,
            "acronym": m["acronym"],
            "grant_number": m["grant"],
            "cordis_url": m["cordis"]
        }

    # Priority 2: Practice Abstracts lookup, only when the title names the same project. Step 6 matches
    # by parts of words: "INCREdible ... Cork iNet" became iNet, "agent-based ..." became AGENT.
    if url in pa_lookup and norm(pa_lookup[url]["acronym"]) in (norm(name_from_title(title)), norm(title)):
        m = pa_lookup[url]
        return {
            **p,
            "acronym": acronym or m["acronym"],
            "grant_number": grant or m["grant"],
            "cordis_url": cordis or m["cordis"]
        }

    # Priority 3: Fallback extraction
    if not grant:
        # Check details fields
        details = p.get("details_fields") or {}
        for k, v in details.items():
            if "grant" in k.lower() or "identifier" in k.lower():
                m = re.search(r"\b(\d{6,8})\b", v)
                if m:
                    grant = m.group(1)
                    break

    if not cordis and grant and grant.isdigit():
        cordis = f"https://cordis.europa.eu/project/id/{grant}"

    return {
        **p,
        "acronym": acronym,
        "grant_number": grant,
        "cordis_url": cordis
    }


def parse_project_page(html: str, url: str) -> Dict[str, Any]:
    """Parses full project HTML into a metadata dictionary."""
    soup = BeautifulSoup(html, "html.parser")

    h1 = soup.find("h1")
    title = ""
    if h1:
        lang_div = h1.find("div", class_="js-lang")
        title = lang_div.get_text(strip=True) if lang_div else h1.get_text(strip=True)

    fields: Dict[str, str] = {}
    for dt in soup.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd:
            fields[dt.get_text(strip=True)] = dd.get_text(strip=True)

    keywords = [
        a.get_text(strip=True)
        for a in soup.find_all("a", class_=lambda c: c and "chip--keyword" in c)
    ]

    description_parts = []
    for div in soup.find_all("div", class_=lambda c: c and "js-lang" in c):
        txt = div.get_text(separator="\n", strip=True)
        if len(txt) > 80 and txt != title:
            description_parts.append(txt)
    description = "\n\n".join(description_parts) if description_parts else ""

    status_tag = soup.find(lambda t: t.name in ["span", "div"] and any(s in t.text.lower() for s in ["ongoing", "completed"]))
    status = status_tag.get_text(strip=True) if status_tag else ""

    external_websites = []
    for a in soup.find_all("a", href=True):
        h = a["href"]
        if h.startswith("http") and not any(d in h for d in ["europa.eu", "eu-cap-network", "twitter", "facebook", "youtube", "linkedin", "sibforms"]):
            external_websites.append(h)
    website = external_websites[0] if external_websites else ""

    acronym = fields.get("Project acronym") or fields.get("Acronym") or ""
    grant_number = fields.get("Project identifier") or fields.get("Grant agreement ID") or ""
    cordis = soup.find("a", href=re.compile(r"cordis\.europa\.eu/project/id/\d+", re.I))
    cordis_url = cordis["href"].strip() if cordis else ""
    m = re.search(r"/id/(\d+)", cordis_url) or re.search(r"(?<!\d)(\d{6,9})(?!\d)", grant_number)
    grant_number = m.group(1) if m else ""

    return {
        "title": title,
        "acronym": acronym,
        "grant_number": grant_number,
        "funding_source": fields.get("Main funding source") or fields.get("Funding source") or "Horizon Europe",
        "project_type": fields.get("Type of Horizon project") or "",
        "location": fields.get("Main geographical location") or "",
        "status": status,
        "keywords": keywords,
        "description": description,
        "official_website": website,
        "url": url,
        "cordis_url": cordis_url
    }


def norm(text: str) -> str:
    """Letters and digits only, lower case: titles differ in dashes, quotes and spaces between sites."""
    return re.sub(r"[\W_]+", "", text or "").lower()


def name_from_title(title: str) -> str:
    """Project name in a title without an acronym field: "PoshBee: Pan-european ...",
    "DiverIMPACTS - Diversification ...", "COllaborative ... (COASTAL)", "... Supply Chain - ZeroW",
    "CLEARFARM Co-designed ...". Else the title itself."""
    title = re.sub(r"\s*\(\d+ of \d+\)$", "", " ".join((title or "").split()))      # one project on two pages
    m = re.match(r"([A-Z0-9][\w+&.\-]*(?: [\w+&.\-]+)?)\s*(?::| ?- | [\u2013\u2014] )", title)
    if m and len(m.group(1)) <= 30:
        return m.group(1).rstrip(" -")
    m = (re.search(r"\(([A-Za-z0-9][\w+&.\- ]{1,29})\)$", title)
         or re.search(r" [-\u2013\u2014] \W?((?=\w*[A-Z]\w*[A-Z])[\w+&.\-]{3,20})\W?$", title))
    if m:
        return m.group(1).strip()
    # a first word with two capitals before a normally written one; "SMART agriculture" is no name
    m = re.match(r"((?=\S*[A-Z]\S*[A-Z])[A-Z0-9][\w+&.\-]{3,19}) \(?[A-Z][a-z]", title)
    if m:
        return m.group(1)
    return title[:99].strip()


def same_title(a: str, b: str) -> bool:
    """Two norm() titles of one project: equal, or long and one holds the other, or alike in their first
    60 letters ("SoildiverAgro-Soil biodiversity ..." and "Soil biodiversity ..."; endings are often cut)."""
    if min(len(a), len(b)) <= 40:
        return len(a) > 15 and a == b
    return a in b or b in a or a[:60] == b[:60]


def assign_keys(projects: List[Dict[str, Any]], existing: List[Tuple[str, str, str]]) -> None:
    """Give every project the (code, grantnr) of its harvest.projects row, in place.

    existing: (code, grantnr, title) rows already stored by this or another step. A project found there
    by grant number, title or name uses that row, so it stays one project. A project without a
    grant number anywhere gets the internal id eucap-<hash of its page> (as step 2 does with eufb-)."""
    by_grant, by_title, by_name = {}, {}, {}
    rows = {(norm(code), (grant or "").strip()): (code, grant) for code, grant, _ in existing}
    for code, grant, title in existing:
        by_grant.setdefault((grant or "").strip(), (code, grant))
        if len(norm(title)) > 15:
            by_title.setdefault(norm(title), (code, grant))
        if norm(code):
            by_name.setdefault(norm(code), (code, grant))
    for p in projects:
        title, grant = (p.get("title") or "").strip(), str(p.get("grant_number") or "").strip()
        code = name_from_title(p.get("acronym") or "") or name_from_title(title)
        same_name = by_name.get(norm(code))
        first = norm(title.split("-")[0])       # "SoildiverAgro-Soil biodiversity ...": only a known, long name
        if not same_name and len(first) >= 8:
            same_name = by_name.get(first)
        # the row with our spelling first: one grant can have two (the Mission Soil site writes BIOservisES)
        row = (rows.get((norm(code), grant)) or by_grant.get(grant)) if grant else None
        if not row and not grant:
            row = by_title.get(norm(title)) or same_name or next(
                (r for t, r in by_title.items() if same_title(norm(title), t)), None)
        if not row and grant and same_name and not str(same_name[1]).isdigit():
            # Stored earlier without a grant number (eufb-...). Same name, so still one project in
            # validate, but with the real number in its own row step 4 can fetch the CORDIS record.
            row = (same_name[0], grant)
        if row:
            p["code"], p["grantnr"] = row
        else:
            p["code"] = code
            p["grantnr"] = grant or "eucap-" + hashlib.md5((p.get("url") or title).encode()).hexdigest()[:12]
            if code:                    # two pages of one project share its row
                by_grant.setdefault(p["grantnr"], (code, p["grantnr"]))
                by_name.setdefault(norm(code), (code, p["grantnr"]))
                if len(norm(title)) > 15:
                    by_title.setdefault(norm(title), (code, p["grantnr"]))


async def discover(client: httpx.AsyncClient, max_count: Optional[int] = None) -> List[str]:
    """Project page paths from the portal's search; exit 1 when the search stays broken (as step 6)."""
    for attempt in range(1, portal.BROKEN_LISTING_RETRIES + 1):
        try:
            return await portal.discover_project_urls(client, max_projects=max_count)
        except portal.ListingBroken as e:
            if attempt == portal.BROKEN_LISTING_RETRIES:
                logger.error(f"{e} Gave up after {attempt} attempts; nothing was changed. Run step 3 again later.")
                raise SystemExit(1)
            logger.warning(f"{e} Trying again in {portal.BROKEN_LISTING_PAUSE:.0f}s...")
            await asyncio.sleep(portal.BROKEN_LISTING_PAUSE)


async def scrape_projects(max_count: Optional[int] = None) -> Tuple[List[Dict[str, Any]], int]:
    """(projects read from their pages, number of project pages found)."""
    pa_lookup = load_pa_lookup()
    results: Dict[str, Dict[str, Any]] = {}
    async with httpx.AsyncClient(timeout=portal.http_timeout(), follow_redirects=True) as client:
        slugs = (await discover(client, max_count))[:max_count]
        gate = asyncio.Semaphore(CONCURRENCY)

        async def read(slug: str):
            async with gate:
                url = slug if slug.startswith("http") else portal.BASE_URL + slug
                html = await portal.fetch_with_retry(client, url)
                if html:
                    p = parse_project_page(html, url)
                    if p["title"]:
                        results[slug] = resolve_project_identifiers(p, pa_lookup)
                        if len(results) % 25 == 0:
                            logger.info(f"Progress: {len(results)}/{len(slugs)}")
                await asyncio.sleep(random.uniform(0.8, 1.4))

        await asyncio.gather(*(read(s) for s in slugs))
        missing = [s for s in slugs if s not in results]
        if missing:
            logger.info(f"{len(missing)} project page(s) failed; retrying them in {portal.RETRY_PASS_PAUSE:.0f}s...")
            await asyncio.sleep(portal.RETRY_PASS_PAUSE)
            for s in missing:
                await read(s)
    for s in slugs:
        if s not in results:
            print(f"Error on {s}: the project page could not be read")
    return [results[s] for s in slugs if s in results], len(slugs)


def save_project_map(projects: List[Dict[str, Any]], path: Path = PROJECT_MAP_PATH) -> int:
    """Add {project page: project code} to the file step 12 reads. Pages not read this time stay in it."""
    known = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    known.update({p["url"]: p["code"] for p in projects if p.get("url") and p.get("code")})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(known, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    return len(known)


def ingest_to_harvest_projects(conn, projects: List[Dict[str, Any]], dry_run: bool = False) -> int:
    """Upserts the projects into harvest.projects. A row of another source is not taken over: step 5
    selects the EU-FarmBook projects by their source, so only its empty fields are filled."""
    logger.info("\n--- Writing to harvest.projects ---")
    with conn.cursor() as cur:
        cur.execute("SELECT code, grantnr, title FROM harvest.projects ORDER BY (grantnr ~ '^[0-9]+$') DESC, code")
        assign_keys(projects, cur.fetchall())
    unique_projects = {}
    dup_count = 0

    for p in projects:
        code, grantnr = p["code"], p["grantnr"]
        title = (p.get("title") or "").strip()
        funding = (p.get("funding_source") or "").strip()
        website = (p.get("official_website") or p.get("url") or "").strip()
        source = SOURCE
        keywords = p.get("keywords") or []
        description = (p.get("description") or "").strip()
        cordis_url = (p.get("cordis_url") or "").strip()

        if not code or not grantnr:
            continue

        key = (code, grantnr)
        if key in unique_projects:
            dup_count += 1
            existing = unique_projects[key]
            merged_kw = list(dict.fromkeys(existing[6] + keywords))
            best_desc = description if len(description) > len(existing[7]) else existing[7]
            best_web = website if len(website) > len(existing[3]) else existing[3]
            unique_projects[key] = (
                code, title, funding, best_web, grantnr, source, merged_kw, best_desc, cordis_url or existing[8]
            )
        else:
            unique_projects[key] = (
                code, title, funding, website, grantnr, source, keywords, description, cordis_url
            )

    rows = list(unique_projects.values())
    logger.info(f"Prepared {len(rows)} unique project rows ({dup_count} duplicates merged).")

    upsert_sql = f"""
        INSERT INTO harvest.projects AS p (
            code, title, funding, website, grantnr, source, keywords, description, cordis_url
        ) VALUES %s
        ON CONFLICT (code, grantnr) DO UPDATE SET
            title = CASE WHEN p.source = '{SOURCE}' OR coalesce(p.title::text, '') IN ('', '{{}}')
                 THEN EXCLUDED.title ELSE p.title END,
            funding = CASE WHEN p.source = '{SOURCE}' OR coalesce(p.funding::text, '') IN ('', '{{}}')
                 THEN EXCLUDED.funding ELSE p.funding END,
            website = CASE WHEN p.source = '{SOURCE}' OR coalesce(p.website::text, '') IN ('', '{{}}')
                 THEN EXCLUDED.website ELSE p.website END,
            keywords = CASE WHEN p.source = '{SOURCE}' OR coalesce(p.keywords::text, '') IN ('', '{{}}')
                 THEN EXCLUDED.keywords ELSE p.keywords END,
            description = CASE WHEN p.source = '{SOURCE}' OR coalesce(p.description::text, '') IN ('', '{{}}')
                 THEN EXCLUDED.description ELSE p.description END,
            cordis_url = CASE WHEN p.source = '{SOURCE}' OR coalesce(p.cordis_url::text, '') IN ('', '{{}}')
                 THEN EXCLUDED.cordis_url ELSE p.cordis_url END;
    """

    with conn.cursor() as cur:
        execute_values(cur, upsert_sql, rows, page_size=200)
        cur.execute("SELECT count(*) FROM harvest.projects WHERE source = %s;", (SOURCE,))
        count = cur.fetchone()[0]

    if not dry_run:
        conn.commit()
    own = sum(r[4].startswith("eucap-") for r in rows)
    logger.info(f"✓ {'Prepared' if dry_run else 'Committed'} {len(rows)} projects ({own} without a grant number; "
                f"rows with source {SOURCE}: {count})")
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description="EU CAP Network projects -> harvest.projects")
    parser.add_argument("--scrape", action="store_true", help="Live scrape from EU CAP Network website (default unless --seed-json is given)")
    parser.add_argument("--seed-json", default=None, help="Load projects from this JSON file instead of scraping")
    parser.add_argument("--skip-cordis", action="store_true", help="Kept for compatibility, no effect: step 4 does CORDIS")
    parser.add_argument("--dry-run", action="store_true", help="Run without committing database changes")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of projects to process")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Database host")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Database port")
    parser.add_argument("--dbname", default=DEFAULT_DBNAME, help="Database name")
    parser.add_argument("--user", default=DEFAULT_USER, help="Database user")
    parser.add_argument("--password", default=DEFAULT_PASSWORD, help="Database password")
    args = parser.parse_args()

    print("=" * 65)
    print("EU CAP PROJECT HARVEST")
    print(f"Target DB:     {args.dbname} on {args.host}:{args.port}")
    print(f"Workflow:      EU CAP -> harvest.projects (CORDIS items are added by pipeline step 4)")
    print(f"Mode:          {'DRY-RUN (No changes saved)' if args.dry_run else 'EXECUTE (Committing to DB)'}")
    print("=" * 65)

    def connect():
        return psycopg2.connect(
            host=args.host, port=args.port, dbname=args.dbname, user=args.user, password=args.password
        )

    conn = connect()
    try:
        # Step 1: Ensure database tables
        ensure_tables(conn)
        conn.close()                    # not held open while the site is read (several minutes)

        # Step 2: Acquire projects in memory
        # Clean repo: scrape live unless a seed file is passed explicitly with --seed-json
        # (the original silently preferred data/eucap_*.json when it existed).
        if args.seed_json and not args.scrape:
            json_file = Path(args.seed_json)
            logger.info(f"Loading seed projects from: {json_file}")
            with open(json_file, "r", encoding="utf-8") as f:
                raw_projects = json.load(f)
            pa_lookup = load_pa_lookup()
            projects = [resolve_project_identifiers(p, pa_lookup) for p in raw_projects]
            found = len(projects)
        else:
            projects, found = asyncio.run(scrape_projects(max_count=args.limit))

        if args.limit:
            projects = projects[:args.limit]

        logger.info(f"Ready to process {len(projects)} projects.")

        require_results(projects, "EU CAP projects read")
        conn = connect()
        stored = ingest_to_harvest_projects(conn, projects, dry_run=args.dry_run)
        report_shortfall(len(projects), found, "EU CAP project pages read")
        if not stored:
            raise RuntimeError("no EU CAP project could be stored")

        if args.dry_run:
            conn.rollback()
            print("\n[DRY-RUN] Completed successfully. All transactions rolled back.")
        else:
            conn.commit()
            logger.info(f"{PROJECT_MAP_PATH}: {save_project_map(projects)} project pages")
            print(f"\n✓ SUCCESS: {stored} EU CAP projects stored in harvest.projects")

    except Exception as e:
        if not conn.closed:
            conn.rollback()
        logger.error(f"Pipeline error: {e}")
        raise e
    finally:
        conn.close()


if __name__ == "__main__":
    main()
