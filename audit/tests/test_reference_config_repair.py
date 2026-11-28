import importlib.util
from pathlib import Path
import pytest

path = Path(__file__).resolve().parents[1] / 'repair-20261107/normalize_reference.py'
if not path.parent.is_dir():
    pytest.skip("精简交接包未附历史归档 audit/repair-20261107", allow_module_level=True)
spec = importlib.util.spec_from_file_location('reference_config_repair', path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_only_label_changes_with_verified_native_setting():
    metadata = {'execution_config': {'fill_model': 'full', 'participation': None, 'fees': 'unchanged'},
                'simulator_settings': {'order_volume_ratio': 1}}
    assert m.actual_config(metadata, "set_option('order_volume_ratio', 1)") == {
        'fill_model': 'capped', 'participation': '1', 'fees': 'unchanged'}
    assert metadata['execution_config']['fill_model'] == 'full'


@pytest.mark.parametrize('source', ["", "set_option('order_volume_ratio', .5)",
    "set_option('order_volume_ratio', ratio)", "set_option('order_volume_ratio', 1)\nset_option('order_volume_ratio', .5)"])
def test_missing_different_dynamic_or_overridden_setting_is_rejected(source):
    metadata = {'execution_config': {'fill_model': 'full', 'participation': None},
                'simulator_settings': {'order_volume_ratio': 1}}
    with pytest.raises(ValueError):
        m.actual_config(metadata, source)


def test_export_disagreeing_with_source_is_rejected():
    metadata = {'execution_config': {'fill_model': 'full', 'participation': None},
                'simulator_settings': {'order_volume_ratio': .5}}
    with pytest.raises(ValueError):
        m.actual_config(metadata, "set_option('order_volume_ratio', 1)")
