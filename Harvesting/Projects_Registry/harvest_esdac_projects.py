"""
harvest_esdac_projects.py
Ingests EU-funded projects from ESDAC and the Mission Soil Platform project hub
into harvest.projects (upsert on (code, grantnr)).

Usage:
  python Harvesting/Projects_Registry/harvest_esdac_projects.py
"""
# --- Clean_MissionSoil-Data bootstrap: repo root on sys.path, .env loaded by common.db ---
import sys as _sys, pathlib as _pl
_ROOT = next(p for p in _pl.Path(__file__).resolve().parents if (p / "common" / "db.py").is_file())
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from common.db import DATA_DIR, get_connection, db_config  # noqa: E402,F401  (loads .env)
# --------------------------------------------------------------------------------------------
import requests
from bs4 import BeautifulSoup
import sys,time,hashlib,os
from common.database import dbQuery
from common.utils import require_results

# CREATE TABLE IF NOT EXISTS harvest.projects
# (
#     code character varying(99) NOT NULL,
#     title text,
#     funding character varying(99) ,
#     website character varying(99) ,
#     grantnr character varying(99) NOT NULL,
#     source character varying(99) ,
# );
# create unique index idx_hrv_prj_grant_code on harvest.projects (code, grantnr);

def main():
    print('This harvester ingests projects from esdac and soil mission platform into the harvest.projects table')

    startTime = time.perf_counter()
    def elapsed():
        return f"{(time.perf_counter() - startTime):0.1f}s"

    # for debug, select types to harvest

    headers = {'Accept': 'text/html', "User-Agent": "Soilwise Harvest v0.1"}

    stored = {'ESDAC': 0, 'Mission soil': 0}

    def store(source, code, *query):
        """One failing row is reported and skipped; the other projects are still stored."""
        try:
            dbQuery(*query, False)
            stored[source] += 1
        except Exception as e:
            print(f"Error record {code}: {e}")

    # fetch projects from esdac
    print('Fetch ESDAC projects')
    url = f'https://esdac.jrc.ec.europa.eu/projects/Eufunded/Eufunded.html'
    html = requests.get(url,headers=headers).text
    soup = BeautifulSoup(html, "html.parser")
    for tbl in soup.find_all("div", {"class": "pane-content"}):
        first = True
        for tr in tbl.find_all("tr"):
            if first:
                first = False
            else:
                r = {}
                td = tr.find_all("td")
                r['abbr'] = td[0].text
                r['name'] = td[1].text
                r['grantnr'] = td[3].find('a').get('href').split('/').pop()
            
                store('ESDAC', r['abbr'], """
                INSERT INTO harvest.projects
                (code, title, grantnr, source)
                VALUES (%s,%s,%s,'esdac')
                ON CONFLICT (grantnr, code)
                DO UPDATE SET
                    title = EXCLUDED.title
                """, (r['abbr'],r['name'],r['grantnr']))

    #fetch projects from mission soil
    print('Fetch Mission soil projects')
    url = 'https://mission-soil-platform.ec.europa.eu/project-hub/funded-projects-under-mission-soil'
    html = requests.get(url,headers=headers).text
    soup = BeautifulSoup(html, "html.parser")
    for tbl in soup.find_all("table", {"class": "ecl-table"}):
        first = True
        for tr in tbl.find_all("tr"):
            if first:
                first = False
            else:
                r = {}
                td = tr.find_all("td")
                fund = td[0].text
                txt = td[2].text
                lnks = td[2]
                t = 'foo'
                lks={}
                for lnk in lnks.find_all("a"):
                    if lnk.previousSibling.text.strip() not in ['',',']:
                        t = lnk.previousSibling
                        lks[t.replace('(','').strip()] = {}
                    lks[t.replace('(','').strip()][lnk.text] = lnk.get('href') 

                for k2,v2 in lks.items():
                    grantnr = v2.get('CORDIS','').split('/').pop()
                    if k2 not in [None,''] and grantnr.isnumeric():                 
                        store('Mission soil', k2,
                            """insert into harvest.projects (code, funding, website, grantnr, source ) 
                            values (%s, %s, %s, %s, 'Mission soil')
                            ON CONFLICT (grantnr, code)
                            DO UPDATE SET
                            website = EXCLUDED.website,
                            funding = EXCLUDED.funding""", 
                                ( k2, fund, v2.get('project website',''), grantnr ))
                    else:
                        print(f'{k2} or {grantnr} empty')

    for source, count in stored.items():
        if not count:
            print(f"Error: no {source} project stored (page changed or unreachable, or see the errors above)")
    require_results(sum(stored.values()), "projects stored")
    print(f"Done: {stored}")


if __name__ == "__main__":
    main()
