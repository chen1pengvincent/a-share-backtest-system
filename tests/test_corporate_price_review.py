"""Real retained originals, refresh merging, and portable export boundaries."""
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
import io
import json
import shutil
import subprocess
import sys
import pytest

from lqw.corporate_price_review import load_price_reviews,apply_price_reviews
from lqw.contracts import ResearchBlocked
from lqw.store import digest,Store
from lqw.v04_corporate import normalize_dividend_rows,merge_actions

ARCHIVE = Path('evidence/differential-dividend-20261120/review-bundle')
ROOT = next((p for p in Path(__file__).resolve().parents if (p / ARCHIVE).is_dir()), None)
if ROOT is None:
    pytest.skip(f"精简交接包未附历史归档 {ARCHIVE}", allow_module_level=True)
BUNDLE = ROOT / ARCHIVE
STAGED=Path(__file__).resolve().parents[1]

def real():return load_price_reviews(BUNDLE/'review.json')
def provider_row(review):
    bundle=json.loads((BUNDLE/'review.json').read_text())
    item=next(i for i in bundle['reviews'] if i['expected']['event_id']==review['expected']['event_id'])
    ref=item['raw_rows'][0];wire=json.loads((BUNDLE/ref['path']).read_text())['data']
    return dict(zip(wire['fields'],wire['items'][ref['row_index']]))

def normalized(row,sid,source_id='new-download'):
    source=dict(id=source_id,acquired_at='2026-11-20T05:00:00+00:00',validated_at='2026-11-20T05:00:00+00:00',
        evidence_kind='latest_series',availability_evidence=dict(kind='observed_provider_response',
            available_no_later_than='2026-11-20T05:00:00+00:00',source_ref=source_id))
    parsed=normalize_dividend_rows([row],security_map={sid:row['ts_code']},source=source)
    assert not parsed['issues']
    return parsed['actions'][0]

def synthetic(review,row,sid):
    review=deepcopy(review);event=normalized(row,sid)
    review['expected']={k:event.get(k) for k in review['expected']}
    review['raw_row_sha256']=[digest(row)]
    review['source'].update(historical_publication_date='2022-12-30',acquired_at='2026-10-21T08:00:00+08:00',validated_at='2026-10-21T08:00:00+08:00')
    review['source']['availability_evidence']['available_no_later_than']=review['source']['acquired_at']
    return review,event

def test_all_eleven_real_reviews_survive_new_capture_and_merge_without_changing_entitlements():
    reviews,_=real()
    events=json.loads((ROOT/'data/market-repaired-20261120/profit-dividend-scope-candidate-v31-scope30/corporate.json').read_text())['distributions']
    old=deepcopy(events);applied=apply_price_reviews(events,reviews)
    assert len(reviews)==11 and sum(a!=b for a,b in zip(events,applied))==11
    assert events==old and apply_price_reviews(applied,reviews)==applied
    for review in reviews:
        row=provider_row(review);fresh=normalized(row,review['expected']['security_id'])
        # Test the actual refresh route: both seed and new captures use the
        # same normalizer. Older compact fixtures omit unrelated zero-stock
        # tax metadata and already conflict before these quote fields exist.
        prior,=apply_price_reviews([normalized(row,review['expected']['security_id'],'old-download')],reviews)
        result=merge_actions([prior],apply_price_reviews([fresh],reviews))
        assert not result['issues'] and len(result['actions'])==1
        event=result['actions'][0]
        assert D(event['cash_gross_per_share'])==D(str(row['cash_div_tax']))
        assert D(event['bonus_ratio'])==D(str(row['stk_div']))
        assert event['price_cash_per_share']==review['quotes']['price_cash_per_share']
        assert 'new-download' in event['source_refs'] and review['source']['id'] in event['source_refs']

@pytest.mark.parametrize('field,value',[('cash_gross_per_share','9'),('pay_date','2023-07-19'),('price_cash_per_share','9')])
def test_changed_entitlement_or_conflicting_formula_requires_review(field,value):
    review=real()[0][0];event=normalized(provider_row(review),review['expected']['security_id']);event[field]=value
    with pytest.raises(ResearchBlocked):apply_price_reviews([event],[review])

def test_new_raw_record_is_not_silently_approved_by_matching_amount():
    review=real()[0][0];row=provider_row(review);row['end_date']='20221230'
    event=normalized(row,review['expected']['security_id'])
    with pytest.raises(ResearchBlocked):apply_price_reviews([event],[review])

def test_move_bundle_and_reject_altered_original(tmp_path):
    out=tmp_path/'moved';shutil.copytree(BUNDLE,out)
    assert len(load_price_reviews(out/'review.json')[0])==11
    pdf=next((out/'originals').glob('*.pdf'));pdf.write_bytes(pdf.read_bytes()+b'altered')
    with pytest.raises(ResearchBlocked):load_price_reviews(out/'review.json')

def test_historical_converter_rebuilds_next_day_quote_using_separate_cash(tmp_path):
    import test_v04_readiness_converter as fixture
    _,security,rules,index=fixture.fixture(tmp_path)
    review=real()[0][1]
    row=dict(ts_code=security['code'],end_date='20221231',ann_date='20221230',div_proc='实施',
        stk_div=0.,stk_bo_rate=None,stk_co_rate=None,cash_div_tax=.8,
        record_date='20230103',ex_date='20230104',pay_date='20230104',div_listdate=None,imp_ann_date='20221230')
    review,_=synthetic(review,row,security['security_id'])
    index=[s for s in index if s['api']!='dividend']+[fixture.original(tmp_path,'dividend',{'ts_code':security['code']},[row])]
    path=tmp_path/'price-index.json';path.write_text(json.dumps(index));originals=fixture.MODULE.Originals([path])
    actual=fixture.MODULE.Converter(originals,[security],['2023-01-03','2023-01-04'],rules=rules,corporate_price_reviews=[review])
    rows=list(actual.rows(io.StringIO()))
    assert D(rows[0]['next_session']['reference_price'])==D('9.21')
    assert D(actual.actions[0]['cash_gross_per_share'])==D('.8')

def test_live_refresh_merges_reviewed_seed_with_fresh_provider_and_preserves_source(tmp_path):
    import test_v04_ingestion as fixtures
    from lqw import v04_ingestion as ingestion,v04_service as service
    store=Store(tmp_path);data=service.demo_dataset();data['securities']=data['securities'][:1]
    sid=data['securities'][0]['security_id'];data['securities'][0]['market']='SSE'
    data['bars']=[r for r in data['bars'] if r['security_id']==sid]
    row={f:None for f in ingestion.FIELDS['dividend'].split(',')}
    row.update(ts_code='600001.SH',end_date='20260630',ann_date='20261022',div_proc='实施',stk_div=0.,
        cash_div_tax=.8,record_date='20261022',ex_date='20261023',pay_date='20261023',imp_ann_date='20261022')
    review,event=synthetic(real()[0][1],row,sid)
    for source in event['sources']:
        source.update(acquired_at=review['source']['acquired_at'],validated_at=review['source']['validated_at'])
        source['availability_evidence']['available_no_later_than']=source['acquired_at']
    data['corporate_actions']=apply_price_reviews([event],[review]);data['corporate_price_reviews']=[review]
    data['source_manifest']=[dict(id=review['source']['id'],api='official_support_original',published_at='2026-10-20T08:00:00+08:00')]
    proof=dict(known_at=fixtures.DAY+'T15:00:00+08:00',acquired_at=fixtures.DAY+'T15:00:00+08:00',
        validated_at=fixtures.DAY+'T15:01:00+08:00',source_refs=['fixture-contract'])
    data['refresh_contracts']={sid:[dict(effective_from=fixtures.DAY,effective_to='2026-10-31',
        rule=data['bars'][0]['rule'],rule_evidence=proof,price_limits=dict(up_ratio='.1',down_ratio='.1',rounding='ROUND_HALF_UP'),
        corporate_coverage={**proof,'start_date':fixtures.DAY,'end_date':'2026-10-31','events':[]})]}
    seed=service.save_dataset(store,data)
    config=ingestion.save_update_config(store,dict(name='price fixture',source_family='synthetic',seed_dataset_id=seed['id'],
        security_map={sid:'600001.SH'},history_sessions=3,max_requests=20,refresh_time='20:00'))
    def mutate(api,params,payload):
        if api=='dividend':payload['data']['items']=[[row.get(f) for f in payload['data']['fields']]]
    result=fixtures.run(store,config,fixtures.Provider(mutate=mutate))
    assert result['status']=='completed',result['gaps']
    output=service.load_dataset(store,result['dataset_id']);action,=list(output.iter_corporate_actions())
    assert not list(output.iter_corporate_issues())
    assert action['price_cash_per_share']=='0.7915' and D(action['cash_gross_per_share'])==D('.8')
    assert D(output.at(sid,fixtures.DAY,formal=False)['next_session']['reference_price'])==D('9.21')
    assert output.data['corporate_price_reviews']==[review]
    assert any(s['id']==review['original_sha256'] for s in output.data['source_manifest'])

def test_compact_export_keeps_separate_bound_formula_and_portable_original(tmp_path):
    from test_v04_partitioned import fixture
    from lqw.v04_partitioned import write_partitioned
    from lqw.data_integrity import EvidenceRecord,sha256
    review=real()[0][1];row=provider_row(review);sid=review['expected']['security_id']
    bundle=json.loads((BUNDLE/'review.json').read_text());item=bundle['reviews'][1]
    work=tmp_path/'work';retained=work/'retained';retained.mkdir(parents=True)
    rp=item['raw_rows'][0];body=retained/'provider.json';shutil.copy2(BUNDLE/rp['path'],body)
    # A newly captured one-row provider response, with the same reviewed row.
    body.write_text(json.dumps(dict(data=dict(fields=list(row),items=[list(row.values())]))))
    checksum=sha256(body);event=normalized(row,sid,checksum)
    event['raw_rows'][0]['row_index']=0
    receipt=retained/'receipt.json';receipt.write_text('{}')
    source={**event['sources'][0],'api':'dividend','body_path':'retained/provider.json','body_sha256':checksum,
        'receipt_path':'retained/receipt.json','receipt_sha256':sha256(receipt)}
    pdf=retained/'issuer.pdf';shutil.copy2(BUNDLE/item['original']['path'],pdf)
    official=dict(id=review['original_sha256'],api='official_support_original',body_path='retained/issuer.pdf',
        body_sha256=sha256(pdf),acquired_at=review['source']['acquired_at'],url=item['original']['url'])
    raw=fixture(count=32,securities=1);old=raw['securities'][0]['security_id']
    raw['securities'][0].update(security_id=sid,code=row['ts_code'])
    for bar in raw['bars']:bar['security_id']=sid
    raw.update(corporate_actions=apply_price_reviews([event],[review]),corporate_action_issues=[],
        source_manifest=[source,official],corporate_price_reviews=[review])
    path=work/'dataset.sqlite';write_partitioned(path,raw,raw['bars']);out=tmp_path/'compact'
    result=subprocess.run([sys.executable,str(STAGED/'scripts/export_compact_dataset.py'),'--dataset',str(path),
        '--out',str(out),'--workers','2'],capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr
    moved=tmp_path/'moved';shutil.copytree(out,moved)
    corporate=json.loads((moved/'corporate.json').read_text());event,=corporate['distributions']
    assert event['price_cash_per_share']=='0.7915' and D(event['cash_gross_per_share'])==D('.8')
    assert review['original_sha256'] in event['source_refs']
    records=json.loads((moved/'evidence-index.json').read_text())['records']
    record=next(r for r in records if r['evidence_id']==review['original_sha256'])
    checked=EvidenceRecord(**{**record,'local_path':str(moved/record['local_path'])})
    assert checked.event_ids==[event['event_id']] and checked.security_ids==[sid]
    assert checked.visible_as_of(event['record_date']+'T21:30:00+08:00')
    assert set(review['quotes'])<=set(checked.proves)
    bound=next(s for s in event['sources'] if s['id']==checked.evidence_id)
    assert bound['verified_claims']==review['quotes']
