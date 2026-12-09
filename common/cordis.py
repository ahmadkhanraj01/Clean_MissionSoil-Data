"""
common/cordis.py
--------------------------------------------------------------------------------
CORDIS project metadata without the EURIO SPARQL endpoint.

The old endpoint (https://cordis.europa.eu/datalab/sparql) now redirects to the
CORDIS login page ("Sign in to CORDIS"), so `response.json()` fails with
"Expecting value: line 1 column 1". CORDIS still exposes the same project data
in two public, unauthenticated forms:

  * https://cordis.europa.eu/project/id/<grant>?format=json
      core fields: title, objective/teaser, acronym, dates, totalCost, grantDoi
  * https://cordis.europa.eu/project/id/<grant>
      the factsheet HTML, which is the only place with the participating
      organisations (name, role, address, city, country, website).

`fetch_cordis_rows(grant_ids)` returns rows shaped like the rows the SPARQL
query used to return (`{"projectId": {"value": ...}, ...}`), so the existing
MCF builders in Harvesting/CORDIS and Harvesting/EUCAP keep working unchanged.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

PROJECT_URL = "https://cordis.europa.eu/project/id/{grant}"
HEADERS = {
    "User-Agent": "SoilWiseHarvester/1.0 (contact: info@soilwise-he.eu)",
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "en",
}
RETRIES = 4
REQUEST_DELAY = 0.25   # seconds between the JSON and factsheet request of a project


def _get(url: str, params: Optional[dict] = None) -> Optional[requests.Response]:
    """GET with retries for transient 5xx/429/network errors. Returns None on 404."""
    for attempt in range(1, RETRIES + 1):
        try:
            resp = requests.get(url, params=params, headers=HEADERS, timeout=45)
            if resp.status_code == 200:
                return resp
            if resp.status_code == 404:
                return None
            if resp.status_code in (429, 500, 502, 503, 504):
                wait = min(30, 2 ** attempt)
                logger.warning("CORDIS HTTP %s for %s (attempt %s/%s), waiting %ss",
                               resp.status_code, url, attempt, RETRIES, wait)
                time.sleep(wait)
                continue
            logger.warning("CORDIS HTTP %s for %s", resp.status_code, url)
            return None
        except requests.RequestException as e:
            wait = min(30, 2 ** attempt)
            logger.warning("CORDIS request error for %s: %s (attempt %s/%s), waiting %ss",
                           url, e, attempt, RETRIES, wait)
            time.sleep(wait)
    return None


def fetch_project(grant_id: str) -> Optional[dict]:
    """Core project metadata from CORDIS's public JSON export."""
    url = f"{PROJECT_URL.format(grant=grant_id)}?format=json"
    resp = _get(url)
    if resp is None:
        return None
    try:
        data = resp.json()
    except ValueError:
        logger.warning("CORDIS returned non-JSON for %s", url)
        return None
    return data if isinstance(data, dict) else None


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _parse_org(block, role: str) -> Optional[Dict[str, str]]:
    """Name/address/country/website of one participant block on the factsheet."""
    name = (block.get("data-title") or "").strip()
    country = _text(block.select_one(".c-part-info__country"))
    if not name:
        title = block.select_one(".c-part-info__title")
        name = _text(title).replace("Participation ended", " ").strip()
        if country and name.endswith(country):
            name = name[: -len(country)].strip()

    if not name:
        return None

    country = _text(block.select_one(".c-part-info__country"))
    address = city = postalcode = ""
    for content in block.select(".c-part-info__content"):
        lines = [ln.strip() for ln in content.get_text("\n", strip=True).splitlines()]
        if "See on map" not in lines:
            continue
        lines = [ln for ln in lines if ln and ln != "See on map"]
        if lines:
            address = lines[0]
        if len(lines) > 1:
            second = lines[1]
            m = re.match(r"^(\d[\d\s-]*)\s+(.*)$", second)
            if m:
                postalcode, city = m.group(1).strip(), m.group(2).strip()
            else:
                city = second
        if len(lines) > 2:
            country = lines[2]
        break

    website = ""
    for a in block.select("a[href]"):
        if _text(a).lower().startswith("website"):
            href = (a.get("href") or "").strip()
            if href.startswith(("http://", "https://")):
                website = href
                break

    org = {"name": name, "role": role}
    if address:
        org["address"] = address
    if city:
        org["city"] = city
    if postalcode:
        org["postalcode"] = postalcode
    if country:
        org["country"] = country
    if website:
        org["website"] = website
    return org


def fetch_participants(grant_id: str) -> List[Dict[str, str]]:
    """Coordinator + participants from the CORDIS factsheet HTML."""
    resp = _get(PROJECT_URL.format(grant=grant_id))
    if resp is None:
        return []
    soup = BeautifulSoup(resp.text, "html.parser")

    orgs: List[Dict[str, str]] = []
    coordinator = soup.select_one('[data-se="org_coordinator"]')
    if coordinator:
        org = _parse_org(coordinator, "coordinator")
        if org:
            orgs.append(org)

    for item in soup.select(".c-organizations-list__item"):
        org = _parse_org(item, "participant")
        if org:
            orgs.append(org)

    # Some pages repeat the coordinator in the participant list.
    seen, unique = set(), []
    for org in orgs:
        key = org["name"].lower()
        if key not in seen:
            seen.add(key)
            unique.append(org)
    return unique


def _row(base: Dict[str, Any], org: Optional[Dict[str, str]] = None) -> Dict[str, Dict[str, str]]:
    row = {k: {"value": v} for k, v in base.items() if v not in (None, "")}
    if org:
        row["organisationName"] = {"value": org["name"]}
        row["roleLabel"] = {"value": org["role"]}
        for src, dst in (("address", "orgAddress"), ("postalcode", "postalCode"),
                         ("city", "orgCity"), ("country", "orgCountry"),
                         ("website", "orgWebsite")):
            if org.get(src):
                row[dst] = {"value": org[src]}
    return row


def fetch_cordis_rows(grant_ids: List[str]) -> List[Dict[str, Dict[str, str]]]:
    """SPARQL-shaped rows for a list of grant numbers (missing projects are skipped)."""
    rows: List[Dict[str, Dict[str, str]]] = []
    for grant_id in grant_ids:
        gid = str(grant_id).strip()
        if not gid:
            continue
        project = fetch_project(gid)
        if not project:
            logger.warning("No CORDIS project data for grant %s", gid)
            continue

        base: Dict[str, Any] = {
            "projectId": str(project.get("id") or gid),
            "title": project.get("title") or "",
            "abstract": project.get("objective") or project.get("teaser") or "",
            "acronym": project.get("acronym") or "",
            "startDate": project.get("startDate") or "",
            "endDate": project.get("endDate") or "",
            "totalCost": project.get("totalCost") or "",
            "doi": (project.get("identifiers") or {}).get("grantDoi") or "",
        }

        participants = fetch_participants(gid)
        if participants:
            rows.extend(_row(base, org) for org in participants)
        else:
            rows.append(_row(base))

        time.sleep(REQUEST_DELAY)

    return rows
