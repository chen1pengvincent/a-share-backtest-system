from decimal import Decimal
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest
from test_data_integrity import make_fixture, spec_fixture
from lqw.daily_verification import verify, number
from lqw.daily_backtests import DailyBacktests
from lqw.daily_statistics import research_statistics

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workflow(tmp_path):
    data = tmp_path / 'data'
    make_fixture(data)
    spec = spec_fixture()
    spec['universe']['include_codes'] = ['000001.SZ']
    spec['entry']['threshold'] = '-1'
    spec['exit']['max_hold_days'] = 1
    strategy = tmp_path / 'strategy.json'
    strategy.write_text(json.dumps(spec))
    out = tmp_path / 'out'
    args = [sys.executable, str(ROOT / 'scripts/run_verified_backtest.py'), '--data', str(data),
            '--strategy', str(strategy), '--start', '2020-01-01', '--end', '2020-01-07',
            '--tag', 'run', '--cash', '10000', '--out', str(out)]
    return args, data, out


def run(args):
    return subprocess.run(args, cwd=ROOT, text=True, capture_output=True, timeout=30)


def test_real_entry_runs_preflight_accounting_and_trace(workflow):
    args, data, out = workflow
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    check = json.loads((out / 'verification.json').read_text())
    assert check['passed'] and check['fills'] > 0
    assert DailyBacktests.completed_output(out, {'workflow_version': 'verified-daily-v1'})
    assert (out / 'decisions-run.jsonl').read_text()
    assert (out / 'execution-outcomes-run.jsonl').read_text()
    assert run(args).returncode != 0  # Existing research must not be overwritten.


def test_missing_data_never_creates_a_result(workflow):
    args, data, out = workflow
    (data / 'meta.json').write_text((data / 'meta.json').read_text() + '\n')
    result = run(args)
    assert result.returncode == 2, result.stdout + result.stderr
    assert not json.loads((out / 'preflight-run.json').read_text())['passed']
    assert not (out / 'run_manifest.json').exists()


@pytest.mark.parametrize('threshold, needed', [('1', False), ('-1', True)])
def test_unresolved_corporate_issue_is_checked_at_actual_candidate_use(workflow, threshold, needed):
    args, data, out = workflow
    strategy = Path(args[args.index('--strategy') + 1])
    spec = json.loads(strategy.read_text()); spec['entry']['threshold'] = threshold
    strategy.write_text(json.dumps(spec))
    corporate = json.loads((data / 'corporate.json').read_text())
    corporate['issues'].append({'code': 'corporate_terms_unknown', 'security_id': 'S1',
        'missing_fields': ['cash_div_tax'], 'dates': {'record_date': '20200102', 'ex_date': '20200103'}})
    (data / 'corporate.json').write_text(json.dumps(corporate))
    manifest = json.loads((data / 'manifest.json').read_text())
    manifest['files_sha256']['corporate.json'] = hashlib.sha256((data / 'corporate.json').read_bytes()).hexdigest()
    (data / 'manifest.json').write_text(json.dumps(manifest))
    result = run(args)
    preflight = json.loads((out / 'preflight-run.json').read_text())
    assert preflight['passed'] and preflight['runtime_corporate_issue_checks'] == 1
    if needed:
        assert result.returncode != 0
        failure = json.loads((out / 'run_failure.json').read_text())
        assert failure['corporate_rights']['phase'] == 'candidate_or_held_market_terms'
        assert not (out / 'run_manifest.json').exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads((out / 'verification.json').read_text())['passed']


@pytest.mark.parametrize('ordinal', [0, 1])
def test_unknown_opening_is_only_required_by_an_actual_order(workflow, ordinal):
    import numpy as np
    args, data, out = workflow
    with np.load(data / 'bars.npz') as source:
        arrays = {key: source[key] for key in source.files}
    arrays['opening_blocked'][(arrays['sid'] == ordinal) & (arrays['date'] == 3)] = -1
    np.savez_compressed(data / 'bars.npz', **arrays)
    manifest = json.loads((data / 'manifest.json').read_text())
    manifest['files_sha256']['bars.npz'] = hashlib.sha256((data / 'bars.npz').read_bytes()).hexdigest()
    (data / 'manifest.json').write_text(json.dumps(manifest))
    result = run(args)
    assert json.loads((out / 'preflight-run.json').read_text())['passed']
    if ordinal == 0:
        assert result.returncode != 0
        assert not json.loads((out / 'summary-run.json').read_text())['run_complete']
        assert 'opening_suspension_time_unknown' in (out / 'execution-outcomes-run.jsonl').read_text()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads((out / 'verification.json').read_text())['passed']


@pytest.mark.parametrize('threshold, needed', [('1', False), ('-1', True)])
def test_event_evidence_gap_blocks_owned_rights_but_not_unrelated_accounts(workflow, threshold, needed):
    from test_data_integrity import distribution
    args, data, out = workflow
    strategy = Path(args[args.index('--strategy') + 1])
    spec = json.loads(strategy.read_text())
    spec['entry']['threshold'] = threshold
    spec['exit']['max_hold_days'] = 63
    strategy.write_text(json.dumps(spec))
    event = distribution(record_date='2020-01-06', ex_date='2020-01-07',
                         share_available_date='2020-01-07', bonus_ratio='.3')
    (data / 'corporate.json').write_text(json.dumps({'distributions': [event], 'issues': [], 'share_exchanges': []}))
    manifest = json.loads((data / 'manifest.json').read_text())
    manifest['files_sha256']['corporate.json'] = hashlib.sha256((data / 'corporate.json').read_bytes()).hexdigest()
    (data / 'manifest.json').write_text(json.dumps(manifest))
    result = run(args)
    preflight = json.loads((out / 'preflight-run.json').read_text())
    assert preflight['passed'] and preflight['runtime_corporate_evidence_checks'] == 1
    if needed:
        assert result.returncode != 0
        failure = json.loads((out / 'run_failure.json').read_text())
        assert failure['corporate_rights']['phase'] == 'held_record_close'
        assert failure['corporate_rights']['problems'][0]['event_id'] == 'E1'
        assert not (out / 'run_manifest.json').exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads((out / 'verification.json').read_text())['passed']


@pytest.mark.parametrize('threshold, needed', [('1', False), ('-1', True)])
def test_unresolved_trading_rules_never_silently_remove_actual_candidates(workflow, threshold, needed):
    import numpy as np
    args, data, out = workflow
    strategy = Path(args[args.index('--strategy') + 1])
    spec = json.loads(strategy.read_text()); spec['entry']['threshold'] = threshold
    strategy.write_text(json.dumps(spec))
    with np.load(data / 'bars.npz') as source:
        arrays = {key: source[key] for key in source.files}
    selected = (arrays['sid'] == 0) & (arrays['date'] == 2)
    arrays['rule'][selected] = -1; arrays['terms_rule'][selected] = -1
    np.savez_compressed(data / 'bars.npz', **arrays)
    manifest = json.loads((data / 'manifest.json').read_text())
    manifest['files_sha256']['bars.npz'] = hashlib.sha256((data / 'bars.npz').read_bytes()).hexdigest()
    (data / 'manifest.json').write_text(json.dumps(manifest))
    result = run(args)
    quality = json.loads((out / 'preflight-run.json').read_text())
    assert quality['passed'] and quality['runtime_rule_checks'] == 2
    assert quality['runtime_corporate_issue_checks'] == 0
    if needed:
        assert result.returncode != 0
        assert 'rule unknown' in (out / 'run_failure.json').read_text() or 'rule_missing' in (out / 'execution-outcomes-run.jsonl').read_text()
        assert not (out / 'run_manifest.json').exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads((out / 'verification.json').read_text())['passed']


@pytest.mark.parametrize('scenario', ['halt_while_holding', 'unused_cap_and_adjustment'])
def test_valid_data_dependencies_survive_full_accounting(workflow, scenario):
    import numpy as np
    args, data, out = workflow
    source = np.load(data / 'bars.npz')
    arrays = {key: source[key] for key in source.files}
    source.close()
    if scenario == 'unused_cap_and_adjustment':
        arrays['adj_factor'][:] = np.nan
        arrays['circ_mv'][:] = np.nan
        arrays['circ_mv_unit'][:] = -1
    else:
        selected = (arrays['sid'] == 0) & (arrays['date'] == 4)
        arrays['suspended'][selected] = 1
        for field in ('open', 'high', 'low', 'close'):
            arrays[field][selected] = 0
        arrays['volume'][selected] = -1
    np.savez_compressed(data / 'bars.npz', **arrays)
    manifest = json.loads((data / 'manifest.json').read_text())
    manifest['files_sha256']['bars.npz'] = hashlib.sha256((data / 'bars.npz').read_bytes()).hexdigest()
    (data / 'manifest.json').write_text(json.dumps(manifest))
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    checks = json.loads((out / 'verification.json').read_text())
    assert checks['passed'] and checks['fills'] > 0
    if scenario == 'halt_while_holding':
        rows = [json.loads(line) for line in (out / 'daily-run.jsonl').read_text().splitlines()]
        assert rows[-1]['valuation_prices']['S1']['status'] == 'known_halt_last_close'


def test_python_strategy_runs_through_formal_guard_and_actual_child(workflow):
    args, data, out = workflow
    strategy = Path(args[args.index('--strategy') + 1])
    spec = json.loads(strategy.read_text())
    spec['kind'] = 'python'
    spec['source'] = '''def evaluate(context, parameters, state):
    if context["phase"] == "position_management":
        return {"exits": [], "state": state}
    rows = []
    for sid in context["securities"]:
        row = context["current"].get(sid)
        if row and row.get("close"):
            rows.append({"security_id": sid, "target_weight": ".2", "score": "1", "reason": "可用收盘价",
                "anchors": {"signal_date": context["date"], "signal_low": row["low"], "signal_close": row["close"]}})
    return {"candidates": rows, "state": state}
'''
    strategy.write_text(json.dumps(spec))
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((out / 'verification.json').read_text())['passed']


def test_default_python_history_aliases_survive_formal_entry(workflow):
    from lqw.data_integrity import infer_python_fields
    args, data, out = workflow
    strategy = Path(args[args.index('--strategy') + 1])
    spec = json.loads(strategy.read_text())
    example = json.loads((ROOT / 'audit/examples/python_momentum.json').read_text())
    spec.update(kind='python', source=example['source'], parameters={'window': 2, 'threshold': '-1'})
    fields = infer_python_fields(spec['source'])
    assert {'history.close', 'history.date', 'current.close', 'current.low', 'current.suspended', 'membership.status'} <= fields
    strategy.write_text(json.dumps(spec))
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    checks = json.loads((out / 'verification.json').read_text())
    assert checks['passed'] and checks['fills'] > 0


@pytest.mark.parametrize('expression', [
    'rows[-1][field]', 'next(row.get(field) for row in rows)',
])
def test_dynamic_fields_remain_rejected_through_history_aliases(expression):
    from lqw.data_integrity import DataIntegrityError, infer_python_fields
    source = 'def evaluate(context, parameters, state):\n    rows = context["history"].get("S1") or []\n    field = "close"\n    return ' + expression
    with pytest.raises(DataIntegrityError, match='动态字段'):
        infer_python_fields(source)



def test_partial_exit_rounds_new_quantity_after_existing_odd_reservation(tmp_path):
    from engine import Engine, trading_rule
    panel = make_fixture(tmp_path / 'data')
    rule = panel.meta['rules'][0]
    account = {'lots': [{'lot_id': 'lot', 'security_id': 'S1', 'quantity': 24720}],
               'pending_sells': {'old': {'lot_id': 'lot', 'quantity': 40}}}
    proposal = {'lot_id': 'lot', 'quantity': 12360, 'reason': 'factor_exit'}
    orders, _ = Engine._round_sells(None, [proposal], account, {'S1': {'rule': rule}})
    assert orders[0]['quantity'] == 12340
    assert trading_rule(rule).valid_quantity('sell', orders[0]['quantity'] - 40, 24720 - 40)
    full, _ = Engine._round_sells(None, [{**proposal, 'quantity': 24720}], account, {'S1': {'rule': rule}})
    assert full[0]['quantity'] == 24720


def test_halted_differential_distribution_keeps_quote_and_account_ratios_separate(workflow):
    import numpy as np
    from test_data_integrity import distribution
    args, data, out = workflow
    # A synthetic accounting experiment, run without a real-source certificate.
    args[1] = str(ROOT / 'audit/rebuild/run_backtest.py')
    strategy = Path(args[args.index('--strategy') + 1])
    spec = json.loads(strategy.read_text()); spec['exit']['max_hold_days'] = 63
    strategy.write_text(json.dumps(spec))
    event = distribution(record_date='2020-01-06', ex_date='2020-01-07',
        share_available_date='2020-01-07', bonus_ratio='.3', price_share_change_ratio='.2')
    (data / 'corporate.json').write_text(json.dumps({'distributions': [event], 'issues': [], 'share_exchanges': []}))
    with np.load(data / 'bars.npz') as source:
        arrays = {key: source[key] for key in source.files}
    selected = (arrays['sid'] == 0) & (arrays['date'] == 4)
    arrays['suspended'][selected] = 1
    for field in ('open', 'high', 'low', 'close'):
        arrays[field][selected] = 0
    np.savez_compressed(data / 'bars.npz', **arrays)
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    daily = [json.loads(line) for line in (out / 'daily-run.jsonl').read_text().splitlines()]
    halted = next(row for row in daily if row['date'] == '2020-01-07')
    # Hand calculation: last close 1 / (1 + .2), rounded to cents = .83.
    # An ordinary shareholder receives .3 shares per original share, not .2.
    assert number(halted['valuation_prices']['S1']['price']) == number('.83')
    actions = [json.loads(line) for line in (out / 'corporate-run.jsonl').read_text().splitlines()]
    bonus = next(b for day in actions for b in day.get('bonus', []))
    # The fixture owns 2,000 original shares at the record close.
    assert bonus['shares'] == 600
    checked = verify(out, data)
    assert {row['check'] for row in checked['checks'] if not row['ok']} == {'formal_preflight'}


@pytest.mark.parametrize('mutation', ['cash', 'fee', 'missing_equity', 'mark'])
def test_independent_replay_rejects_rehashed_bad_books(workflow, mutation):
    args, data, out = workflow
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    key = 'trades' if mutation == 'fee' else 'daily'
    manifest = json.loads((out / 'run_manifest.json').read_text())
    path = out / manifest['files'][key]['path']
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if mutation == 'mark':
        row = next(row for row in rows if row['valuation_prices'])
        for mark in row['valuation_prices'].values():
            mark['price'] = str(number(mark['price']) * 2)
        row['holdings_value'] = str(number(row['holdings_value']) * 2)
        row['equity'] = str(number(row['cash']) + number(row['holdings_value']) + number(row['receivables']))
    elif mutation == 'fee':
        rows[0]['fees']['commission'] = '5.01'
    elif mutation == 'cash':
        rows[0]['cash'] = '10000.01'
        rows[0]['equity'] = '10000.01'  # Arithmetic identity alone would pass.
    else:
        rows[0]['equity'] = None
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    manifest['files'][key]['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    (out / 'run_manifest.json').write_text(json.dumps(manifest))
    if mutation == 'missing_equity':
        with pytest.raises(ValueError):
            verify(out, data)
    else:
        assert not verify(out, data)['passed']


@pytest.mark.parametrize('value', [None, True, 'NaN', 'Infinity'])
def test_unknown_is_never_zero(value):
    with pytest.raises(ValueError):
        number(value)


def test_continuous_segments_do_not_reset_capital():
    rows = [{'date': '2021-12-31', 'equity': '110'}, {'date': '2022-01-04', 'equity': '99'}]
    result = research_statistics(rows, [], [], [], '100', {'cagr': -.01, 'max_drawdown': .1})
    assert result['annual'][1]['initial'] == 110
    assert result['annual'][1]['total_return'] == pytest.approx(-.1)
    assert result['fees_to_positive_gross_profit'] is None
    assert result['payoff_ratio'] is None


@pytest.mark.parametrize('change', ['runtime_timestamp', 'cash_cent'])
def test_economic_determinism_ignores_timestamp_but_detects_money(workflow, tmp_path, change):
    import shutil
    from scripts.compare_verified_runs import compare_runs
    args, data, out = workflow
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    other = tmp_path / 'copy'
    shutil.copytree(out, other)
    manifest = json.loads((other / 'run_manifest.json').read_text())
    key = 'decisions' if change == 'runtime_timestamp' else 'daily'
    path = other / manifest['files'][key]['path']
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if change == 'runtime_timestamp':
        rows[0]['plan']['calculation_completed_at'] = '2030-01-01T12:00:00+08:00'
    else:
        rows[0]['cash'] = str(number(rows[0]['cash']) + number('.01'))
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    manifest['files'][key]['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    (other / 'run_manifest.json').write_text(json.dumps(manifest))
    assert compare_runs(out, other)['ok'] == (change == 'runtime_timestamp')


def test_delisting_simulation_completes_independent_cash_and_closed_position(workflow):
    args, data, out = workflow
    meta = json.loads((data / 'meta.json').read_text())
    meta['securities'][0]['delist_date'] = '2020-01-07'
    (data / 'meta.json').write_text(json.dumps(meta))
    manifest = json.loads((data / 'manifest.json').read_text())
    manifest['files_sha256']['meta.json'] = hashlib.sha256((data / 'meta.json').read_bytes()).hexdigest()
    (data / 'manifest.json').write_text(json.dumps(manifest))
    strategy = Path(args[args.index('--strategy') + 1]); spec = json.loads(strategy.read_text())
    spec['exit']['max_hold_days'] = 63; strategy.write_text(json.dumps(spec))
    result = run(args + ['--delisting-policy', 'last_close_cash'])
    assert result.returncode == 0, result.stdout + result.stderr
    verification = json.loads((out / 'verification.json').read_text())
    assert verification['passed']
    closed = [json.loads(v) for v in (out / 'closed-trades-run.jsonl').read_text().splitlines()]
    assert closed and any(Decimal(v.get('delisting_cash', 0)) > 0 for v in closed)


def test_open_targets_end_to_end_and_saved_intent_resume(workflow, tmp_path, monkeypatch):
    from test_daily_resume import interrupt
    from scripts import run_verified_backtest as runner
    from scripts.compare_verified_runs import compare_runs
    args, data, out = workflow
    path = Path(args[args.index('--strategy') + 1]); spec = json.loads(path.read_text())
    spec.update(kind='python', source='''def evaluate(context, parameters, state):
    day = context["date"]
    state = {"rebalance": day in ["2020-01-01", "2020-01-06"], "selected": ["S1"] if day < "2020-01-06" else []}
    return {"candidates": [], "exits": [], "state": state}
''')
    path.write_text(json.dumps(spec)); args += ['--rebalance-at-open']
    baseline = tmp_path / 'baseline'
    full = run([str(baseline) if x == str(out) else x for x in args])
    assert full.returncode == 0, full.stdout + full.stderr
    interrupt((args, data, out), monkeypatch)
    assert runner.main(args[2:] + ['--resume', '--checkpoint-every', '2']) == 0
    assert compare_runs(out, baseline)['ok']
    check = json.loads((out / 'verification.json').read_text())
    assert check['passed'] and check['fills'] == 2


def test_fractional_simulation_full_result_is_independently_recomputed(workflow):
    from test_data_integrity import distribution
    args, data, out = workflow
    strategy = Path(args[args.index('--strategy') + 1]); spec = json.loads(strategy.read_text())
    spec['exit']['max_hold_days'] = 63; strategy.write_text(json.dumps(spec))
    event = distribution(record_date='2020-01-06', ex_date='2020-01-07', pay_date='2020-01-07',
                         share_available_date='2020-01-07', bonus_ratio='.00075', source_refs=['synthetic-terms'])
    (data / 'corporate.json').write_text(json.dumps({'distributions': [event], 'issues': [], 'share_exchanges': []}))
    manifest = json.loads((data / 'manifest.json').read_text())
    manifest['files_sha256']['corporate.json'] = hashlib.sha256((data / 'corporate.json').read_bytes()).hexdigest()
    (data / 'manifest.json').write_text(json.dumps(manifest))
    # This synthetic arithmetic example makes no claim of a real issuer original.
    args[1] = str(ROOT / 'audit/rebuild/run_backtest.py')
    result = run(args + ['--fractional-shares', 'account_nearest'])
    assert result.returncode == 0, result.stdout + result.stderr
    checked = verify(out, data)
    assert [c['check'] for c in checked['checks'] if not c['ok']] == ['formal_preflight']
    assert any(c['check'] == 'fractional_account_allocation' and c['ok'] for c in checked['checks'])
