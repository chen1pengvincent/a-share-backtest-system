"""Portable, evidence-bound exclusions from the A-share raw input scope."""
from collections import defaultdict
from datetime import date
import re


class ScopeContractError(ValueError):
    pass


APIS = frozenset({'daily', 'adj_factor', 'stk_limit', 'suspend_d', 'stock_st'})


def raw_scope_exclusions(pack):
    """Only source-proven B shares; no free-form reason or catch-all category."""
    rows = pack.get('raw_scope_exclusions', [])
    fields = {'provider', 'api', 'code', 'instrument_type', 'start_date', 'end_date', 'collection_ids', 'source_refs'}
    if not isinstance(rows, list) or len(rows) > 100_000 or (rows and not isinstance(pack.get('sources'), list)):
        raise ScopeContractError('NORMALIZE_RAW_SCOPE_EXCLUSION_CONTRACT')
    sources = {row.get('id') for row in pack.get('sources', []) if isinstance(row, dict) and isinstance(row.get('id'), str)}
    intervals = defaultdict(list)
    for row in rows:
        try:
            if (type(row) is not dict or set(row) != fields or row['provider'] != 'tushare'
                    or row['api'] not in APIS or row['instrument_type'] != 'b_share'
                    or not isinstance(row['code'], str) or not re.fullmatch(r'\d{6}\.(?:SH|SZ|BJ)', row['code'])
                    or not isinstance(row['start_date'], str) or not isinstance(row['end_date'], str)
                    or not isinstance(row['collection_ids'], list) or not 1 <= len(row['collection_ids']) <= 10_000
                    or any(not isinstance(cid, str) or not re.fullmatch(r'collection-[a-f0-9]{64}', cid) for cid in row['collection_ids'])
                    or len(set(row['collection_ids'])) != len(row['collection_ids'])
                    or not isinstance(row['source_refs'], list) or not row['source_refs']
                    or any(not isinstance(ref, str) or ref not in sources for ref in row['source_refs'])
                    or len(set(row['source_refs'])) != len(row['source_refs'])):
                raise ValueError()
            first, last = date.fromisoformat(row['start_date']), date.fromisoformat(row['end_date'])
            if first.isoformat() != row['start_date'] or last.isoformat() != row['end_date'] or first > last:
                raise ValueError()
            for collection in row['collection_ids']:
                intervals[(collection, row['api'], row['code'])].append((row['start_date'], row['end_date']))
        except (KeyError, TypeError, ValueError):
            raise ScopeContractError('NORMALIZE_RAW_SCOPE_EXCLUSION_CONTRACT') from None
    for values in intervals.values():
        values.sort()
        if any(left[1] >= right[0] for left, right in zip(values, values[1:])):
            raise ScopeContractError('NORMALIZE_RAW_SCOPE_EXCLUSION_OVERLAP')
    return [dict(row) for row in rows]
