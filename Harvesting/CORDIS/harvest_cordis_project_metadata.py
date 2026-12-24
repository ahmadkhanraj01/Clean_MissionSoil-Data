# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection, db_config  # noqa: E402,F401  (loads .env)
# --------------------------------------------------------------------------------------------
import requests, yaml
from itertools import islice
import json, sys, hashlib, os
from common.database import insQry, dbInit, hasSource
from common.utils import doi_from_url, url_from_pid, pid_type, require_results
from common.cordis import fetch_cordis_rows

SPARQL_ENDPOINT = "https://cordis.europa.eu/datalab/sparql"  # no longer public; kept for reference
BATCH_SIZE = 10
SOURCE = "CORDIS"

print('This harvester selects relevant projects from the harvest.projects table and fetches additional metadata about these projects from the cordis platform')

# -------------------------------------------------
# Fetch project identifiers in batches
# -------------------------------------------------
def fetch_project_ids():
    """Grant numbers, each once. Internal ids (eufb-..., eucap-...) of projects without one are not in CORDIS."""
    dbconn = dbInit()
    with dbconn.cursor() as cur:
        cur.execute("SELECT DISTINCT grantnr FROM harvest.projects WHERE grantnr ~ '^[0-9]+$' ORDER BY grantnr")
        rows = [r[0] for r in cur.fetchall()]
    dbconn.commit()   
    dbconn.close()
    return rows
    

def batched(iterable, size):
    it = iter(iterable)
    while True:
        batch = list(islice(it, size))
        if not batch:
            break
        yield batch

# -------------------------------------------------
# Build SPARQL query dynamically
# -------------------------------------------------
def build_sparql_query(project_ids):
    quoted = ", ".join(f"\"{pid}\"" for pid in project_ids)
    return f"""
PREFIX eurio: <http://data.europa.eu/s66#>

SELECT DISTINCT
  ?projectId
  ?title
  ?abstract
  ?acronym
  ?startDate
  ?endDate
  ?totalCost
  ?doi
  ?prjWebsite
  ?organisationName
  ?roleLabel
  ?orgCountry
  ?orgCity
  ?orgAddress
  ?postalCode
  ?orgWebsite
  ?longitude
  ?latitude
WHERE {{
  ?project a eurio:Project ;
           eurio:identifier ?projectId ;
           eurio:title ?title .
  
  FILTER(?projectId IN ({quoted}))

  OPTIONAL {{ ?project eurio:startDate ?startDate }}
  OPTIONAL {{ ?project eurio:endDate ?endDate }}
  OPTIONAL {{ ?project eurio:doi ?doi }}
  OPTIONAL {{ ?project eurio:abstract ?abstract }}
  OPTIONAL {{ ?project eurio:url ?prjWebsite }}
  
  ?project eurio:hasInvolvedParty ?role .
  ?role eurio:roleLabel ?roleLabel ;
        eurio:isRoleOf ?org .
  ?org eurio:legalName ?organisationName .

  OPTIONAL {{
    ?acr a eurio:Acronym ;
         eurio:shortForm ?acronym ;
         eurio:isAcronymOf ?project .
  }}
  
  OPTIONAL {{
    ?project eurio:isFundedBy ?grant .
    ?grant eurio:hasFundingAmount ?fa .
    ?fa eurio:value ?totalCost 
  }}
  
OPTIONAL {{
  ?org eurio:url ?orgWebsite .
  ?org eurio:hasSite ?site .
  ?site a eurio:Site .

  ?site eurio:hasAddress ?addr .
  ?addr a eurio:PostalAddress .

  OPTIONAL {{ ?addr eurio:streetAddress ?orgAddress }}
  OPTIONAL {{ ?addr eurio:postalCode ?postalCode }}
  OPTIONAL {{ ?addr eurio:addressLocality ?orgCity }}
  OPTIONAL {{ ?addr eurio:addressCountry ?orgCountry }}
    
  ?site eurio:hasCoordinates ?coords .
  OPTIONAL {{ ?coords eurio:longitude ?longitude }}   
  OPTIONAL {{ ?coords eurio:latitude ?latitude }}   
}}
  
}}
ORDER BY ?projectId ?organisationName
"""

# -------------------------------------------------
# Fetch project metadata
# -------------------------------------------------
def run_sparql(project_ids):
    """Project rows for a batch of grant numbers (the CORDIS SPARQL endpoint now needs login).

    common.cordis uses CORDIS's public JSON export and factsheet HTML instead; it
    returns rows in the same shape the old SPARQL response used.
    """
    return fetch_cordis_rows(project_ids)

# -------------------------------------------------
# Build DC project objects
# -------------------------------------------------
def build_projects(rows):
    projects = {}

    for r in rows:
        
        pid = f"10.3030/{r['projectId']['value']}"
        
        if pid not in projects:
            # let's create mcf instead
            projects[pid] = {
                "mcf":{"version": "1.0"},
                "metadata":{
                    "identifier": pid,
                    "hierarchylevel": "project",
                    "language": "eng",
                    "dataseturi": r.get("doi", {}).get("value", f"http://doi.org/{pid}")
                },
                "identification":{
                    "title": r["title"]["value"],
                    "abstract": r.get("abstract", {}).get("value", ""), 
                    "extents": {
                        "temporal": [{
                            "begin": r.get("startDate", {}).get("value"),
                            "end": r.get("endDate", {}).get("value")
                        }]
                    }
                },
                "contacts": {},
            }
            if 'acronym' in r:
                projects[pid]['metadata']["additional_identifiers"] = [{
                        "identifier": r.get("acronym", {}).get("value", ""),
                        "scheme": "acronym"
                    }]
            if 'prjWebsite' in r:
                projects[pid]['distribution'] = {
                    "www": {
                        "url": r.get("prjWebsite", {}).get("value",''),
                        "type": "website"
                    }}
                projects[pid]['identification']['url'] = r.get("prjWebsite", {}).get("value",'')
                

        if "organisationName" not in r:
            # Projects whose factsheet has no participant list (or the fetch failed):
            # the JSON export still gives us the core metadata.
            continue

        org = {
            "organization": r["organisationName"].get('value','').capitalize(),
            "role": r.get("roleLabel", {}).get("value", "").lower(),
        }
        if 'orgAddress' in r:
            org['address'] = r.get("orgAddress", {}).get("value",'').capitalize()
        if 'postalCode' in r:
            org['postalcode'] = r.get("postalCode", {}).get("value",'')
        if 'orgWebsite' in r:
            org['url'] = r.get("orgWebsite", {}).get("value",'')
        if 'longitude' in r:
            org['longitude'] = r.get("longitude", {}).get("value",'')
        if 'latitude' in r:
            org['latitude'] = r.get("latitude", {}).get("value",'')
        if 'orgCity' in r:
            org['city'] = r.get("orgCity", {}).get("value",'')
        if 'orgCountry' in r:
            org['country'] = r.get("orgCountry", {}).get("value",'')

        projects[pid]["contacts"][f"c{len(projects[pid]['contacts'])}"] = org

    return projects


# -------------------------------------------------
# Persist mcf
# -------------------------------------------------
def store_documents(projects):
    """Insert the projects; returns how many were stored. A record that fails is reported and skipped."""
    stored = 0
    dbconn = dbInit()
    with dbconn.cursor() as cur:

        for pid, mcf in projects.items():
            cur.execute("SAVEPOINT rec")     # without it one bad record made PostgreSQL refuse all others
            try:
                hashcode = hashlib.md5(yaml.dump(mcf, sort_keys=False).encode("utf-8")).hexdigest() # get unique hash for html 
                values = {
                    'identifier': doi_from_url(pid),
                    'identifiertype': pid_type(doi_from_url(pid)),
                    'uri': url_from_pid(pid),
                    'resultobject': yaml.dump(mcf, sort_keys=False),
                    'resulttype': 'yaml',
                    'hash': hashcode,
                    'source': SOURCE,
                    'itemtype':'project',
                    'title': mcf.get('identification',{}).get('title','')
                }
                insQry('harvest.items',values,cur)
                stored += 1
            except Exception as e:
                cur.execute("ROLLBACK TO SAVEPOINT rec")
                print(f"Error record {pid}: {str(e)}")

    dbconn.commit()
    dbconn.close()
    return stored

# -------------------------------------------------
# Main ETL loop
# -------------------------------------------------
if __name__ == "__main__":
    # add source, if it does not exist yet
    hasSource(SOURCE)

    project_ids = fetch_project_ids()
    total = 0

    for batch in batched(project_ids, BATCH_SIZE):
        rows = run_sparql(batch)
        projects = build_projects(rows)
        total += store_documents(projects)
        print(f"Processed batch: {batch} ({len(rows)} rows, {len(projects)} projects)")

    require_results(total, f"CORDIS projects stored ({len(project_ids)} grant numbers in harvest.projects)")
    print("ETL completed successfully.")