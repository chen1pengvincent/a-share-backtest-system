"""Bind explicit issuer ex-price terms to reviewed provider distributions.

The document review is an input, not a formula inferred by this module. Apply
it before merging old and refreshed events so missing provider fields do not
erase the review or create an artificial conflicting economic revision.
"""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import hashlib
import json

from .contracts import ResearchBlocked, iso_date, decimal
from .store import digest
from .v04_corporate import _action_revision

QUOTE_FIELDS={'price_cash_per_share','price_share_change_ratio'}
DATE_FIELDS={'record_date':'record_date','ex_date':'ex_date','pay_date':'pay_date',
    'share_available_date':'div_listdate','implementation_announcement_date':'imp_ann_date'}
NUMBER_FIELDS={'cash_gross_per_share':'cash_div_tax','bonus_ratio':'stk_div'}

def _fail(message):raise ResearchBlocked('corporate_price_review',message)
def _sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def _iso(s):return s[:4]+'-'+s[4:6]+'-'+s[6:] if isinstance(s,str) and len(s)==8 else s

def _validate(review):
    if review.get('schema_version')!='compiled-distribution-price-v1':
        _fail('除息条款不是已审公告记录。')
    expected=review['expected'];quotes=review['quotes'];source=review['source']
    if set(quotes)!=QUOTE_FIELDS or source.get('verified_claims')!=quotes:
        _fail('除息金额和股份比例必须分别绑定公告复核值。')
    for value in quotes.values():
        number=decimal(value,'除息条款')
        if number<0:_fail('除息条款必须是明确的非负金额或比例。')
    for field in ('record_date','ex_date','pay_date'):iso_date(expected[field])
    if not expected['record_date']<expected['ex_date']<=expected['pay_date']:
        _fail('已审分红的登记、除息和支付日期不一致。')
    identity='v04-ca-'+digest([expected['security_id'],expected['record_date'],expected['ex_date'],'distribution'])
    if identity!=expected['event_id'] or not review['raw_row_sha256']:
        _fail('除息复核与供应商事件身份不一致。')
    if source['id']!=review['original_sha256'] or source['historical_publication_date']>=expected['record_date']:
        _fail('除息复核的公告来源或日期不能覆盖登记日。')

def load_price_reviews(path):
    """Check a portable audited bundle and return compiled rules plus originals."""
    path=Path(path).resolve();bundle=json.loads(path.read_text())
    if bundle.get('schema_version')!='distribution-price-review-bundle-v1':
        _fail('除息复核文件格式不符。')
    files=bundle['files_sha256']
    for name,checksum in files.items():
        p=path.parent/name
        if not p.is_file() or _sha(p)!=checksum:_fail('除息复核引用的原件缺失或已改变。')
    reviews=[];originals=[]
    for item in bundle['reviews']:
        if item.get('formula_basis')!='explicit_issuer_formula' or not item.get('visual_review'):
            _fail('除息条款须来自已核对的公告明确公式。')
        expected=item['expected'];original=item['original'];pdf=path.parent/original['path']
        receipt_path=path.parent/original['receipt_path'];receipt=json.loads(receipt_path.read_text())
        if files.get(original['path'])!=original['sha256'] or not pdf.read_bytes().startswith(b'%PDF'):
            _fail('除息复核没有对应的公告原件。')
        if (original['receipt_path'] not in files or receipt.get('status')!=200
                or receipt.get('sha256')!=original['sha256'] or receipt.get('url')!=original['url']
                or receipt.get('acquired_at')!=original['acquired_at']):
            _fail('除息公告和下载回执不一致。')
        next_day=(date.fromisoformat(original['publication_date'])+timedelta(days=1)).isoformat()+'T00:00:00+08:00'
        if original['earliest_visible_at']!=next_day:_fail('只有日期的公告从次日起使用。')
        hashes=[]
        for reference in item['raw_rows']:
            if reference['path'] not in files:_fail('供应商原始行文件未校验。')
            data=json.loads((path.parent/reference['path']).read_text())['data']
            row=dict(zip(data['fields'],data['items'][reference['row_index']]))
            if digest(row)!=reference['row_sha256'] or row['div_proc']!='实施':
                _fail('除息复核引用的供应商行不一致。')
            if row['ts_code'][:6] not in expected['security_id']:_fail('供应商行属于另一证券。')
            for field,column in DATE_FIELDS.items():
                if expected.get(field)!=_iso(row.get(column)):_fail('供应商行的分红日期已改变。')
            for field,column in NUMBER_FIELDS.items():
                if Decimal(str(expected[field]))!=Decimal(str(row[column])):_fail('供应商行的实收条款已改变。')
            hashes.append(reference['row_sha256'])
        source=dict(id=original['sha256'],evidence_kind='reconstructed',published_at=None,
            publication_time_status='unknown',acquired_at=original['acquired_at'],
            validated_at=bundle['reviewed_at'],
            availability_evidence=dict(kind='observed_original_upload',available_no_later_than=original['acquired_at'],source_ref=original['sha256']),
            historical_publication_date=original['publication_date'],historical_date_basis='issuer_announcement_date_next_day',
            verified_claims=deepcopy(item['quotes']))
        compiled=dict(schema_version='compiled-distribution-price-v1',expected=deepcopy(expected),
            quotes=deepcopy(item['quotes']),raw_row_sha256=sorted(set(hashes)),source=source,
            original_sha256=original['sha256'],earliest_visible_at=next_day,review_sha256=_sha(path))
        _validate(compiled);reviews.append(compiled)
        originals.append(dict(id=source['id'],sha256=source['id'],path=str(pdf),url=original['url'],
            acquired_at=original['acquired_at'],receipt_path=str(receipt_path),receipt_sha256=files[original['receipt_path']]))
    if len({r['expected']['event_id'] for r in reviews})!=len(reviews):_fail('同一事件存在重复除息复核。')
    return reviews,{'sources':originals}

def apply_price_reviews(actions,reviews):
    lookup={}
    for review in reviews:
        _validate(review);e=review['expected'];key=(e['security_id'],e['ex_date'])
        if key in lookup:_fail('同一证券除息日存在重复复核。')
        lookup[key]=review
    result=[]
    for event in actions:
        review=lookup.get((event['security_id'],event.get('ex_date')))
        if review is None or event['kind']!='distribution':result.append(event);continue
        for field,value in review['expected'].items():
            actual=event.get(field)
            same=(actual is not None and decimal(actual)==decimal(value)) if field in {*NUMBER_FIELDS,'retained_ratio'} else actual==value
            if not same:_fail('已审分红的实收条款或日期发生变化，须重新核对公告。')
        rows=event.get('raw_rows') or [s for s in event.get('sources',[]) if s.get('row_sha256')]
        hashes={r.get('row_sha256') for r in rows}
        if not hashes or not hashes<=set(review['raw_row_sha256']):
            _fail('已审分红的供应商原始行发生变化，须重新核对。')
        changed=deepcopy(event)
        for field,value in review['quotes'].items():
            if field in event and decimal(event[field])!=decimal(value):
                _fail('已有除息条款与公告复核冲突。')
            changed[field]=value
        changed['source_refs']=sorted(set(changed['source_refs'])|{review['source']['id']})
        changed['sources']=list({digest(s):s for s in [*changed['sources'],deepcopy(review['source'])]}.values())
        changed['revision_id']=_action_revision(changed)
        result.append(changed)
    return result
