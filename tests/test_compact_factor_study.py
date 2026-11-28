import json
import hashlib
from pathlib import Path
import subprocess
import sys

import pytest
from test_data_integrity import make_fixture
from factor_dataset import CompactFactorDataset
from lqw.v04_strategy import compute_factor
from lqw.v04_research import diagnostics, split_by_label_intervals
from lqw.v04_scope import full_membership_evidence, membership_bound

ROOT = Path(__file__).resolve().parents[1]


def scoped_panel(folder):
    panel = make_fixture(folder)
    original = folder / 'membership-original.bin'
    original.write_bytes(b'official membership fixture')
    identity = hashlib.sha256(original.read_bytes()).hexdigest()
    for row in panel.securities:
        row['membership_intervals'] = [{'start': '2020-01-01', 'end_exclusive': '2020-01-09',
                                       'status': 'known', 'source_refs': [identity]}]
    review = {'schema': 'lqw-independent-official-daily-membership-review-v3',
              'scope_closed_for_window': True, 'historical_signal_visibility_granted': False,
              'unknown_membership_intervals': 0, 'retained_candidate_count': len(panel.securities),
              'securities': panel.securities, 'sources': [{'id': identity}],
              'reviewed_window': {'start': '2020-01-01', 'end_exclusive': '2020-01-09'}}
    review_path = folder / 'membership-review.json'
    review_path.write_text(json.dumps(review))
    review_identity = hashlib.sha256(review_path.read_bytes()).hexdigest()
    sources = [{'id': identity, 'body_sha256': identity, 'body_path': original.name,
                'api': 'official_support_original'}]
    panel.meta.update(evidence_kind='latest_series', source_evidence_id='official-membership',
                      source_manifest=sources, conversion_support_manifest=[
                          {'role': 'qualification', 'path': review_path.name, 'sha256': review_identity}],
                      full_shsz_membership_evidence=full_membership_evidence(
                          review, panel.securities, sources, review_identity))
    manifest = json.loads((folder / 'manifest.json').read_text())
    manifest['files_sha256'].update({original.name: identity, review_path.name: review_identity})
    (folder / 'manifest.json').write_text(json.dumps(manifest))
    return panel, original


def test_compact_factor_restores_verified_full_membership(tmp_path):
    panel, _ = scoped_panel(tmp_path / 'data')
    dataset = CompactFactorDataset(panel)
    assert membership_bound(dataset)
    assert not membership_bound(CompactFactorDataset(panel, ['000001.SZ']))
    dataset.securities['S1']['membership_intervals'][0]['status'] = 'excluded'
    assert not membership_bound(dataset)


@pytest.mark.parametrize('attack', ['missing_original', 'changed_original', 'changed_scope', 'unregistered'])
def test_compact_factor_cannot_restore_invalid_scope(tmp_path, attack):
    folder = tmp_path / 'data'
    panel, original = scoped_panel(folder)
    if attack == 'missing_original':
        original.unlink()
    elif attack == 'changed_original':
        original.write_bytes(b'forged official membership')
    elif attack == 'changed_scope':
        panel.securities[0]['membership_intervals'][0]['status'] = 'excluded'
    else:
        (folder / 'manifest.json').write_text('{}')
    assert not membership_bound(CompactFactorDataset(panel))


def test_compact_context_does_not_reveal_future_rows(tmp_path):
    panel = make_fixture(tmp_path / 'data')
    data = CompactFactorDataset(panel, ['000001.SZ'])
    before = data.context('2020-01-03', history_window=2)
    panel.arrays['close'][panel.arrays['date'] > 2] = 9999999
    assert data.context('2020-01-03', history_window=2) == before
    assert all(row['date'] <= '2020-01-03' for rows in before['history'].values() for row in rows)
    assert before['calendar_through_date'][-1] == '2020-01-03'


def test_python_factor_matches_field_factor(tmp_path):
    data = CompactFactorDataset(make_fixture(tmp_path / 'data'), ['000001.SZ'])
    context = data.context('2020-01-03', history_window=2)
    source = '''def evaluate(context, parameters, state):
    return {"factors": {sid: {"status": "known", "value": context["current"][sid]["close"], "reason": None} for sid in context["securities"]}}
'''
    python = {'kind': 'python', 'window': 2, 'price_basis': 'raw', 'source': source, 'version': 'test'}
    field = {'kind': 'field', 'field': 'close', 'window': 2, 'price_basis': 'raw'}
    assert compute_factor(python, context, context['securities']) == compute_factor(field, context, context['securities'])


def test_python_guard_survives_serialization_and_rejects_undeclared_get(tmp_path):
    from lqw.data_integrity import infer_requirement, RequirementGuard
    from lqw.v04_strategy import test_strategy as make_strategy, _python_context
    from lqw.v04_python import run_python
    from lqw.contracts import ResearchBlocked
    data = CompactFactorDataset(make_fixture(tmp_path / 'data'), ['000001.SZ'])
    context = data.context('2020-01-03', history_window=2)
    guard = RequirementGuard(infer_requirement(make_strategy(), '2020-01-01', '2020-01-07'))
    source = 'def evaluate(context, parameters, state):\n    return {"value": context["current"][context["securities"][0]].get("amount")}\n'
    child = _python_context(guard.context(context), context['securities'], [], 'entries')
    assert 'amount' not in child['current'][context['securities'][0]]
    with pytest.raises(ResearchBlocked) as error:
        run_python(source, child, resource_profile='market')
    assert error.value.code == 'python_data_requirement'
    factor = {'kind': 'python', 'window': 1, 'price_basis': 'raw', 'source':
        'def evaluate(context, parameters, state):\n    return {"factors": {sid: {"status": "known", "value": context["current"][sid]["close"]} for sid in context["securities"]}}\n'}
    assert compute_factor(factor, guard.context(context), context['securities'])[context['securities'][0]]['status'] == 'known'


def test_factor_cli_exports_complete_denominator_and_missing_labels(tmp_path):
    data = tmp_path / 'data'
    make_fixture(data)
    study = {'question': 'q', 'hypothesis': 'h', 'control': 'c', 'seen_history': 'explored',
             'selection_process': 'manual', 'conclusion_policy': 'retain negatives', 'scope': 'declared_full_shsz',
             'start_date': '2020-01-02', 'end_date': '2020-01-06', 'groups': 2,
             'label': {'horizon': 2, 'as_of': '2020-01-06', 'definition': 'next_open_raw_close'}}
    (tmp_path / 'study.json').write_text(json.dumps(study))
    (tmp_path / 'factor.json').write_text(json.dumps({'kind': 'field', 'field': 'close', 'window': 1, 'price_basis': 'raw'}))
    out = tmp_path / 'result'
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/run_factor_study.py'), '--data', str(data),
        '--factor', str(tmp_path / 'factor.json'), '--study', str(tmp_path / 'study.json'), '--out', str(out)],
        cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((out / 'factor-report.json').read_text())
    rows = [json.loads(line) for line in (out / 'factor-rows.jsonl').read_text().splitlines()]
    assert len(rows) == report['row_count'] == report['coverage']['expected'] == 5
    assert any(row['label_status'] == 'not_mature' for row in rows)
    assert report['status'] == 'partial' and report['scope_evidence_missing']
    assert report['evidence_kind'] == 'synthetic'


def test_rank_ic_and_group_return_use_hand_calculated_example():
    rows = [{'date': '2020-01-01', 'security_id': str(i), 'factor_status': 'known', 'factor_value': str(i),
             'label_status': 'mature', 'label_value': str(i / 100)} for i in range(1, 5)]
    actual = diagnostics(rows, groups=2)['daily'][0]
    assert actual['rank_ic'] == pytest.approx(1)
    assert float(actual['high_minus_low']) == pytest.approx(.02)
    for row in rows:
        row['factor_value'] = '1'
    assert diagnostics(rows, groups=2)['daily'][0]['rank_ic'] is None


def test_only_actual_future_label_overlap_is_purged():
    rows = [{'date': '2020-01-01', 'label_end': '2020-01-03'},
            {'date': '2020-01-02', 'label_end': '2020-01-06'},
            {'date': '2020-01-06', 'label_end': '2020-01-08'}]
    split = split_by_label_intervals(rows, '2020-01-02', '2020-01-06')
    assert len(split['training']) == len(split['purged_overlap']) == len(split['validation']) == 1


def test_factor_cli_resumes_saved_days_and_rejects_changed_factor(tmp_path, monkeypatch):
    from scripts import run_factor_study as runner
    from lqw import v04_streaming
    data = tmp_path / 'data'
    make_fixture(data)
    factor = {'kind': 'field', 'field': 'close', 'window': 1, 'price_basis': 'raw'}
    study = {'question': 'q', 'hypothesis': 'h', 'control': 'c', 'seen_history': 'explored',
             'selection_process': 'manual', 'conclusion_policy': 'retain negatives', 'scope': 'declared_full_shsz',
             'start_date': '2020-01-02', 'end_date': '2020-01-06', 'groups': 2,
             'label': {'horizon': 2, 'as_of': '2020-01-06', 'definition': 'next_open_raw_close'}}
    for name, value in [('factor', factor), ('study', study)]:
        (tmp_path / (name + '.json')).write_text(json.dumps(value))
    out = tmp_path / 'resumed'
    args = ['--data', str(data), '--factor', str(tmp_path / 'factor.json'),
            '--study', str(tmp_path / 'study.json'), '--out', str(out)]
    original = v04_streaming._factor_day
    def interrupted(dataset, definition, registration, day):
        if day == '2020-01-03':
            raise KeyboardInterrupt('factor interruption')
        return original(dataset, definition, registration, day)
    with monkeypatch.context() as patcher:
        patcher.setattr(v04_streaming, '_factor_day', interrupted)
        with pytest.raises(KeyboardInterrupt):
            runner.main(args)
    (tmp_path / 'factor.json').write_text(json.dumps({**factor, 'field': 'open'}))
    with pytest.raises(ValueError, match='已改变'):
        runner.main(args + ['--resume'])
    (tmp_path / 'factor.json').write_text(json.dumps(factor))
    evaluated = []
    def recording(dataset, definition, registration, day):
        evaluated.append(day)
        return original(dataset, definition, registration, day)
    with monkeypatch.context() as patcher:
        patcher.setattr(v04_streaming, '_factor_day', recording)
        runner.main(args + ['--resume'])
    assert evaluated == ['2020-01-03', '2020-01-06']
    baseline = tmp_path / 'baseline'
    runner.main([str(baseline) if value == str(out) else value for value in args])
    assert (out / 'factor-rows.jsonl').read_bytes() == (baseline / 'factor-rows.jsonl').read_bytes()
    resumed = json.loads((out / 'factor-report.json').read_text())
    complete = json.loads((baseline / 'factor-report.json').read_text())
    for key in ('coverage', 'diagnostics', 'row_count', 'rank_stability'):
        assert resumed[key] == complete[key]
