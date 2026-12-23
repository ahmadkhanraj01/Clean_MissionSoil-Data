"""EF1 to EF5: the EU-FarmBook contribution date (Harvesting/EUFarmbook/harvest_eufarmbook_contributions.py, step 5).

Before 2026-12-18 the page's CREATED ON value "Oct 31, 2023" was split at the comma and only "Oct 31"
was stored, so no EU-FarmBook contribution got a publication_date (0 of 93 on dev). No network.
"""
import importlib.util

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit

_spec = importlib.util.spec_from_file_location(
    "efb", ROOT / "Harvesting" / "EUFarmbook" / "harvest_eufarmbook_contributions.py")
efb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(efb)

# cut from the real answer of /api/contributions/6b2256899748f40344a9e1c4 (2026-12-18): escaped Next.js JSON,
# with the project's start and end dates next to the contribution's creationDate
API_TEXT = ('\\"startDate\\":\\"$D2022-11-01T00:00:00.000Z\\",\\"endDate\\":\\"$D2025-10-31T00:00:00.000Z\\"'
            '...\\"origin\\":[\\"Slovakia\\"],\\"creationDate\\":\\"$D2025-10-30T00:00:00.000Z\\",\\"purpose\\"')


def test_ef1_api_creation_date_is_the_contribution_not_the_project():
    assert efb.api_creation_date(API_TEXT) == "2025-10-30"
    page = ('\\"property\\":\\"article:published_time\\",\\"content\\":\\"2025-12-03T00:00:00.000Z\\"'   # the contribution
            '\\"id\\":\\"6b1eec00eb555cdf226d1a39\\",\\"creationDate\\":\\"$D2022-08-22T00:00:00.000Z\\"')  # a related one
    assert efb.api_creation_date(page) == "2025-12-03"
    assert efb.api_creation_date('{"creationDate":"2024-02-01T10:00:00Z"}') == "2024-02-01"     # plain JSON too
    assert efb.api_creation_date("<html>Not found</html>") is None and efb.api_creation_date("") is None


@pytest.mark.parametrize("text, iso", [
    (["Oct 31, 2023"], "2023-10-31"),                 # the page value, kept whole (split=False)
    (["Oct 31", "2023"], "2023-10-31"),               # split over two elements
    ("October 31, 2023", "2023-10-31"),
    ("31 Oct 2023", "2023-10-31"),
    ("2023-10-31T00:00:00.000Z", "2023-10-31"),
    ("Oct 31", None),                                 # what was stored before: no year, no date
    ("", None), (None, None), ([], None),
])
def test_ef2_created_on_text_becomes_an_iso_date_only_with_a_year(text, iso):
    assert efb.parse_created_on(text) == iso


def test_ef3_schema_org_and_the_date_column_get_the_iso_date():
    obj = efb.to_schema_org({"identifier": "x", "title": "T", "creation_date": "2023-10-31"})
    assert obj["dateCreated"] == "2023-10-31"


def test_ef4_a_reharvest_updates_the_date_column_but_never_blanks_it():
    sql = " ".join(efb.INSERT_SQL.split())
    assert "date = COALESCE(EXCLUDED.date, harvest.items.date)" in sql


def test_ef5_a_found_date_must_match_the_month_and_day_stored_before():
    assert efb.same_day("Oct 31", "2025-10-31") and efb.same_day("May 3", "2024-05-03")
    assert not efb.same_day("Oct 31", "2025-12-03")
    assert efb.same_day(None, "2025-12-03") and efb.same_day("", "2025-12-03")       # nothing to compare
