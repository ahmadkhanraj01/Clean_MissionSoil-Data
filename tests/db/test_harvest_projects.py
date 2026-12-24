"""HP1 to HP4: steps 1, 3, 4 and 5 against the throwaway database (2026-12-24)."""
import json

import pytest

from tests.db.test_cleaning_steps import q
from tests.db.test_hidden_failures import ddl, run

pytestmark = pytest.mark.db

MISSION = ('<table class="ecl-table"><tr><td>h</td></tr><tr><td>HORIZON-MISS</td><td></td><td>AI4SOIL ('
           '<a href="https://ai4.eu">project website</a>, <a href="https://cordis.europa.eu/project/id/101000009">CORDIS</a>)</td></tr></table>')


def step1(esdac):
    return f"""
import sys; sys.path.insert(0, 'Harvesting/Projects_Registry')
import harvest_esdac_projects as h
def get(url, headers=None, timeout=None):
    assert timeout
    if 'esdac' in url: {esdac}
    return type('R', (), dict(url=url, text={MISSION!r}, raise_for_status=lambda self: None))()
h.requests.get = get
h.main()
"""


CLOSED = ("return type('R', (), dict(url='https://jrc.example/temporary-unavailability-services_en', text='closed',"
          " raise_for_status=lambda self: None))()")


@pytest.mark.parametrize("esdac,why", [(CLOSED, "temporarily closed"), ("raise h.requests.Timeout('no answer in 60 s')", "no answer in 60 s")])
def test_hp1_esdac_down_is_named_and_mission_soil_still_stored(seeded, sandbox, offline_env, esdac, why):
    ddl(seeded, "INSERT INTO harvest.projects (code, grantnr, source) VALUES ('OLD', '1', 'esdac')")
    rc, out = run(sandbox, offline_env, "-c", step1(esdac))
    assert rc == 0, out[-1500:]
    line = next(l for l in out.splitlines() if l.startswith("Error: no ESDAC project stored"))
    assert why in line and "1 from earlier runs stay" in line
    assert q(seeded, "SELECT grantnr FROM harvest.projects WHERE source='Mission soil'") == [("101000009",)]


def test_hp2_step_3_does_not_take_over_rows_of_other_sources(seeded, sandbox, offline_env):
    ddl(seeded, """INSERT INTO harvest.projects (code, grantnr, title, website, source) VALUES
                   ('AgriLink', '727577', 'Farmbook title', '', 'EU-FarmBook')""")
    seed = [{"title": "Agricultural knowledge", "acronym": "AGRILINK", "grant_number": "727577", "url": "https://x/1_en",
             "official_website": "https://agrilink.eu", "keywords": ["soil"]},
            {"title": "PoshBee: health of bees", "url": "https://x/2_en"}]
    (sandbox / "seed.json").write_text(json.dumps(seed))
    for _ in range(2):                                  # a second weekly run changes nothing
        rc, out = run(sandbox, offline_env, "Harvesting/EUCAP/harvest_eucap_projects.py", "--seed-json", "seed.json")
        assert rc == 0, out[-1500:]
        rows = q(seeded, "SELECT code, title, website, source, keywords FROM harvest.projects WHERE grantnr='727577'")
        assert rows == [("AgriLink", "Farmbook title", "https://agrilink.eu", "EU-FarmBook", ["soil"])]
        assert q(seeded, "SELECT code, source, left(grantnr, 6) FROM harvest.projects WHERE code='PoshBee'") \
            == [("PoshBee", "EU CAP Network", "eucap-")]
    assert q(seeded, "SELECT count(*) FROM harvest.items WHERE source='EU CAP Network'")[0][0] == 0
    assert json.loads((sandbox / "data/eucap_projects.json").read_text())["https://x/1_en"] == "AgriLink"


def test_hp3_step_4_asks_cordis_once_and_only_for_real_grant_numbers(seeded, sandbox, offline_env):
    ddl(seeded, """INSERT INTO harvest.projects (code, grantnr) VALUES ('A', '727577'), ('B', '727577'),
                   ('C', 'eufb-12ab'), ('D', 'eucap-34cd')""")
    rc, out = run(sandbox, offline_env, "-c", "import sys; sys.path.insert(0, 'Harvesting/CORDIS')\n"
                  "import harvest_cordis_project_metadata as h; print('IDS', h.fetch_project_ids())")
    assert rc == 0 and "IDS ['101000001', '727577']" in out, out[-800:]


def test_hp4_step_5_knows_stored_contributions_and_shared_projects(seeded, sandbox, offline_env):
    ddl(seeded, """ALTER TABLE harvest.projects ADD COLUMN IF NOT EXISTS eufarmbook_url text;
        INSERT INTO harvest.projects (code, grantnr, source, eufarmbook_url) VALUES ('S', '5', 'esdac', 'https://eufarmbook.eu/en/projects/ab');
        INSERT INTO harvest.items (identifier, title, source, hash) VALUES ('c1', 'T', 'EUFARMBOOK', 'h1'), ('c2', '', 'EUFARMBOOK', 'h2')""")
    try:
        rc, out = run(sandbox, offline_env, "-c", "import sys; sys.path.insert(0, 'Harvesting/EUFarmbook')\n"
                      "import harvest_eufarmbook_contributions as h\n"
                      "print('KNOWN', h.load_known_ids(), [p['title'] for p in h.load_projects_from_db()])")
    finally:
        ddl(seeded, "ALTER TABLE harvest.projects DROP COLUMN eufarmbook_url")
    assert rc == 0 and "KNOWN {'c1'} ['S']" in out, out[-800:]
