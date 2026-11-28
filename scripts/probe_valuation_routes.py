"""Reproducible same-date probes; use retained HTTPS client and account Keychain."""
from pathlib import Path
import argparse,json,sys
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts')]
import audit_tushare_contracts as audit
HERE=Path(__file__).resolve().parent
for api in ['daily_basic','stk_factor_pro']:
 audit.FIELDS[api]='ts_code,trade_date,close,pb,pe_ttm,total_mv,total_share'
audit.FIELDS['bak_basic']='ts_code,trade_date,pb,pe,bvps,total_assets,total_share'
audit.FIELDS['balancesheet']='ts_code,ann_date,f_ann_date,end_date,report_type,total_hldr_eqy_exc_min_int,oth_eqt_tools,total_share'
audit.FIELDS['fina_indicator']='ts_code,ann_date,end_date,bps,eps,dt_eps,update_flag'
audit.FIELDS['express']='ts_code,ann_date,end_date,n_income,total_assets,total_hldr_eqy_exc_min_int,bps,is_audit,update_flag'
queries=[]
def add(name,api,params,limit=2000):queries.append({'id':name,'api':api,'params':params,'limit':limit})
for code,day in [('000725.SZ','20140514'),('000623.SZ','20210707'),('600500.SH','20190401'),('600256.SH','20140701')]:
 for api in ['daily_basic','stk_factor_pro','bak_basic']:
  add(api+'-'+code+'-'+day,api,{'ts_code':code,'trade_date':day})
for code,period in [('000725.SZ','20140331'),('000623.SZ','20210331')]:
 for api in ['balancesheet','fina_indicator']:
  add(api+'-'+code,api,{'ts_code':code,'period':period})
add('dividend-601898-code','dividend',{'ts_code':'601898.SH'})
add('dividend-601898-date','dividend',{'ts_code':'601898.SH','ex_date':'20240820'})

if __name__ == '__main__':
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument('--workspace',type=Path,required=True)
 parser.add_argument('--out',type=Path,required=True)
 parser.add_argument('--only-financial-updates',action='store_true',help='Probe early financial announcements behind remaining valuation differences')
 args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
 if args.only_financial_updates:
  queries=[{'id':'express-'+code+'-'+period,'api':'express','params':{'ts_code':code,'period':period},'limit':100} for code,period in [('002142.SZ','20190630'),('601288.SH','20171231'),('600500.SH','20181231')]]
 p=args.out/'request-plan.json';p.write_text(json.dumps(queries,ensure_ascii=False,indent=2))
 sys.argv=[sys.argv[0],'--workspace',str(args.workspace),'--out',str(args.out),'--cases',str(p)]
 raise SystemExit(audit.main())
