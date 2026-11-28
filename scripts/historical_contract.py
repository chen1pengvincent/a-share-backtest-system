"""Frozen request universe; collection progress cannot redefine its denominator."""
import json
import os
import fcntl
from contextlib import contextmanager
from datetime import date
from lqw.data import API_FIELDS
from lqw.multiyear_provider import PROGRAMME, digest

# Bound by first-real-pingan-v1/execution.json and independent input-contract-v5.
CALENDAR_SNAPSHOT = 'compiled-pingan-snapshot-v2.json'
CALENDAR_SNAPSHOT_SHA256 = '2903d52bfcd7f29a00cb1210ecf130197459ee90f3c081f78d6f06efd4d34ca1'
DENSE_APIS = (('daily', 6000), ('adj_factor', 6000), ('stk_limit', 5800), ('stock_st', 1000))


def require_unsealed_market(root):
    if (root / 'full-market' / 'manifest.json').exists():
        raise ValueError('HISTORICAL_SOURCE_SEALED_NO_FURTHER_WRITES')


@contextmanager
def market_writer(root, inherited_fd=None):
    """The complete writer lifetime and sealing share one inherited lock."""
    path = root / 'full-market-write.lock'
    if inherited_fd is not None:
        actual, expected = os.fstat(inherited_fd), path.stat()
        if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
            raise ValueError('INVALID_MARKET_WRITER_LOCK')
        fcntl.flock(inherited_fd, fcntl.LOCK_EX)
        require_unsealed_market(root)
        yield inherited_fd
        return
    with path.open('a+b') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        require_unsealed_market(root)
        yield stream.fileno()


def annual_plan(root, year):
    if type(year) is not int or not 2011 <= year <= 2026:
        raise ValueError('OUTSIDE_PROGRAMME')
    if digest((root / 'programme-v1.json').read_bytes()) != PROGRAMME:
        raise ValueError('PROGRAMME_BYTES_CHANGED')
    raw = (root / CALENDAR_SNAPSHOT).read_bytes()
    if digest(raw) != CALENDAR_SNAPSHOT_SHA256:
        raise ValueError('FROZEN_CALENDAR_SNAPSHOT_CHANGED')
    calendar = json.loads(raw)['calendar']
    if calendar != sorted(set(calendar)) or any(date.fromisoformat(d).isoformat() != d for d in calendar):
        raise ValueError('CALENDAR_INVALID')
    days = [d for d in calendar if int(d[:4]) == year]
    if not days:
        raise ValueError('EMPTY_YEAR_FORBIDDEN')
    requests = [{'api': api, 'params': {'trade_date': d.replace('-', '')}, 'limit': limit}
                for d in days for api, limit in DENSE_APIS]
    requests.extend(suspension_request(month) for month in monthly_intervals(days))
    return {'programme': PROGRAMME, 'year': year, 'dates': days,
        'scope': 'all provider-returned identities; historical registry reconciled separately; no survivor filter',
        'qualification': 'not_granted', 'requests': requests,
        'sparse_event_empty_is_not_original_vintage_proof': True,
        'at_limit': 'stop_partition_requires_finer_split'}


def monthly_intervals(days):
    return [[d for d in days if d.startswith(month)] for month in sorted({d[:7] for d in days})]


def suspension_request(days):
    return {'api': 'suspend_d', 'params': {'start_date': days[0].replace('-', ''),
        'end_date': days[-1].replace('-', '')}, 'limit': 5000}


def full_call(request):
    return {**request, 'fields': API_FIELDS[request['api']], 'provider': 'tushare', 'programme_sha256': PROGRAMME}


def refinement_plan(year, base_hash, days):
    return {'programme_sha256': PROGRAMME, 'base_plan_sha256': base_hash,
        'year': year, 'initial_intervals': monthly_intervals(days), 'api': 'suspend_d', 'limit': 5000,
        'refinement': 'accepted_at_limit_split_by_trading_day_midpoint_recursively',
        'single_day_at_limit': 'stop_requires_new_identity_partition_plan',
        'selection': 'all_and_only_disjoint_accepted_below_limit_leaves',
        'parent_responses': 'retained_but_not_combined_with_descendant_rows', 'qualification': 'not_granted'}
