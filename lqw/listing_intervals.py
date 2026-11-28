"""Dated exchange membership, with exclusive ends and explicit market gaps."""
from .contracts import ResearchBlocked, iso_date


def checked_intervals(security):
    rows = security.get('listing_intervals')
    if rows is None:
        return [{'start': security['list_date'], 'end': security.get('delist_date'),
                 'board': security.get('board'), 'exchange': security.get('exchange')}]
    if not isinstance(rows, list) or not rows:
        raise ResearchBlocked('listing_intervals', '历史上市区间必须明确且非空。')
    previous = None
    result = []
    for row in rows:
        start = iso_date(row.get('start'))
        end = iso_date(row['end']) if row.get('end') is not None else None
        if (end is not None and end <= start) or not row.get('board') or not row.get('exchange'):
            raise ResearchBlocked('listing_intervals', '历史上市区间缺交易所、板块或有效日期。')
        if previous is not None and (previous['end'] is None or start < previous['end']):
            raise ResearchBlocked('listing_intervals', '历史上市区间重叠或逆序，不能把跨所转板算成两个身份。')
        result.append(dict(row))
        previous = row
    if result[0]['start'] != security['list_date'] or result[-1]['end'] != security.get('delist_date'):
        raise ResearchBlocked('listing_intervals', '证券总起止与逐段上市范围不一致。')
    return result


def interval_at(intervals, day):
    return next((r for r in intervals if r['start'] <= day and (r['end'] is None or day < r['end'])), None)
