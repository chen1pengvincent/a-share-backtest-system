"""Apply issuer-reviewed security-class exclusions after provider normalization.

This consumes explicit document reviews; it does not infer share class from a
cash threshold, a ticker list, or the success of an accounting reconciliation.
"""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import hashlib
import json
import re

from .contracts import ResearchBlocked, iso_date
from .store import digest


def _fail(message):
    raise ResearchBlocked('corporate_scope_review', message)


def _hash(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def _validate(review):
    required = {'schema_version','security_id','provider_code','beneficiary_code','beneficiary_type',
        'event_id','record_date','ex_date','pay_date','implementation_announcement_date',
        'cash_gross_per_share','bonus_ratio','raw_row_sha256','source_sha256','review_sha256'}
    if not isinstance(review,dict) or set(review) != required:
        _fail('证券归属复核缺少明确身份、条款、原始行或公告依据。')
    if (review['schema_version'] != 'compiled-distribution-scope-v1'
            or review['beneficiary_type'] != 'preferred_share'
            or review['provider_code'][:6] == review['beneficiary_code']):
        _fail('只有原件明确属于另一证券的派息才可排除。')
    for key in ('record_date','ex_date','pay_date','implementation_announcement_date'):
        iso_date(review[key])
    if not review['implementation_announcement_date'] <= review['record_date'] < review['ex_date'] <= review['pay_date']:
        _fail('证券归属复核的公告和派息日期不一致。')
    expected = 'v04-ca-'+digest([review['security_id'],review['record_date'],review['ex_date'],'distribution'])
    if review['event_id'] != expected:
        _fail('证券归属复核与事件身份不一致。')
    hashes = review['raw_row_sha256']
    if (not isinstance(hashes,list) or not hashes
            or any(not isinstance(h,str) or not re.fullmatch('[0-9a-f]{64}',h)
                   for h in [*hashes,review['source_sha256'],review['review_sha256']])):
        _fail('证券归属复核缺少可核对的原件摘要。')
    cash,bonus = Decimal(review['cash_gross_per_share']),Decimal(review['bonus_ratio'])
    if not cash.is_finite() or not bonus.is_finite() or cash < 0 or bonus != 0:
        _fail('当前归属复核只处理明确的优先股现金派息。')


def load_scope_review(path):
    """Load a portable, previously audited document bundle, checking its bytes."""
    path = Path(path).resolve()
    value = json.loads(path.read_text())
    if value.get('schema_version') != 'reviewed-distribution-scope-v1' or value.get('action') != 'exclude_non_target_security':
        _fail('证券归属文件不是已审分红排除记录。')
    facts = value['facts']; event = value['original_event']; files = value['source_files']
    if facts['assigned_security_type'] != 'ordinary_a_share':
        _fail('本复核只允许纠正普通A股上的错误派息。')
    sources = {}
    for item in files:
        source = path.parent/item['path']
        if not source.is_file() or _hash(source) != item['sha256']:
            _fail('证券归属复核所引原件缺失或已改变。')
        sources[item['sha256']] = source
    pdf = sources.get(facts['issuer_original_sha256'])
    if pdf is None or not pdf.read_bytes().startswith(b'%PDF'):
        _fail('证券归属复核没有保留对应公告。')
    receipts = [(p,json.loads(p.read_text())) for p in sources.values() if p.name.endswith('.receipt.json')]
    receipt = next(((p,r) for p,r in receipts if r.get('sha256') == facts['issuer_original_sha256']),None)
    if receipt is None or receipt[1].get('status') != 200 or receipt[1].get('url') != facts['issuer_original_url']:
        _fail('证券归属复核的公告下载回执不一致。')
    # Captures with different explicit field lists have different row hashes.
    # Admit only retained rows whose complete shared values agree with the
    # original reviewed row; never infer a fresh hash from economic terms.
    reference, = event['original_rows']
    wire = json.loads(sources[reference['body_sha256']].read_text())['data']
    original_row = dict(zip(wire['fields'],wire['items'][reference['row_index']]))
    known_hashes = {s['row_sha256'] for s in event.get('sources',[]) if s.get('row_sha256')}
    if digest(original_row) not in known_hashes:
        _fail('归属复核的原始行摘要与供应商原件不同。')
    for candidate in sources.values():
        if candidate.suffix != '.json': continue
        payload = json.loads(candidate.read_text())
        data = payload.get('data',{}) if isinstance(payload,dict) else {}
        if not isinstance(data,dict) or not {'fields','items'} <= set(data): continue
        for values in data['items']:
            row = dict(zip(data['fields'],values))
            if all(row.get(k)==original_row.get(k) for k in ('ts_code','record_date','ex_date','pay_date','imp_ann_date','cash_div_tax','stk_div','div_proc')):
                if not all(k in original_row and v == original_row[k] for k,v in row.items()):
                    _fail('保留的后续分红原始行与已审记录存在差异。')
                known_hashes.add(digest(row))
    result = dict(schema_version='compiled-distribution-scope-v1',
        security_id=facts['assigned_security_id'],provider_code=facts['assigned_code'],
        beneficiary_code=facts['beneficiary_code'],beneficiary_type=facts['beneficiary_security_type'],
        event_id=facts['event_id'],**{k:facts[k] for k in ('record_date','ex_date','pay_date','implementation_announcement_date','cash_gross_per_share')},
        bonus_ratio=event['bonus_ratio'],raw_row_sha256=sorted(known_hashes),
        source_sha256=facts['issuer_original_sha256'],review_sha256=_hash(path))
    _validate(result)
    for key in ('event_id','record_date','ex_date','pay_date','implementation_announcement_date','cash_gross_per_share','bonus_ratio'):
        if result[key] != event[key]: _fail('公告复核条款与被排除的原事件不同。')
    if result['security_id'] != event['security_id']:
        _fail('公告复核对象与原事件证券不同。')
    return result, {'sources':[dict(id=result['source_sha256'],sha256=result['source_sha256'],path=str(pdf),
        url=facts['issuer_original_url'],acquired_at=receipt[1]['acquired_at'],
        receipt_path=str(receipt[0]),receipt_sha256=_hash(receipt[0]))]}


def apply_scope_reviews(actions, reviews):
    """Filter only exact reviewed rows, retaining the excluded action and proof.

    Different data for the same security/ex-date requires a new review. A fresh
    download of the identical provider row is handled even when receipt IDs and
    download times differ. An unrelated distribution remains unchanged.
    """
    lookup = {}
    for review in reviews:
        _validate(review)
        key = review['security_id'],review['ex_date']
        if key in lookup: _fail('同一证券除息日有重复归属复核。')
        lookup[key] = review
    retained,excluded = [],[]
    for event in actions:
        review = lookup.get((event['security_id'],event.get('ex_date')))
        if review is None or event['kind'] != 'distribution':
            retained.append(event);continue
        for key in ('event_id','record_date','pay_date','implementation_announcement_date'):
            if event.get(key) != review[key]:
                _fail('已审派息的关键日期发生变化，须重新核对原件。')
        for key in ('cash_gross_per_share','bonus_ratio'):
            if event.get(key) is None or Decimal(event[key]) != Decimal(review[key]):
                _fail('已审派息金额发生变化，须重新核对原件。')
        rows = event.get('raw_rows') or [s for s in event.get('sources',[]) if s.get('row_sha256')]
        hashes = {r.get('row_sha256') for r in rows}
        if not hashes or not hashes <= set(review['raw_row_sha256']):
            _fail('已审派息的供应商原始行发生变化，须重新核对原件。')
        excluded.append(dict(action=deepcopy(event),review=deepcopy(review),
            reason='issuer_document_identifies_another_security_class'))
    return retained,excluded
