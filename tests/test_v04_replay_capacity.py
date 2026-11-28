"""Replay identity mapping must not retain every historical account snapshot."""
from copy import deepcopy
from datetime import datetime
import gc
import weakref

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw import v04_execution as execution, v04_runtime_history as history
from lqw.v04_replay import ReplayValues
from test_v04_execution import config, lot


def append_state(store, account_id, number, *, lots=None, tax_lots=None, padding=0):
    with store.freeze(), store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        state = execution._account(db, account_id)
        if lots is not None:
            state['lots'] = deepcopy(lots)
        if tax_lots is not None:
            state['tax_lots'] = deepcopy(tax_lots)
        # An inert test payload makes retention visible without changing the
        # mapping fields. This fixture is not a financial-ledger acceptance.
        if padding:
            state['capacity_probe'] = 'x' * padding
        state = execution._append(db, state, 'execution_configured', 'probe:' + str(number),
            {'fixture_sequence': number}, datetime.now(execution.ZONE))
    return state['last_event_id']


def seed(store, account_id='main', *, count=4, padding=0):
    execution.create_account(store, account_id=account_id, initial_cash='10000',
        initial_lots=[lot('original-lot')], execution_config=config(), strategy_family_id='fixture')
    for index in range(1, count):
        append_state(store, account_id, index, lots=[lot('lot-' + str(index)), lot('original-lot')],
            tax_lots=[{'tax_lot_id': 'tax-' + str(index)}], padding=padding)


def legacy_mapping(store, result):
    """Frozen previous implementation, used only on small fixtures."""
    values = {}
    account_id = result.get('account_id')
    if account_id:
        values[account_id] = '<replay-account>'
        events = sorted((r for r in store.iter_documents('v04_account_event') if r['account_id'] == account_id),
            key=lambda r: r['sequence'])
        for event in events:
            values[event['id']] = '<event:%s>' % event['sequence']
            for field in ('lots', 'tax_lots'):
                lots = event['state'].get(field, [])
                if isinstance(lots, dict):
                    lots = list(lots.values())
                for index, row in enumerate(lots):
                    for key in ('lot_id', 'tax_lot_id'):
                        if row.get(key) and row[key] not in values:
                            values[row[key]] = '<%s:%s:%s:%s>' % (field, event['sequence'], index, key)
    for index, fill in enumerate(result.get('fills', [])):
        if fill.get('side') == 'buy' and fill.get('lot_id'):
            values[fill['lot_id']] = '<buy-lot:%s>' % index
    for row in result.get('daily', []):
        publication = row.get('publication') or {}
        if publication.get('plan_id'):
            values[publication['plan_id']] = '<plan:%s>' % row['date']
        for index, order in enumerate(publication.get('orders', [])):
            values[order['order_id']] = '<order:%s:%s>' % (row['date'], index)
    return values


def test_actual_payloads_without_injected_id_match_legacy_identity_mapping(tmp_path):
    store = Store(tmp_path)
    seed(store)
    seed(store, 'unrelated', count=2)
    append_state(store, 'main', 5, lots=[lot('new-lot')], tax_lots={
        'b': {'tax_lot_id': 'tax-z'}, 'a': {'tax_lot_id': 'tax-a', 'lot_id': 'mixed-lot'}})
    result = {'account_id': 'main', 'fills': [{'side': 'buy', 'lot_id': 'new-lot'},
        {'side': 'sell', 'lot_id': 'original-lot'}], 'daily': [
            {'date': '2026-10-22', 'publication': {'plan_id': 'p', 'orders': [{'order_id': 'p:0'}, {'order_id': 'p:1'}]}}]}
    expected = legacy_mapping(store, result)
    actual = ReplayValues(store, result)
    assert actual.ids == expected
    events = history.account_events(store, 'main')
    assert all('id' not in event for event in events)
    assert actual.ids[events[-1]['state']['last_event_id']] == '<event:4>'
    assert actual.ids['new-lot'] == '<buy-lot:0>'
    assert actual({'event_id': events[0]['state']['last_event_id'], 'lot_id': 'original-lot',
        'tax_lot_id': 'tax-a', 'order_id': 'p:1'}) == {
        'event_id': '<event:0>', 'lot_id': '<lots:0:0:lot_id>',
        'tax_lot_id': expected['tax-a'], 'order_id': '<order:2026-10-22:1>'}


class TrackedState(dict):
    pass


def test_decoded_snapshot_retention_is_bounded_independently_of_history_length(tmp_path, monkeypatch):
    store = Store(tmp_path)
    seed(store, count=128, padding=32 * 1024)
    counters = {'alive': 0, 'peak': 0, 'decoded': 0}
    original_read, original_document = execution._read, store.get_document

    def released():
        counters['alive'] -= 1

    def tracked(value):
        if value.get('account_id') == 'main' and 'sequence' in value:
            counters['decoded'] += 1
            state = TrackedState(value['state'])
            value['state'] = state
            counters['alive'] += 1
            counters['peak'] = max(counters['peak'], counters['alive'])
            weakref.finalize(state, released)
        return value

    monkeypatch.setattr(execution, '_read', lambda *a, **kw: tracked(original_read(*a, **kw)))
    monkeypatch.setattr(store, 'get_document', lambda *a, **kw: tracked(original_document(*a, **kw)))
    mapped = ReplayValues(store, {'account_id': 'main', 'daily': [], 'fills': []})
    gc.collect()
    assert len([value for value in mapped.ids.values() if value.startswith('<event:')]) == 128
    assert counters['decoded'] == 128
    assert counters['peak'] <= 2, counters
    assert counters['alive'] == 0


def test_replay_uses_one_fixed_tip_even_if_new_event_commits_before_iteration(tmp_path, monkeypatch):
    store = Store(tmp_path)
    seed(store, count=3)
    expected = legacy_mapping(store, {'account_id': 'main', 'daily': []})
    original = history.account_events
    appended = []

    def fixed_then_append(*args, **kwargs):
        view = original(*args, **kwargs)
        appended.append(append_state(store, 'main', 99, lots=[lot('later-lot')]))
        return view

    monkeypatch.setattr(history, 'account_events', fixed_then_append)
    mapped = ReplayValues(store, {'account_id': 'main', 'daily': []})
    assert len(appended) == 1
    assert mapped.ids == expected
    assert appended[0] not in mapped.ids and 'later-lot' not in mapped.ids
    assert len(original(store, 'main')) == 4


def test_replay_does_not_decode_unrelated_accounts_or_scan_store_documents(tmp_path, monkeypatch):
    store = Store(tmp_path)
    seed(store, count=3)
    seed(store, 'unrelated', count=32, padding=32 * 1024)
    seen = []
    original = execution._read

    def read(*args, **kwargs):
        value = original(*args, **kwargs)
        if args[2] == 'v04_account_event':
            seen.append(value['account_id'])
        return value

    def no_global_scan(*args, **kwargs):
        raise AssertionError('Replay must not scan every account document')

    monkeypatch.setattr(execution, '_read', read)
    monkeypatch.setattr(store, 'iter_documents', no_global_scan)
    mapped = ReplayValues(store, {'account_id': 'main', 'daily': []})
    assert seen == ['main'] * 3
    assert 'unrelated' not in mapped.ids


def test_replay_fails_if_bound_payload_changes_before_actual_read(tmp_path, monkeypatch):
    store = Store(tmp_path)
    seed(store, count=2)
    original = history.account_events

    def corrupt_after_capture(*args, **kwargs):
        view = original(*args, **kwargs)
        with store.connect() as db:
            db.execute("UPDATE documents SET payload=replace(payload,'original-lot','tampered-lot') WHERE id=?", (view.ids[0],))
        return view

    monkeypatch.setattr(history, 'account_events', corrupt_after_capture)
    with pytest.raises(ResearchBlocked):
        ReplayValues(store, {'account_id': 'main', 'daily': []})


def test_factor_only_result_never_requests_account_history(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('No account exists in a factor-only result')
    monkeypatch.setattr(history, 'account_events', forbidden)
    assert ReplayValues(None, {'daily': [], 'fills': []}).ids == {}
