"""An indexed migration must still reconstruct the exact historical snapshot."""
from datetime import date, timedelta
import hashlib
import json

import pytest

from lqw import migration
from lqw import v04_execution as execution
from lqw.v04_corporate import account_events, registration_from_events
from lqw.store import Store, canonical, digest


CONFIG = {'model': 'strict_b', 'cash_policy': 'shrink_before_publish', 'commission_rate': '0.0001',
          'minimum_commission': '5', 'slippage_bps': '0', 'max_positions': 10,
          'max_buy_securities': 5, 'max_single_weight': '1'}


def empty_history(store, identity, count=4):
    execution.create_account(store, account_id=identity, initial_cash='1000', execution_config=CONFIG,
                             strategy_family_id='same-family', mode='historical_replay', evidence='synthetic')
    for index in range(count):
        day = (date(2012, 1, 4) + timedelta(days=index)).isoformat()
        execution.execute_open(store, identity, day, {}, business_event_id='empty-opening:' + day)
    return account_events(store, identity)


def register(store, events, identity, day):
    value = registration_from_events(events, 'account-a', 'SYNTHETIC', day)
    value.update(corporate_event_id=identity, source_refs=['synthetic-only-original'], recorded_at='2026-10-24T00:00:00+00:00')
    key = 'v04-entitlement-register-' + digest(['account-a', identity])
    return store.add_document('v04_entitlement_registration', value, key)


@pytest.mark.parametrize('corruption', ['latest_instead_of_record_day', 'foreign_tip', 'omitted_opening_events'])
def test_rehashed_zero_quantity_registration_still_requires_exact_economic_history(tmp_path, corruption):
    store = Store(tmp_path)
    events = empty_history(store, 'account-a')
    foreign = empty_history(store, 'account-b', count=1)
    past = register(store, events, 'past-registration', '2012-01-03')
    later = register(store, events, 'later-registration', '2012-01-07')
    migration._validate_db(store.path.resolve())
    target = later if corruption == 'omitted_opening_events' else past
    # Read the stored payload directly to avoid relying on document presentation.
    with store.connect() as db:
        payload = json.loads(db.execute('SELECT payload FROM documents WHERE id=?', (target['id'],)).fetchone()[0])
        if corruption == 'latest_instead_of_record_day':
            payload['account_event_id'] = events[-1]['state']['last_event_id']
        elif corruption == 'foreign_tip':
            payload['reconstruction_tip_event_id'] = foreign[-1]['state']['last_event_id']
        else:
            assert payload['quantity'] == 0 and payload['reconstruction_event_ids']
            payload['reconstruction_event_ids'] = []
        raw = canonical(payload)
        db.execute('UPDATE documents SET payload=?,payload_sha256=? WHERE id=?',
                   (raw, hashlib.sha256(raw.encode()).hexdigest(), target['id']))
    with pytest.raises(migration.MigrationError):
        migration._validate_db(store.path.resolve())


def test_lot_version_migration_keeps_history_available_for_next_corporate_event(tmp_path):
    from copy import deepcopy
    from lqw.v04_service import save_strategy
    from lqw.v04_strategy import test_strategy as strategy_fixture

    store = Store(tmp_path)
    first = strategy_fixture('momentum')
    first.update(family_id='family', name='original')
    second = deepcopy(first)
    second.update(name='new')
    second['exit']['max_hold_days'] = 10
    before, after = save_strategy(store, first)['version'], save_strategy(store, second)['version']
    lot = {'lot_id': 'held', 'security_id': 'A', 'quantity': 100, 'buy_date': '2012-01-02',
           'sellable_date': '2012-01-03', 'fill_price': '10', 'cost': '1000',
           'strategy_version': before, 'exit_version': before,
           'anchors': {'signal_low': '9.8', 'signal_close': '10', 'signal_adj_factor': '2', 'buy_adj_factor': '2'}}
    execution.create_account(store, account_id='account-a', initial_cash='1000', execution_config=CONFIG,
                             strategy_family_id='family', initial_lots=[lot], mode='historical_replay', evidence='synthetic')
    execution.migrate_lots(store, 'account-a', ['held'], after, after,
        business_event_id='explicit-lot-migration', effective_date='2012-01-04',
        reason='Explicit synthetic review', evidence={'review': 'selected lot only'})
    event = {'kind': 'corporate_action_stage', 'event_id': 'synthetic-block', 'date': '2012-01-05',
             'security_id': 'A', 'source_refs': ['synthetic-original'], 'stage': 'block',
             'block': {'id': 'synthetic-review', 'security_id': 'A', 'reason': 'missing terms',
                       'source_refs': ['synthetic-original'], 'operations': ['execution']}}
    execution.record_account_event(store, 'account-a', event, business_event_id='corporate-after-lot-migration')
    migration._validate_db(store.path.resolve())
