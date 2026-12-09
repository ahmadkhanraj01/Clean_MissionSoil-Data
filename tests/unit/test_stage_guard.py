"""X5, X6: stage-only SoilVoc writers refuse any other database before they connect."""
import importlib.util
import sys

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.unit
SCRIPTS = ROOT / "Augmentation/SoilVoc/07_populate_soilvoc_db/scripts"
DEV = {"DB_HOST1": "h", "DB_PORT1": "1", "DB_NAME1": "msp-kh-dev", "DB_USER1": "u", "DB_PASSWORD1": "p"}


def load(name):
    sys.path.insert(0, str(ROOT / "Augmentation/SoilVoc"))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def boom(*a, **k):
    raise AssertionError("connected to the database")


def test_require_stage_unit(monkeypatch):
    from common.db import require_stage
    monkeypatch.delenv("MSP_ALLOW_NON_STAGE", raising=False)
    require_stage("msp-kh-stage")
    with pytest.raises(SystemExit):
        require_stage("msp-kh-dev")
    monkeypatch.setenv("MSP_ALLOW_NON_STAGE", "1")
    require_stage("msp-kh-dev")                              # explicit override


def test_x5_create_soilvoc_tables_refuses_dev(monkeypatch):
    monkeypatch.delenv("MSP_ALLOW_NON_STAGE", raising=False)
    m = load("create_soilvoc_tables")
    monkeypatch.setattr(m, "dotenv_values", lambda *a, **k: dict(DEV))
    monkeypatch.setattr(m.psycopg2, "connect", boom)
    monkeypatch.setattr(sys, "argv", ["x"])
    with pytest.raises(SystemExit) as e:
        m.main()
    assert "stage only" in str(e.value)


def test_x6_load_soilvoc_refuses_dev(monkeypatch, tmp_path):
    monkeypatch.delenv("MSP_ALLOW_NON_STAGE", raising=False)
    m = load("load_soilvoc")
    monkeypatch.setattr(m, "dotenv_values", lambda *a, **k: dict(DEV))
    monkeypatch.setattr(m, "MULTI_OUT", tmp_path / "multi.csv")   # keep the repo's output files untouched
    monkeypatch.setattr(m.psycopg2, "connect", boom)
    monkeypatch.setattr(sys, "argv", ["x"])
    with pytest.raises(SystemExit) as e:
        m.main()
    assert "stage only" in str(e.value)


def test_x6_load_record_soilvoc_uses_the_shared_stage_guard():
    text = (SCRIPTS / "load_record_soilvoc.py").read_text()
    assert "require_stage(" in text and "MSP_ALLOW_NON_STAGE" not in text
