"""The public compiler must not grant qualification to unregistered inputs."""
import pytest

from lqw.contracts import ResearchBlocked
from lqw.multiyear_inputs import compile_inputs
from tests.state_bundle_fixture import build_states


def test_missing_historical_contract_cannot_reach_public_compiler(tmp_path):
    root=build_states(tmp_path/'input')
    with pytest.raises(ResearchBlocked) as error:
        compile_inputs(root)
    assert error.value.code == 'historical_admission_required'


def test_registry_read_failure_is_not_misreported_as_absent_registration(tmp_path,monkeypatch):
    import sqlite3
    from lqw.historical_data import check_version
    (tmp_path/'manifest.json').write_text('{"id":"retained-version"}')
    monkeypatch.setattr(sqlite3,'connect',lambda *a,**k: (_ for _ in ()).throw(sqlite3.OperationalError('database is locked')))
    with pytest.raises(ResearchBlocked) as error:
        check_version(tmp_path)
    assert error.value.code=='historical_registry_unavailable'
