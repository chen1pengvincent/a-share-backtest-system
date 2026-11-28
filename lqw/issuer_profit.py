"""Calculate TTM from reviewed, dated issuer profit facts.

Inputs must already
have source amounts, publication dates, and common reporting bases reviewed.
The function checks dates and consistency; it cannot certify that a caller's
basis label is supported by an original document. Every output retains sources.
Date-only publications become usable the next calendar day, conservatively.
"""
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path


def read_package(path):
    """Read a self-contained reviewed package; do not certify its manual review."""
    path = Path(path).resolve()
    data = json.loads(path.read_text())
    if data.get('review_status') != 'SOURCE_AMOUNTS_AND_COMMON_BASES_REVIEWED':
        raise ValueError('Profit package is not reviewed')
    for name, digest in data['files_sha256'].items():
        original = (path.parent / name).resolve()
        if Path(name).is_absolute() or not original.is_relative_to(path.parent):
            raise ValueError('Profit evidence must be inside its package')
        with original.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                raise ValueError('Profit evidence hash differs: ' + name)
    for row in data['facts']:
        source = data['sources'][row['source_id']]
        if (source['published'] != row['published'] or source['code'] != row['code']
                or row['period'] > source['report_period']
                or data['files_sha256'].get(source['path']) != source['sha256']
                or row['evidence_id'] not in data['files_sha256']
                or row.get('amount_page', 0) < 1):
            raise ValueError('Profit amount is not bound to its reviewed source')
        receipt = json.loads((path.parent / source['receipt']).read_text())
        if (source['receipt'] not in data['files_sha256'] or receipt['status'] != 200
                or receipt['sha256'] != source['sha256'] or receipt['url'] != source['url']):
            raise ValueError('Profit source receipt differs')
        printed = Decimal(row['printed_amount'].replace(',', ''))
        if printed != Decimal(row['value']):
            raise ValueError('Profit differs from recorded source amount')
    for row in data['disclosures']:
        if row['calendar_evidence'] not in data['files_sha256']:
            raise ValueError('Disclosure lacks retained calendar evidence')
    _validate(data['facts'], data['disclosures'])
    return data


def _date(value):
    if not isinstance(value, str) or len(value) != 8:
        raise ValueError('Date must be YYYYMMDD')
    datetime.strptime(value, '%Y%m%d')
    return value


def _validate(facts, disclosures):
    for row in disclosures:
        for key in ['code', 'source_id']:
            if not isinstance(row.get(key), str) or not row[key]:
                raise ValueError('Disclosure lacks identity/source')
        if _date(row['published']) < _date(row['period']):
            raise ValueError('Publication precedes period')
        if row['period'][4:] not in {'0331', '0630', '0930', '1231'}:
            raise ValueError('Unsupported report period')
    known_sources = {(r['code'], r['source_id'], r['published']) for r in disclosures}
    for row in facts:
        if (row['code'], row['source_id'], row['published']) not in known_sources:
            raise ValueError('Profit fact lacks a matching dated disclosure')
        periods = {r['period'] for r in disclosures if (r['code'], r['source_id'], r['published'])
            == (row['code'], row['source_id'], row['published'])}
        if len(periods) != 1 or row['period'] > next(iter(periods)):
            raise ValueError('Profit period exceeds its source report period')
        if _date(row['published']) < _date(row['period']):
            raise ValueError('Profit publication precedes period')
        if row['period'][4:] not in {'0331', '0630', '0930', '1231'}:
            raise ValueError('Unsupported profit period')
        if row.get('unit') != 'CNY' or row.get('metric') != 'consolidated_parent_profit':
            raise ValueError('Profit unit or metric differs')
        if not row.get('basis_id') or not row.get('evidence_id'):
            raise ValueError('Reviewed basis/evidence is required')
        value = row.get('value')
        if value is not None and not Decimal(str(value)).is_finite():
            raise ValueError('Nonfinite profit')


def _latest(rows):
    if not rows:
        return None, 'missing'
    day = max(r['published'] for r in rows)
    group = [r for r in rows if r['published'] == day]
    known = [r for r in group if r.get('value') is not None]
    values = {(Decimal(str(r['value'])), r['basis_id']) for r in known}
    if not values:
        return None, 'missing'
    if len(values) != 1:
        return None, 'conflicting'
    value, basis = next(iter(values))
    return dict(value=value, basis_id=basis, published=day,
        sources=sorted({r['source_id'] for r in known}),
        evidence=sorted({r['evidence_id'] for r in known})), None


def profit_snapshot(facts, disclosures, *, code, as_of):
    """Use the latest known report; a newer unreviewed report stops old values."""
    _date(as_of)
    _validate(facts, disclosures)
    visible = [r for r in disclosures if r['code'] == code and r['published'] < as_of]
    empty = dict(code=code, as_of=as_of, observed=False, profit_ttm=None, inputs=[])
    if not visible:
        return {**empty, 'reason': 'no_visible_report'}
    period = max(r['period'] for r in visible)
    report_day = max(r['published'] for r in visible if r['period'] == period)
    source_ids = {r['source_id'] for r in visible if r['period'] == period and r['published'] == report_day}
    available = [r for r in facts if r['code'] == code and r['published'] < as_of]
    current, problem = _latest([r for r in available if r['period'] == period
        and r['published'] == report_day and r['source_id'] in source_ids])
    context = {**empty, 'report_period': period, 'report_published': report_day}
    if problem:
        return {**context, 'reason': 'current_' + problem}
    components = [('current', current)]
    if period[4:] == '1231':
        profit = current['value']
    else:
        year = str(int(period[:4]) - 1)
        # Comparative comes from the same current report, not an old original.
        prior, problem = _latest([r for r in available if r['period'] == year + period[4:]
            and r['source_id'] in current['sources'] and r['published'] == current['published']])
        if problem:
            return {**context, 'reason': 'comparative_' + problem}
        if prior['basis_id'] != current['basis_id']:
            return {**context, 'reason': 'comparative_basis_mismatch'}
        annual, problem = _latest([r for r in available if r['period'] == year + '1231'])
        if problem:
            return {**context, 'reason': 'annual_' + problem}
        if annual['basis_id'] != current['basis_id']:
            return {**context, 'reason': 'annual_basis_mismatch'}
        if any(r['period'] == year + '1231' and r['published'] > annual['published'] for r in visible):
            return {**context, 'reason': 'annual_unreviewed_revision'}
        profit = annual['value'] + current['value'] - prior['value']
        components = [('annual', annual), ('current', current), ('comparative', prior)]
    inputs = [dict(role=role, value=str(v['value']), published=v['published'],
        source_ids=v['sources'], evidence_ids=v['evidence']) for role, v in components]
    return {**context, 'observed': True, 'reason': None, 'basis_id': current['basis_id'],
        'profit_ttm': str(profit), 'inputs': inputs}


def pe_from_snapshot(snapshot, market_cap):
    """Return a positive earnings multiple; retain known losses in the snapshot."""
    if market_cap is None or not snapshot['observed']:
        return None
    value = Decimal(str(market_cap))
    if not value.is_finite() or value <= 0:
        return None
    profit = Decimal(snapshot['profit_ttm'])
    return str(value / profit) if profit > 0 else None
