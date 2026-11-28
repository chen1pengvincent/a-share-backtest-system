from collections import defaultdict
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import importlib.util
import json
import shutil
from unittest.mock import patch

import pytest
from lqw.corporate_scope import load_scope_review, apply_scope_reviews
from lqw.contracts import ResearchBlocked
from lqw.store import Store, digest
from lqw.v04_corporate import normalize_dividend_rows

ARCHIVE = Path('evidence/adjustment-semantics-20261120/preferred-share-review')
ROOT = next((p for p in Path(__file__).resolve().parents if (p / ARCHIVE).is_dir()), None)
if ROOT is None:
    pytest.skip(f"精简交接包未附历史归档 {ARCHIVE}", allow_module_level=True)
EVIDENCE = ROOT / ARCHIVE
BUNDLE = ROOT/'data/market-repaired-20261120/dividend-scope-reviewed-v28-scope30'


def real():
    review,_ = load_scope_review(BUNDLE/'distribution-scope-review.json')
    primary=json.loads((EVIDENCE/'primary/dividend-002142.json').read_text())
    source=dict(id=primary['bodies'][0]['sha256'],acquired_at=primary['retrieved_at'],
        validated_at=primary['retrieved_at'],evidence_kind='latest_series',
        availability_evidence=dict(kind='observed_provider_response',available_no_later_than=primary['retrieved_at'],source_ref=primary['bodies'][0]['sha256']))
    rows=primary['result']['rows']
    parsed=normalize_dividend_rows(rows,security_map={review['security_id']:review['provider_code']},source=source)
    return review,rows,source,parsed


def test_fresh_provider_response_excludes_only_wrong_security_and_keeps_ordinary_dividends():
    review,rows,source,parsed=real()
    before=deepcopy(parsed)
    kept,excluded=apply_scope_reviews(parsed['actions'],[review])
    assert len(excluded)==1
    assert len(kept)==len(parsed['actions'])-1
    assert kept==[a for a in parsed['actions'] if a['event_id']!=review['event_id']]
    assert excluded[0]['action']['cash_gross_per_share']=='4.6'
    assert parsed==before


def test_repeated_capture_uses_row_identity_instead_of_download_identity():
    review,rows,source,_=real()
    source.update(id='new-download',acquired_at='2026-11-21T00:00:00+00:00',validated_at='2026-11-21T00:00:00+00:00')
    source['availability_evidence']=dict(kind='observed_provider_response',available_no_later_than=source['acquired_at'],source_ref=source['id'])
    parsed=normalize_dividend_rows(rows,security_map={review['security_id']:review['provider_code']},source=source)
    _,excluded=apply_scope_reviews(parsed['actions'],[review])
    assert len(excluded)==1 and excluded[0]['action']['sources'][0]['id']=='new-download'


@pytest.mark.parametrize('field,value',[('cash_gross_per_share','0.46'),('pay_date','2017-11-17'),('record_date','2017-11-14')])
def test_changed_economic_terms_require_new_review(field,value):
    review,_,_,parsed=real()
    action=next(a for a in parsed['actions'] if a['event_id']==review['event_id'])
    action[field]=value
    with pytest.raises(ResearchBlocked):apply_scope_reviews(parsed['actions'],[review])


def test_changed_provider_row_cannot_inherit_old_classification():
    review,_,_,parsed=real()
    action=next(a for a in parsed['actions'] if a['event_id']==review['event_id'])
    action['raw_rows'][0]['row_sha256']='b'*64
    with pytest.raises(ResearchBlocked):apply_scope_reviews(parsed['actions'],[review])


def test_large_ordinary_dividend_for_another_security_is_retained():
    review,_,_,parsed=real()
    action=deepcopy(next(a for a in parsed['actions'] if a['event_id']==review['event_id']))
    action['security_id']='other-ordinary-share'
    action['event_id']='v04-ca-'+digest([action['security_id'],action['record_date'],action['ex_date'],'distribution'])
    kept,excluded=apply_scope_reviews([action],[review])
    assert kept==[action] and excluded==[]


def test_portable_review_still_loads_after_moving_and_rejects_changed_pdf(tmp_path):
    target=tmp_path/'relocated';target.mkdir()
    shutil.copy2(BUNDLE/'distribution-scope-review.json',target/'distribution-scope-review.json')
    shutil.copytree(BUNDLE/'distribution-scope-originals',target/'distribution-scope-originals')
    review,_=load_scope_review(target/'distribution-scope-review.json')
    assert review['beneficiary_code']=='140001'
    pdf=next((target/'distribution-scope-originals').glob('*.pdf'))
    pdf.write_bytes(pdf.read_bytes()+b'changed')
    with pytest.raises(ResearchBlocked):load_scope_review(target/'distribution-scope-review.json')


def test_historical_converter_applies_and_preserves_review():
    review,rows,source,_=real()
    path=Path(__file__).parents[1]/'scripts/v04_readiness_build_dataset.py'
    spec=importlib.util.spec_from_file_location('scope_converter',path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    source=dict(body_sha256=source['id'],captured_at=source['acquired_at'],validated_at=source['validated_at'],params={'ts_code':review['provider_code']})
    class Originals:
        by_api=defaultdict(list,dividend=[source])
        def read(self,s):return {'rows':rows}
    security=dict(security_id=review['security_id'],code=review['provider_code'])
    calendar=['2017-11-15','2017-11-16']
    prior=module.Converter(Originals(),[security],calendar)
    actual=module.Converter(Originals(),[security],calendar,corporate_scope_reviews=[review])
    assert len(prior.actions)==1 and actual.actions==[]
    assert len(actual.corporate_scope_exclusions)==1


def test_converter_rebuilds_pending_flag_and_next_session_prices(tmp_path):
    import io
    import test_v04_readiness_converter as fixture
    _,security,rules,index=fixture.fixture(tmp_path)
    row=dict(ts_code=security['code'],end_date='20221231',ann_date='20221231',div_proc='实施',
        stk_div=0.0,stk_bo_rate=None,stk_co_rate=None,cash_div_tax=4.6,
        record_date='20230103',ex_date='20230104',pay_date='20230104',div_listdate=None,imp_ann_date='20230102')
    index=[s for s in index if s['api']!='dividend']
    index.append(fixture.original(tmp_path,'dividend',{'ts_code':security['code']},[row]))
    path=tmp_path/'reviewed-index.json';path.write_text(json.dumps(index))
    originals=fixture.MODULE.Originals([path])
    review,_,_,_=real()
    review.update(security_id=security['security_id'],provider_code=security['code'],record_date='2023-01-03',
        ex_date='2023-01-04',pay_date='2023-01-04',implementation_announcement_date='2023-01-02',
        raw_row_sha256=[digest(row)])
    review['event_id']='v04-ca-'+digest([review['security_id'],review['record_date'],review['ex_date'],'distribution'])
    prior=fixture.MODULE.Converter(originals,[security],['2023-01-03','2023-01-04'],rules=rules)
    actual=fixture.MODULE.Converter(originals,[security],['2023-01-03','2023-01-04'],rules=rules,
        corporate_scope_reviews=[review])
    before=list(prior.rows(io.StringIO()));after=list(actual.rows(io.StringIO()))
    assert before[0]['next_session']['reference_price']=='5.4'
    assert before[1]['corporate_action_pending'] is True
    assert after[0]['next_session']['reference_price']=='10'
    assert after[0]['next_session']['corporate_action_revisions']==[]
    assert 'corporate_quantity_factor' not in after[0]['next_session']
    assert after[1]['corporate_action_pending'] is False
    assert after[1]['share_unit_changed'] is False


def test_live_refresh_preserves_review_and_does_not_reimport_reviewed_dividend(tmp_path):
    import test_v04_ingestion as fixtures
    from lqw import v04_ingestion as ingestion, v04_service as service
    store=Store(tmp_path)
    data=service.demo_dataset();data['securities']=data['securities'][:1]
    sid=data['securities'][0]['security_id'];data['securities'][0]['market']='SSE'
    data['bars']=[r for r in data['bars'] if r['security_id']==sid]
    review,_,_,_=real()
    row=dict(ts_code='600001.SH',end_date='20261022',ann_date='20261022',div_proc='实施',
        stk_div=0.0,stk_bo_rate=None,stk_co_rate=None,cash_div_tax=4.6,
        record_date='20261022',ex_date='20261023',pay_date='20261023',div_listdate=None,imp_ann_date='20261022')
    review.update(security_id=sid,provider_code='600001.SH',record_date='2026-10-22',ex_date='2026-10-23',
        pay_date='2026-10-23',implementation_announcement_date='2026-10-22',raw_row_sha256=[digest(row)])
    review['event_id']='v04-ca-'+digest([sid,review['record_date'],review['ex_date'],'distribution'])
    proof={'known_at':fixtures.DAY+'T15:00:00+08:00','acquired_at':fixtures.DAY+'T15:00:00+08:00',
        'validated_at':fixtures.DAY+'T15:01:00+08:00','source_refs':['fixture-contract']}
    data['refresh_contracts']={sid:[{'effective_from':fixtures.DAY,'effective_to':'2026-10-31',
        'rule':data['bars'][0]['rule'],'rule_evidence':proof,
        'price_limits':{'up_ratio':'0.1','down_ratio':'0.1','rounding':'ROUND_HALF_UP'},
        'corporate_coverage':{**proof,'start_date':fixtures.DAY,'end_date':'2026-10-31','events':[]}}]}
    data['corporate_scope_reviews']=[review]
    data['source_manifest']=[{'id':review['source_sha256'],'published_at':'2026-10-21T08:00:00+08:00'}]
    seed=service.save_dataset(store,data)
    config=ingestion.save_update_config(store,{'name':'scope fixture','source_family':'synthetic','seed_dataset_id':seed['id'],
        'security_map':{sid:'600001.SH'},'history_sessions':3,'max_requests':20,'refresh_time':'20:00'})
    def mutate(api,params,payload):
        if api=='dividend':payload['data']['items']=[[row.get(f) for f in payload['data']['fields']]]
    result=fixtures.run(store,config,fixtures.Provider(mutate=mutate))
    assert result['status']=='completed',result
    assert not any(g['code']=='new_corporate_announcement_requires_review' for g in result['gaps'])
    output=service.load_dataset(store,result['dataset_id'])
    assert list(output.iter_corporate_actions())==[]
    assert output.data['corporate_scope_reviews']==[review]
    assert len(output.data['corporate_scope_exclusions'])==1
    assert any(s['id']==review['source_sha256'] for s in output.data['source_manifest'])
    assert output.at(sid,fixtures.DAY,formal=False)['next_session']['reference_price']=='10'


def test_compact_export_preserves_exclusion_and_movable_issuer_original(tmp_path):
    from test_v04_partitioned import fixture
    from lqw.v04_partitioned import write_partitioned
    from lqw.data_integrity import sha256
    import subprocess
    import sys
    review,rows,source,parsed=real()
    _,excluded=apply_scope_reviews(parsed['actions'],[review])
    workspace=tmp_path/'workspace';retained=workspace/'retained';retained.mkdir(parents=True)
    raw_path=EVIDENCE/'primary/raw'/(source['id']+'.json')
    body=retained/'provider.json';shutil.copy2(raw_path,body)
    pdf=retained/'issuer.pdf'
    original=next((BUNDLE/'distribution-scope-originals').glob('*.pdf'));shutil.copy2(original,pdf)
    source.update(api='dividend',body_path='retained/provider.json',body_sha256=sha256(body))
    official=dict(id=review['source_sha256'],api='official_support_original',body_path='retained/issuer.pdf',
        body_sha256=sha256(pdf),acquired_at=source['acquired_at'])
    raw=fixture(count=32,securities=1)
    old_sid=raw['securities'][0]['security_id']
    raw['securities'][0].update(security_id=review['security_id'],code=review['provider_code'])
    for bar in raw['bars']:
        assert bar['security_id']==old_sid
        bar['security_id']=review['security_id']
    raw.update(corporate_actions=[],corporate_action_issues=[],source_manifest=[source,official],
        corporate_scope_reviews=[review],corporate_scope_exclusions=excluded)
    path=workspace/'dataset.sqlite';write_partitioned(path,raw,raw['bars'])
    source_root=Path(__file__).parents[1]
    out=tmp_path/'compact'
    result=subprocess.run([sys.executable,str(source_root/'scripts/export_compact_dataset.py'),
        '--dataset',str(path),'--out',str(out),'--workers','2'],capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr
    corporate=json.loads((out/'corporate.json').read_text())
    assert corporate['distributions']==[]
    assert corporate['corporate_scope_reviews']==[review]
    assert corporate['corporate_scope_exclusions']==excluded
    moved=tmp_path/'moved';shutil.copytree(out,moved)
    records=json.loads((moved/'evidence-index.json').read_text())['records']
    issuer=next(r for r in records if r['evidence_id']==review['source_sha256'])
    assert not Path(issuer['local_path']).is_absolute()
    assert sha256(moved/issuer['local_path'])==review['source_sha256']


def test_builder_command_archives_review_and_original_for_future_refresh(tmp_path):
    import test_v04_readiness_converter as fixture
    from lqw.store import canonical
    _,security,_,index=fixture.fixture(tmp_path)
    index.append(fixture.original(tmp_path,'trade_cal',{'start_date':'20230103','end_date':'20230104'},
        [{'exchange':market,'cal_date':on,'is_open':1} for market in ('SSE','SZSE') for on in ('20230103','20230104')]))
    source=tmp_path/'source.json';source.write_text(canonical(index))
    addresses=tmp_path/'addresses.json';addresses.write_text(canonical({security['code']:{
        'security_id':security['security_id'],'venue':'SZSE','provider_listing_interval':{'start':security['list_date']}}}))
    workspace=tmp_path/'workspace'
    result=fixture.MODULE.main(['--source-index',str(source),'--address-map',str(addresses),
        '--start','2023-01-03','--end','2023-01-04','--workspace',str(workspace),'--output',str(tmp_path/'converted'),
        '--distribution-scope-review',str(BUNDLE/'distribution-scope-review.json')])
    from lqw.v04_service import load_dataset
    dataset=load_dataset(Store(workspace),result['dataset']['id'])
    review=dataset.data['corporate_scope_reviews'][0]
    assert review['beneficiary_code']=='140001'
    assert dataset.data['corporate_scope_exclusions']==[]
    original=next(s for s in dataset.data['source_manifest'] if s['id']==review['source_sha256'])
    from lqw.data_integrity import sha256
    assert sha256(workspace/original['body_path'])==review['source_sha256']
