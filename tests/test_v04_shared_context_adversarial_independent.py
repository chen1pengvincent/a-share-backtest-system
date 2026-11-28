"""Cross-implementer JSON, reachability and lifecycle checks for shared windows."""
import gc
import hashlib
import json
import random
import sys
from collections import OrderedDict

import pytest

from lqw import v04_partitioned as storage
from lqw.v04_immutable import SharedJSONPool, frozen_row, thaw_json
from lqw.v04_inputs import dataset_json_chunks
from test_v04_rolling_context import fixture, saved


def bytes_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def reachable_bytes(*roots, externally_owned=()):
    """Independent iterative object walk; follows proxy backing dictionaries."""
    seen = {id(x) for x in externally_owned}
    pending = list(roots)
    total = 0
    while pending:
        value = pending.pop()
        if id(value) in seen or isinstance(value, type):
            continue
        seen.add(id(value)); total += sys.getsizeof(value)
        if isinstance(value, (str, bytes, int, float, bool)) or value is None:
            continue
        pending.extend(gc.get_referents(value))
    return total


def assert_charged(reader):
    if reader._rolling:
        observed = reachable_bytes(reader._rolling, reader._origin_usage, externally_owned=reader.calendar)
        assert observed <= reader._rolling_bytes, (observed, reader._rolling_bytes)
        assert reader._rolling_bytes <= storage.ROLLING_CACHE_BYTES
    else:
        assert reader._rolling_bytes == reader._rolling_overhead_bytes == reader._origin_usage_bytes == 0
        assert not reader._origin_usage
    pool = reader._shared_json_pool
    # The fixed empty pool container belongs to reader baseline. Allocated
    # entry capacity and its referents must be covered by retained charges.
    occupied = max(0, reachable_bytes(pool.entries) - sys.getsizeof(OrderedDict()))
    assert occupied <= pool.size, (occupied, pool.size)
    assert pool.size <= pool.maximum_bytes and len(pool.entries) <= pool.maximum_items


@pytest.mark.parametrize('origins', [False, True])
def test_random_window_navigation_eviction_and_retained_contexts(tmp_path, monkeypatch, origins):
    value = fixture(count=44, securities=9, origins=origins)
    for row in value['bars']:
        if row['security_id'] == 'S8': row['suspended'] = True
        row['rule'] = {'identity': 'R', 'source_refs': ['a' * 64], 'text': '审计\n' * 90}
        row['rule_evidence'] = {'source_refs': ['a' * 64], 'known_at': '2022-01-01T00:00:00+00:00'}
        row['next_session']['rule'] = dict(row['rule'])
    memory, reader, _ = saved(tmp_path, value)
    reader._shared_json_pool = SharedJSONPool(maximum_bytes=2200, maximum_items=5)
    rng = random.Random(711709 + origins)
    retained = []
    for n in range(75):
        monkeypatch.setattr(storage, 'ROLLING_CACHE_BYTES', rng.choice([1, 4500, 45000, 160000, 500000]))
        on = memory.calendar[rng.randrange(len(memory.calendar))]
        window = rng.choice([1, 2, 5, 18, 80])
        ids = None if n % 3 else [f'S{x}' for x in rng.sample(range(9), rng.randrange(1, 10))]
        expected = memory.context(on, history_window=window, securities=ids)
        actual = reader.context(on, history_window=window, securities=ids, readonly_history=True)
        assert actual == expected
        assert b''.join(dataset_json_chunks(actual)) == bytes_json(expected)
        assert_charged(reader)
        if n % 15 == 0:
            retained.append((actual, hashlib.sha256(bytes_json(expected)).hexdigest()))
    for context, digest in retained:
        assert hashlib.sha256(b''.join(dataset_json_chunks(context))).hexdigest() == digest
    reader.close()
    assert_charged(reader)
    for context, digest in retained:
        assert hashlib.sha256(b''.join(dataset_json_chunks(context))).hexdigest() == digest


def test_many_empty_long_identity_windows_charge_index_growth(tmp_path, monkeypatch):
    value = fixture(count=6, securities=95); value['bars'] = []
    for row in value['securities']: row['security_id'] += '_' + '身份' * 140
    memory, reader, _ = saved(tmp_path, value)
    monkeypatch.setattr(storage, 'ROLLING_CACHE_BYTES', 9000)
    actual = reader.context(memory.calendar[-1], history_window=2, readonly_history=True)
    assert b''.join(dataset_json_chunks(actual)) == bytes_json(memory.context(memory.calendar[-1], history_window=2))
    assert_charged(reader)
    assert 0 < len(reader._rolling) < 95
    reader._clear_rolling()
    assert_charged(reader)
    reader.close()


def test_shared_proofs_survive_pool_eviction_with_separate_mutable_copies():
    pool = SharedJSONPool(maximum_bytes=5000, maximum_items=2)
    proof = {'rule': {'identity': 'rule', 'source_refs': ['a' * 64], 'label': '法则\n' * 90},
             'next_session': {'rule': {'identity': 'rule', 'source_refs': ['a' * 64], 'label': '法则\n' * 90}}}
    first = frozen_row(dict(proof, security_id='A', close='10'), pool=pool)
    second = frozen_row(dict(proof, security_id='B', close='20'), pool=pool)
    before = [bytes_json(thaw_json(row)) for row in (first, second)]
    for i in range(80): frozen_row({'rule': {'label': str(i) * 200}, 'security_id': str(i)}, pool=pool)
    pool.clear()
    copied = thaw_json({'rows': [first, second]})
    copied['rows'][0]['rule']['source_refs'].append('forged')
    assert copied['rows'][1]['rule']['source_refs'] == ['a' * 64]
    assert copied['rows'][0]['next_session']['rule']['source_refs'] == ['a' * 64]
    assert [bytes_json(thaw_json(row)) for row in (first, second)] == before
    with pytest.raises((TypeError, AttributeError)):
        first['rule']['source_refs'].append('forged')


@pytest.mark.parametrize('cap', [0, 1, 650, 1400, 7000])
def test_pool_budget_counts_mixed_key_types_hits_and_allocated_capacity(cap):
    pool = SharedJSONPool(maximum_bytes=cap, maximum_items=4)
    retained = []
    for n in range(80):
        # Equal but newly constructed lookup tuples must neither replace the
        # owned key nor make accounting depend on the caller's temporary key.
        retained.append(pool.shape(tuple(('field-' + str(i)) for i in range(n % 12))))
        retained.append(pool.atom(('date-' + str(n % 5))))
        retained.append(pool.get({'source_refs': [str(n % 3) * 64], 'policy': '复核' * 50}))
        occupied = max(0, reachable_bytes(pool.entries) - sys.getsizeof(OrderedDict()))
        assert occupied <= pool.size <= cap
        assert len(pool.entries) <= 4
    assert retained[0].keys == ()
    pool.clear()
    assert pool.size == 0 and sys.getsizeof(pool.entries) == sys.getsizeof(OrderedDict())
