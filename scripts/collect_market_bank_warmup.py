"""Six bounded warmup requests for the preregistered two-bank market-input check."""
from pathlib import Path
import json
from lqw.data import canonical
from lqw.multiyear_provider import PROGRAMME, atomic, digest, now, request_tushare, status
from lqw.security import Keychain
from scripts.sample_real_boundaries import ReadOnlyCredentialReference

ROOT=Path(__file__).resolve().parents[1]/'evidence/multiyear-research-20261011'
OUT=ROOT/'market-bank-inputs'

def main():
    OUT.mkdir(exist_ok=True)
    original=ROOT/'frozen-inputs-shsz-v1/plan.json'
    requests=[{'api':api,'params':{'ts_code':code,'start_date':'20101101','end_date':'20111231'},'limit':limit}
              for code in ('000001.SZ','600000.SH') for api,limit in (('daily',6000),('adj_factor',6000),('suspend_d',5000))]
    plan={'schema_version':'lqw-market-bank-warmup-requests-v1','programme_sha256':PROGRAMME,
          'purpose':'Verify actual all-market partitions can supply the existing complete 2012..2026 two-bank account',
          'existing_plan_sha256':digest(original.read_bytes()),'requests':requests,
          'new_calls_max':6,'prior_results_observed':True,'selection_and_account_parameters_unchanged':True,
          'coverage':'warmup only; evaluation still 2012-01-01..2026-10-09',
          'global_caps_unchanged':True,'serialization':'shared provider lock and persistent last-attempt 1.25 second spacing',
          'qualification':'not_granted'}
    path=OUT/'warmup-request-plan-v1.json'
    if path.exists():assert path.read_bytes()==canonical(plan)
    else:atomic(path,canonical(plan))
    report={'plan_sha256':digest(canonical(plan)),'started_at':now(),'before':status(),'receipts':[],'complete':False}
    try:
        for request in requests:
            receipt=request_tushare(lambda:Keychain(ReadOnlyCredentialReference()).get(),request,OUT/'warmup-primary',attempt_checkpoint=30000)
            result=receipt.get('result',{})
            report['receipts'].append({'id':receipt['id'],'call':receipt['call'],'rows':result.get('row_count'),'accepted':result.get('accepted'),'at_limit':result.get('at_limit')})
            assert result.get('accepted') is True and result.get('at_limit') is False,'Warmup request incomplete'
            atomic(OUT/'warmup-progress-v1.json',canonical(report))
        report['complete']=True
    finally:
        report.update(finished_at=now(),after=status());raw=canonical(report)
        atomic(OUT/('warmup-attempt-'+digest(raw)+'.json'),raw);atomic(OUT/'warmup-progress-v1.json',raw)
    print(json.dumps(report,ensure_ascii=False))

if __name__=='__main__':main()
