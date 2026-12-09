"""Infrastructure check: the throwaway database exists and has the validate schema."""
import pytest

from tests.db.conftest import snapshot

pytestmark = pytest.mark.db


def test_schema_loaded(pg):
    counts, cols, idx = snapshot(pg)
    assert "validate.records" in counts and "harvest.items" in counts
