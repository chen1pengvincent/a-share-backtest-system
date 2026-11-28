from decimal import Decimal as D
from lqw.financial_valuation import equity_timeline
from lqw.financial_valuation import EQUITY_DETAILS
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from precision_equity import evaluate, ReportedBPS


class Shares:
    def __init__(self, end, announced):
        self.end, self.announced = end, announced

    def at(self, code, day):
        return self.end if day=='20161231' else self.announced


def data():
    return {**dict.fromkeys(EQUITY_DETAILS), 'ts_code':'600420.SH',
            'total_hldr_eqy_exc_min_int':D('5703981067.87'), 'total_share':D('555229464'),
            'cap_rese':D('3016982815.49'), 'surplus_rese':D('153615017.17'),
            'undistr_porfit':D('1979294697.54'),'oth_comp_income':D('-1140926.33'),
            'end_date':'20161231','ann_date':'20170323','f_ann_date':'20170323',
            'oth_eqt_tools':D('267496062'),'report_type':'1','update_flag':'0'}


def test_positive_other_disclosed_and_blinded_conflicting_capital():
    v=data(); shares=Shares(D('287733402'),D('555229464'))
    assert evaluate(v,shares)[1] == D('267496062')
    assert evaluate(v,shares,masked=True)[1:] == (None,'period_share_capital_conflict','components_reconcile')


def test_share_change_requires_independent_evidence_and_exact_bps_version():
    v=dict(data(),oth_eqt_tools=None,total_hldr_eqy_exc_min_int=D('2100.10'),total_share=D('1000'),
           cap_rese=D('100.10'),surplus_rese=0,undistr_porfit=900,oth_comp_income=None)
    assert evaluate(v,Shares(D(1000),D(1000)))[1] is None
    assert evaluate(v,Shares(D(1100),D(1000)))[2]=='share_lag'
    b=ReportedBPS.__new__(ReportedBPS)
    key=v['ts_code'],v['end_date'],v['ann_date']
    b.rows={key:{D('2.1001')}}
    assert evaluate(v,Shares(None,None),bps=b)[2]=='share_lag_bps_reconciled'
    b.rows={key:{D('2.1001'),D('2.15')},(key[0],key[1],'20170324'):{D('2.1001')}}
    assert evaluate(v,Shares(None,None),bps=b)[1] is None


def test_same_period_no_downgrade_or_carry_across_changed_parent_or_conflict():
    def select(r):
        return r['total_hldr_eqy_exc_min_int'],r['oth_eqt_tools'],r.get('proof','unresolved')
    original=dict(data(),oth_eqt_tools=D(0),proof='verified_zero_other_equity_supplement',source_sha256='A')
    later=dict(original,ann_date='20170324',f_ann_date='20170324',oth_eqt_tools=None,proof='unresolved',source_sha256='B')
    revised=dict(later,ann_date='20170325',f_ann_date='20170325',total_hldr_eqy_exc_min_int=D(100))
    rows,_=equity_timeline([revised,later,original],component_resolver=select,keep_verified=True)
    assert rows[0]['effective_date']=='20170323' and rows[1]['other_equity_instruments']=='0'
    assert rows[1]['source_sha256']==['A','B'] and rows[2]['other_equity_instruments'] is None
    opposite=dict(original,oth_eqt_tools=D(10),proof='disclosed')
    rows,diag=equity_timeline([opposite,original],component_resolver=select,keep_verified=True)
    assert diag['conflicts']==1 and rows[0]['other_equity_instruments'] is None

    reported_child=dict(original,oth_eqt_tools=None,proof='explicit_subinstrument')
    rows,diag=equity_timeline([reported_child,original],component_resolver=select,keep_verified=True)
    assert diag['conflicts']==1 and rows[0]['other_equity_instruments'] is None
