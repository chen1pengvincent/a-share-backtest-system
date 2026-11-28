"""Synthetic component fixtures must never grant production data admission."""
import pytest

from lqw import historical_data
from lqw.contracts import ResearchBlocked
from lqw.multiyear_inputs import compile_inputs
from tests.component_compile import compile_component_inputs
from tests.market_bundle_fixture import build


def test_component_helper_restores_real_admission_boundary(tmp_path):
    path = build(tmp_path / "synthetic")
    baseline = historical_data.LEGACY_MANIFESTS
    with pytest.raises(ResearchBlocked) as before:
        compile_inputs(path)
    assert before.value.code == "historical_admission_required"
    data, _ = compile_component_inputs(path)
    assert data["bars"]
    assert historical_data.LEGACY_MANIFESTS is baseline
    with pytest.raises(ResearchBlocked) as after:
        compile_inputs(path)
    assert after.value.code == "historical_admission_required"
