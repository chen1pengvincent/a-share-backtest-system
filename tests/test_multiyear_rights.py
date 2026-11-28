from copy import deepcopy
import pytest
from lqw.contracts import ResearchBlocked
from lqw.multiyear_inputs import compile_rights


def fixture():
    days=['2022-01-18','2022-01-19','2022-01-25','2022-01-27','2022-02-15']
    primary={'daily':{('600030.SH','2022-01-18'):{'close':'25.70'},('600030.SH','2022-01-27'):{'pre_close':'24.23'}}}
    source={'call':{'function':'stock_allotment_cninfo','params':{'symbol':'600030','start_date':'20120101','end_date':'20261009'}},'rows':[{
        '证券代码':'600030','股票类别':'A股','公告日期':'2022-01-14','股权登记日':'2022-01-18','配股缴款起始日':'2022-01-19',
        '配股缴款截止日':'2022-01-25','除权基准日':'2022-01-27','配股上市日':'2022-02-15','配股价格':'14.43','配股比例':'1.5',
        '实际配股数量':'155202.1645','上市公告日期':'2022-02-10'}]}
    return source,primary,days


def run(source,primary,days):
    return compile_rights(source,'S','600030.SH',primary,days,days,{'S':{}},'2012-01-01','2026-10-09','input-test')


def test_rights_convert_per_ten_and_keep_actual_issue_quantity_separate():
    source,primary,days=fixture();events,checks=run(source,primary,days)
    assert events[0]['stages']['subscription']['terms']=={'shares_per_old_share':'0.15','subscription_price':'14.43'}
    assert events[0]['stages']['entitlement']['terms']['reference_price']=='24.23'
    assert events[0]['stages']['share_listing']['known_at'] is None
    assert checks[0]['source']['实际配股数量']=='155202.1645'


@pytest.mark.parametrize('key,value',[('配股比例','15'),('配股缴款截止日','2022-01-27'),('股权登记日','2022-01-19'),('股票类别','H股'),('实际配股数量','0'),('除权基准日',None)])
def test_material_rights_conflicts_block(key,value):
    source,primary,days=fixture();source['rows'][0][key]=value
    with pytest.raises(ResearchBlocked):run(source,primary,days)


def test_rights_duplicate_or_narrow_source_blocks():
    source,primary,days=fixture();source['rows'].append(deepcopy(source['rows'][0]))
    with pytest.raises(ResearchBlocked):run(source,primary,days)
    source,primary,days=fixture();source['call']['params']['start_date']='20220101'
    with pytest.raises(ResearchBlocked):run(source,primary,days)


def test_rights_keep_registration_and_subscription_before_future_ex_date():
    source,primary,days=fixture()
    past=[d for d in days if d <= '2022-01-24']
    primary['daily'].pop(('600030.SH','2022-01-27'))
    events,checks=compile_rights(source,'S','600030.SH',primary,past,past,{'S':{}},'2012-01-01','2022-01-24','input-test')
    assert len(events)==1
    assert events[0]['stages']['registration']['date']=='2022-01-18'
    assert events[0]['stages']['subscription']['date']=='2022-01-19'
    assert events[0]['stages']['entitlement']['terms']=={}
    assert checks[0]['reference_check']['status']=='future_stage_not_applied'


@pytest.mark.parametrize('key,value',[('公告日期',''),('配股上市日','2022-02-12'),('上市公告日期','2022-02-16')])
def test_rights_invalid_publication_or_non_session_listing_blocks(key,value):
    source,primary,days=fixture();source['rows'][0][key]=value
    with pytest.raises(ResearchBlocked):run(source,primary,days)
