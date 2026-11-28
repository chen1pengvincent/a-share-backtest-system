"""Independent terminal-session and scope-evidence counterexamples."""
from copy import deepcopy

import pytest

from lqw import v04_execution as execution, v04_service as service
from lqw.store import Store, digest
from lqw.v04_inputs import Dataset
from lqw.v04_research import factor_study, backtest_dates, scope_membership_proven
from test_v04_adversarial import service_fixture, research_registration, momentum
from test_v04_backtest_terminal_signal import inputs
from test_v04_corporate_actions import action, source as corporate_source


@pytest.mark.parametrize('path', ['inline_factor', 'streaming_factor', 'account_backtest'])
def test_self_declared_single_security_proof_cannot_grant_full_market(tmp_path, path):
    value, study = inputs()
    value['full_shsz_membership_evidence'] = {
        'status': 'verified', 'source_refs': ['not-an-archived-official-source'],
        'security_ids_sha256': digest(['A']), 'start_date': value['calendar'][0],
        'end_date': value['calendar'][-1]}
    study['scope'] = 'declared_full_shsz'
    store, data = Store(tmp_path), Dataset(value)
    if path == 'account_backtest':
        result = service.backtest(store, data, momentum(), study, account_id='unbound-proof', initial_cash='10000')
    else:
        study.pop('execution_observation_end')
        factor = {'kind': 'field', 'field': 'close', 'window': 1, 'price_basis': 'raw'}
        result = factor_study(data, factor, study, detail_store=store if path == 'streaming_factor' else None)
    assert result['status'] == 'partial'
    assert result['scope_evidence_missing'] is True
    assert result['full_declared_scope_complete'] is False


@pytest.mark.parametrize('attack', ['sha_only', 'qualification_only', 'wrong_body_identity', 'unsafe_original_path'])
def test_partial_or_inconsistent_scope_chain_remains_unproven(attack):
    value = service_fixture(count=6)
    day = value['calendar'][2]
    value['full_shsz_membership_evidence'] = {
        'status': 'verified', 'source_refs': ['a' * 64], 'security_ids_sha256': digest(['A']),
        'start_date': value['calendar'][0], 'end_date': value['calendar'][-1],
        'qualification_sha256': 'b' * 64, 'historical_signal_visibility_granted': False,
        'evidence_kind': 'latest_series'}
    if attack != 'sha_only':
        value['conversion_support_manifest'] = [{'role': 'qualification', 'path': 'proofs/q.json', 'sha256': 'b' * 64}]
    if attack in {'wrong_body_identity', 'unsafe_original_path'}:
        value['source_manifest'] = [{'id': 'a' * 64, 'body_sha256': ('c' if attack == 'wrong_body_identity' else 'a') * 64,
            'body_path': '../outside.bin' if attack == 'unsafe_original_path' else 'proofs/raw.bin',
            'api': 'official_support_original', 'role': 'historical_qualification_original',
            'validated_at': day + 'T20:00:00+08:00'}]
    study = research_registration(value, scope='declared_full_shsz')
    assert scope_membership_proven(Dataset(value), study, [day]) is False


def test_tail_after_close_registration_is_retained_without_future_payment_or_new_signal(tmp_path, monkeypatch):
    value, study = inputs(); calendar = value['calendar']
    distribution = action(supplied={**corporate_source(calendar[1]), 'evidence_kind': 'recorded'},
        end_date='20251231', ann_date=calendar[0].replace('-', ''), imp_ann_date=calendar[1].replace('-', ''),
        record_date=calendar[3].replace('-', ''), ex_date=calendar[4].replace('-', ''), pay_date=calendar[4].replace('-', ''))
    value['corporate_actions'] = [distribution]
    calls, original = [], service.prepare_day
    def capture(*args, **kwargs):
        calls.append(args[4]); return original(*args, **kwargs)
    monkeypatch.setattr(service, 'prepare_day', capture)
    store = Store(tmp_path); data = Dataset(value)
    result = service.backtest(store, data, momentum(), study, account_id='after-close', initial_cash='10000',
                              corporate_policy={'tax_profile': 'cn_individual_a_share'})
    assert calls == [study['end_date']]
    right = result['account']['corporate_rights'][distribution['event_id']]
    assert right['registered_on'] == study['execution_observation_end']
    assert right['registration']['quantity'] == 100 and right['registration']['record_date'] == study['execution_observation_end']
    assert right['paid'] is False and right['entitled'] is False
    assert result['account']['cash'] == '8693.00'
    before = execution.get_account(store, 'after-close')
    again = service.backtest(store, data, momentum(), study, account_id='after-close', initial_cash='10000',
                             corporate_policy={'tax_profile': 'cn_individual_a_share'})
    assert execution.get_account(store, 'after-close') == before
    assert again['timeline'] == result['timeline'] and again['fills'] == result['fills']
    assert calls == [study['end_date']]


def test_unknown_tail_execution_does_not_claim_tail_valuation_or_extra_signal(tmp_path, monkeypatch):
    value, study = inputs()
    tail = next(row for row in value['bars'] if row['date'] == study['execution_observation_end'])
    tail['open'] = None
    calls, original = [], service.prepare_day
    def capture(*args, **kwargs):
        calls.append(args[4]); return original(*args, **kwargs)
    monkeypatch.setattr(service, 'prepare_day', capture)
    result = service.backtest(Store(tmp_path), Dataset(value), momentum(), study, account_id='unknown-tail', initial_cash='10000')
    assert calls == [study['end_date']] and result['status'] == 'partial' and not result['fills']
    assert result['timeline']['planned_signal_dates'] == result['timeline']['observed_signal_dates'] == 1
    assert result['timeline']['last_valuation_date'] == study['end_date']
    assert result['timeline']['valuation_complete'] is False
    assert result['metrics']['ending_equity'] is None


def test_non_session_study_end_uses_last_actual_signal_then_adjacent_exchange_day():
    calendar = ['2026-01-02', '2026-01-05', '2026-01-06']
    days, decisions = backtest_dates(calendar, {'start_date': '2026-01-02', 'end_date': '2026-01-04',
                                               'execution_observation_end': '2026-01-05'})
    assert days == calendar[:2] and decisions == calendar[:1]
