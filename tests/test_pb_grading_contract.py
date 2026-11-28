"""运行签发工具使用的 17 个独立分档反例，每个测试使用自己的临时账户。"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parents[1]
suite = repo_root/'verification/数据规范升级/PB修复/分档反例核验.py'
if not suite.is_file():
    pytest.skip('发布对账工作区未随独立源码包附送', allow_module_level=True)
spec = spec_from_file_location('pb_grading_acceptance', suite)
grading = module_from_spec(spec)
spec.loader.exec_module(grading)


@pytest.mark.parametrize('case', grading.CASES)
def test_signed_grading_rule(case, tmp_path):
    grading.run_case(case, tmp_path)
