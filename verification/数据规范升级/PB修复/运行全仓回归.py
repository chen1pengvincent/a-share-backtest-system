"""运行两个测试目录，从 pytest 摘要、JUnit 和分档反例原件生成正式回执。"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory, NamedTemporaryFile
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
BUNDLE = HERE.parents[2] / '股票系统交接包-v3.1.1'
SOURCE = BUNDLE / 'source'
PYTHON = SOURCE / '.venv/bin/python'
SPEC = BUNDLE / 'docs/TUSHARE_DATA_SPEC.md'
FINANCE = {
    'test_derived_financial_preflight', 'test_financial_valuation', 'test_financial_valuation_build',
    'test_release_financial_carry', 'test_precision_equity_evidence',
}
OPERATIONS_SCRIPTS = ('update_daily_precision.py', 'collect_release_increment.py',
                      'stage_release_increment.py', 'extend_release_runtime.py',
                      'build_precision_runtime.py', 'precision_equity.py', 'prepare_settlement_view.py')


def spec_digest():
    return hashlib.sha256(SPEC.read_bytes()).hexdigest()


def operations_hashes():
    paths = [Path('source/scripts') / name for name in OPERATIONS_SCRIPTS]
    return {path.as_posix(): hashlib.sha256((BUNDLE/path).read_bytes()).hexdigest() for path in paths}


def certify(log_text, xml_path, return_code, grading_code, initial_spec, initial_operations):
    if return_code or grading_code:
        raise RuntimeError(f'子进程失败：pytest {return_code}，分档反例 {grading_code}')
    if spec_digest() != initial_spec:
        raise ValueError('测试期间规范文件发生变化')
    summaries = [line for line in log_text.splitlines()
                 if re.match(r'^\d+ passed\b.*\bin [\d.]+s\b', line)]
    if len(summaries) != 1:
        raise ValueError('缺少单次 pytest 的完整汇总')
    counts = {name: int(count) for count, name in re.findall(
        r'(\d+) (subtests passed|passed|skipped|failed|errors?|warnings?|xfailed|xpassed)\b', summaries[0])}
    cases = ET.parse(xml_path).findall('.//testcase')
    passed = [c for c in cases if all(c.find(tag) is None for tag in ('error', 'failure', 'skipped'))]
    # unittest subtests can contribute several skipped elements to one JUnit testcase.
    if len(passed) != counts['passed'] or sum(len(c.findall('skipped')) for c in cases) != counts.get('skipped', 0):
        raise ValueError('pytest 汇总和 JUnit 通过/跳过计数不一致')
    if (any(c.find('error') is not None or c.find('failure') is not None for c in cases)
            or any(counts.get(k, 0) for k in ('failed', 'error', 'errors', 'xfailed', 'xpassed'))):
        raise ValueError('检测到失败、错误、预期失败或意外通过')

    def suite_total(names):
        return sum(bool(names.intersection(c.get('classname', '').split('.'))) for c in passed)

    finance = suite_total(FINANCE)
    grading = suite_total({'test_pb_grading_contract'})
    operations = suite_total({'test_daily_precision_operations'})
    settlement = suite_total({'test_daily_settlement_view'})
    independent = json.loads((HERE/'分档反例核验.json').read_bytes())
    if finance != 33 or grading != 17 or operations < 8 or not settlement:
        raise ValueError(f'专项通过数不足：财务 {finance}，分档 {grading}，增量 {operations}，结算 {settlement}')
    if len(independent) != 17 or not all(v is True for v in independent.values()) or '17 项通过' not in log_text:
        raise ValueError('独立分档反例核验未闭合')
    final_operations = operations_hashes()
    if initial_operations != final_operations:
        raise ValueError('测试期间运维脚本摘要发生变化，本次结果不能签发')
    result = dict(passed=counts['passed'], skipped=counts.get('skipped', 0), failed=0, errors=0,
                  warnings=counts.get('warning', counts.get('warnings', 0)), xfailed=0, xpassed=0,
                  subtests_passed=counts.get('subtests passed', 0), finance33=finance, grading17=grading,
                  finance_in_pytest=True, grading_in_pytest=True, daily_operations=operations,
                  settlement_view=settlement,
                  standalone_grading_passed=len(independent), spec_sha256=initial_spec,
                  operations_sha256_start=initial_operations, operations_sha256_end=final_operations,
                  command_exit=return_code, standalone_exit=grading_code)
    with NamedTemporaryFile('w', dir=HERE, encoding='utf-8', delete=False) as staged:
        staged.write(log_text.rstrip() + '\nPYTEST_RESULT ' + json.dumps(result, ensure_ascii=False) + '\n')
    Path(staged.name).replace(HERE/'全仓回归.log')
    return result


def main():
    current_spec = spec_digest()
    initial_operations = operations_hashes()
    started = datetime.now(timezone.utc).isoformat()
    with TemporaryDirectory() as tmp:
        xml = Path(tmp) / 'results.xml'
        command = [str(PYTHON), '-m', 'pytest', '-q', '--tb=short', '-ra', 'tests', 'audit/tests', '--junitxml', str(xml)]
        pytest = subprocess.run(command, cwd=SOURCE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print(pytest.stdout, flush=True)
        if pytest.returncode:
            raise SystemExit(pytest.returncode)
        script = HERE / '分档反例核验.py'
        standalone = subprocess.run([PYTHON, script], cwd=SOURCE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print(standalone.stdout, flush=True)
        transcript = (f'运行目录 {SOURCE}\n开始时间 {started}\n$ .venv/bin/python -m pytest -q --tb=short -ra tests audit/tests '
                      f'--junitxml=<临时目录>/results.xml\n{pytest.stdout}\n$ .venv/bin/python {script}\n{standalone.stdout}')
        print(certify(transcript, xml, pytest.returncode, standalone.returncode, current_spec, initial_operations))


if __name__ == '__main__':
    main()
