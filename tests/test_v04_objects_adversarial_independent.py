"""Independent interrupted-ledger recovery and bounded-summary checks."""
from copy import deepcopy
import json

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw import v04_service as service, v04_execution as execution, v04_objects as objects
from lqw.migration import export_workspace, import_workspace
from test_v04_adversarial import service_fixture, research_registration, momentum


def full_record():
    return {'date': '2026-01-05', 'execution_date': '2026-01-06',
        'evaluation': {'status': 'ready', 'date': '2026-01-05', 'strategy_version': 'strategy',
            'state': {'history': ['完整状态'], 'counter': 3},
            'candidates': [{'security_id': 'A', 'reason': '完整理由'}]},
        'draft': {'account_id': 'account', 'orders': [{'security_id': 'A', 'quantity': 100}],
            'request': {'market_by_sid': {'A': {'close': '10.00'}}}},
        'input_manifest': {'id': 'manifest', 'sources': [{'id': 'original'}], 'securities': ['A']}}


@pytest.mark.parametrize('attack', ['unknown_version', 'missing_version', 'wrong_count',
    'bool_count', 'float_bytes', 'wrong_hash', 'missing_hash', 'extra_payload'])
def test_summary_requires_exact_version_counts_identity_and_types(attack):
    full = full_record(); summary = objects.prepared_summary(full)
    if attack == 'unknown_version': summary['summary_schema_version'] = 'v04-day-summary-3'
    elif attack == 'missing_version': summary.pop('summary_schema_version')
    elif attack == 'wrong_count': summary['evaluation']['row_counts']['candidates'] = 0
    elif attack == 'bool_count': summary['evaluation']['row_counts']['candidates'] = True
    elif attack == 'float_bytes': summary['object_bytes'] = float(summary['object_bytes'])
    elif attack == 'wrong_hash': summary['object_sha256'] = '0' * 64
    elif attack == 'missing_hash': summary.pop('object_sha256')
    elif attack == 'extra_payload': summary['draft']['market_by_sid'] = {'A': {'close': '999'}}
    with pytest.raises(ResearchBlocked): objects.validate_summary(full, summary)


@pytest.mark.parametrize('attack', ['same_count_different_full_object', 'missing_reference', 'wrong_reference_hash', 'wrong_reference_size'])
def test_external_ref_never_substitutes_a_different_complete_record(tmp_path, attack):
    store = Store(tmp_path); full = full_record()
    summary = objects.prepared_summary(full); reference = objects.write_object(store, full)
    if attack == 'same_count_different_full_object':
        altered = deepcopy(full); altered['draft']['request']['market_by_sid']['A']['close'] = '99.00'
        reference = objects.write_object(store, altered)
    elif attack == 'missing_reference': reference = None
    elif attack == 'wrong_reference_hash': reference['object_sha256'] = '1' * 64
    elif attack == 'wrong_reference_size': reference['object_bytes'] += 1
    with pytest.raises(ResearchBlocked):
        objects.resolve_summary(store.root, summary, reference, external=True)


def test_actual_sixty_four_kib_summary_limit_blocks_without_truncating_saved_object(tmp_path):
    full = full_record(); token = '界' * 682  # 2046 UTF-8 bytes per individually permitted scalar.
    groups = {
        None: ('date', 'status', 'execution_date'),
        'evaluation': ('status', 'strategy_version', 'date'),
        'draft': ('account_id', 'account_revision', 'strategy_family_id', 'signal_date', 'execute_date', 'mode', 'status', 'reserved_cash', 'remaining_frozen_cash'),
        'publication': ('plan_id', 'plan_sha256', 'status', 'account_id', 'signal_date', 'execute_date', 'account_revision'),
        'execution': ('status', 'account_id', 'execute_date', 'event_id', 'account_event_id', 'opening_id', 'id'),
        'input_manifest': ('id', 'dataset_id', 'business_date', 'decision_at', 'input_sha256', 'row_count', 'source_resolution_complete', 'evidence_kind', 'evidence_type'),
        'valuation': ('date', 'cash', 'equity', 'holdings_value', 'receivables', 'tax_payables', 'status')}
    for group, keys in groups.items():
        target = full if group is None else full.setdefault(group, {})
        target.update({key: token for key in keys})
    store = Store(tmp_path); reference = objects.write_object(store, full)
    assert reference['object_bytes'] > 64 * 1024
    with pytest.raises(ResearchBlocked, match='64KiB'): objects.prepared_summary(full)
    assert objects.read_object(store.root, reference) == full


def old_summary(full):
    value = deepcopy(full); evaluation = value.pop('evaluation', {})
    value['evaluation'] = {key: deepcopy(evaluation[key]) for key in ('status', 'state', 'strategy_version', 'date') if key in evaluation}
    value['evaluation']['row_counts'] = {key: len(rows) for key, rows in evaluation.items() if isinstance(rows, list)}
    value['details_external'] = True
    return value


def test_legacy_checkpoint_migration_after_committed_fill_resumes_once_and_keeps_full_decisions(tmp_path, monkeypatch):
    raw = service_fixture(count=9); strategy = momentum()
    study = research_registration(raw)
    study.update(start_date=raw['calendar'][2], end_date=raw['calendar'][5], execution_observation_end=raw['calendar'][6])
    store = Store(tmp_path / 'original'); saved = service.save_dataset(store, raw)
    service.save_strategy(store, strategy); data = service.load_dataset(store, saved['id'])
    add_original = store.add_document
    def add_old(kind, value, document_id=None):
        if kind in {'v04_preparation', 'v04_backtest_step'}:
            value = deepcopy(value)
            field = 'prepared' if kind == 'v04_preparation' else 'record'
            if value.get(field + '_ref'):
                value[field] = old_summary(objects.read_object(store.root, value[field + '_ref']))
        return add_original(kind, value, document_id)
    monkeypatch.setattr(store, 'add_document', add_old)
    execute_original = service.execute_day
    def execute_and_interrupt(*args, **kwargs):
        result = execute_original(*args, **kwargs)
        if result['fills']: raise RuntimeError('interrupted only after fill was committed')
        return result
    monkeypatch.setattr(service, 'execute_day', execute_and_interrupt)
    with pytest.raises(RuntimeError, match='committed'):
        service.backtest(store, data, strategy, study, account_id='legacy-fill', initial_cash='10000', stream_details=True)
    account_after_fill = execution.get_account(store, 'legacy-fill')
    assert account_after_fill['lots']
    monkeypatch.setattr(service, 'execute_day', execute_original)
    monkeypatch.setattr(store, 'add_document', add_original)
    restored = Store(import_workspace(export_workspace(store)['path'], tmp_path / 'restored')['path'])
    restored_data = service.load_dataset(restored, saved['id'])
    result = service.backtest(restored, restored_data, strategy, study,
        account_id='legacy-fill', initial_cash='10000', stream_details=True)
    fresh = Store(tmp_path / 'fresh'); service.save_dataset(fresh, raw); service.save_strategy(fresh, strategy)
    expected = service.backtest(fresh, service.load_dataset(fresh, saved['id']), strategy, study,
        account_id='legacy-fill', initial_cash='10000', stream_details=True)
    for key in ('economic_account', 'metrics', 'fills', 'timeline', 'equity_curve'):
        assert result[key] == expected[key], key
    actual_records = list(objects.iter_daily_records(restored, result))
    expected_records = list(objects.iter_daily_records(fresh, expected))
    # Creation/validation timestamps vary between fresh workspaces; the business
    # decisions and complete state do not.
    for actual, wanted in zip(actual_records, expected_records):
        assert actual['evaluation'] == wanted['evaluation']
        assert actual['access_scope'] == wanted['access_scope']
    assert len(actual_records) == len(expected_records) == 4
    assert all(row['summary_schema_version'] == 'v04-day-summary-2' for row in result['daily'])
    before = execution.get_account(restored, 'legacy-fill')
    repeated = service.backtest(restored, restored_data, strategy, study,
        account_id='legacy-fill', initial_cash='10000', stream_details=True)
    assert execution.get_account(restored, 'legacy-fill') == before
    assert repeated['fills'] == result['fills']
    final = Store(import_workspace(export_workspace(restored)['path'], tmp_path / 'final')['path'])
    assert execution.get_account(final, 'legacy-fill') == before
    assert list(objects.iter_daily_records(final, result)) == actual_records
