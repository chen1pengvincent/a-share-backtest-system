"""Attach an already verified research folder to the local daily workbench."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
import uuid

SOURCE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SOURCE))
from lqw.daily_backtests import DailyBacktests


def main():
    p=argparse.ArgumentParser();p.add_argument('--result',type=Path,required=True);p.add_argument('--system',type=Path,required=True);p.add_argument('--data',type=Path,required=True);p.add_argument('--name',required=True);a=p.parse_args()
    result=a.result.resolve();system=a.system.resolve();data=a.data.resolve();source=system/'source';manifest=json.loads((result/'run_manifest.json').read_text())
    kind='factor' if (result/'factor-report.json').is_file() else 'strategy'
    for item in manifest['files'].values():
        with (result/item['path']).open('rb') as stream:assert hashlib.file_digest(stream,'sha256').hexdigest()==item['sha256'],item['path']
    expected=manifest.get('input_sha256') if kind=='factor' else {x['path']:x['sha256'] for x in json.loads((result/'data-inventory-run.json').read_text())}
    for name in ('meta.json','bars.npz','day_index.npz','corporate.json'):
        with (data/name).open('rb') as stream:assert hashlib.file_digest(stream,'sha256').hexdigest()==expected[name],name
    identity=uuid.uuid4().hex;directory=system/'workspace/daily-backtests'/identity;stage=system/'evidence'/('.import-'+identity);stage.mkdir(parents=True)
    now=datetime.now(timezone.utc).isoformat();job={'id':identity,'name':a.name,'status':'completed','created_at':now,'finished_at':now,'message':'已导入完整原始结果。','imported_from':str(result),'imported_manifest_sha256':hashlib.sha256((result/'run_manifest.json').read_bytes()).hexdigest(),'workflow_version':'verified-daily-v1','account_basis':'simulation_not_broker_certification','dataset_identity':json.loads((data/'meta.json').read_text())['dataset_identity']}
    command=[str(source/'.venv/bin/python'),'-u',str(source/'scripts'/('run_factor_study.py' if kind=='factor' else 'run_verified_backtest.py')),'--data',str(data),'--out',str(directory/'result')]
    if kind=='factor':
        factor=json.loads((result/'factor.json').read_text());study=json.loads((result/'study.json').read_text());report=json.loads((result/'factor-report.json').read_text())
        for name in ('factor','study'):shutil.copy2(result/(name+'.json'),stage/(name+'.json'));command+=['--'+name,str(directory/(name+'.json'))]
        job.update(kind='factor',start=study['start_date'],end=study['end_date'],securities=len({x['security_id'] for x in json.loads((data/'meta.json').read_text())['securities']}),research=report['registration'],scope=study['scope'])
        binding=json.loads((result/'resume-inputs.json').read_text());codes=binding.get('codes')
    else:
        assert DailyBacktests.completed_output(result,job),'result has not passed independent accounting'
        params=manifest['parameters'];spec=json.loads((result/'resolved-strategy-run.json').read_text());(stage/'strategy.json').write_text(json.dumps(spec,ensure_ascii=False,indent=2))
        command+=['--strategy',str(directory/'strategy.json'),'--tag','run']
        for key in ('start','end','cash','kdj_mode','fill_model','participation','exit_policy','dividend_tax','quantity_mode','point_in_time_mode','fractional_shares','delisting_policy','history_calendar_window'):
            if key in params and params[key] is not None:command+=['--'+key.replace('_','-'),str(params[key])]
        for key in ('jq_parity','zero_costs','rebalance_at_open'):
            if params.get(key):command+=['--'+key.replace('_','-')]
        job['execution_options']={k:params[k] for k in ('fractional_shares','delisting_policy','history_calendar_window','rebalance_at_open') if params.get(k) is not None}
        codes=Path(params['codes_file']).read_text().split() if params.get('codes_file') else None
        report=json.loads((result/'report-run.json').read_text());job.update(start=manifest['start'],end=manifest['end'],cash=str(manifest['initial_cash']),profile='jq' if params.get('jq_parity') else 'historical',universe='custom' if codes else 'all',total_sessions=report['summary']['sessions'],securities=len(codes) if codes else len(json.loads((data/'meta.json').read_text())['securities']),research={'question':a.name,'seen_history':'本次为已查看历史上的探索；保留参数与完整记录。'})
    if codes:
        (stage/'codes.txt').write_text('\n'.join(codes)+'\n');command+=['--codes-file',str(directory/'codes.txt')];job['securities']=len(codes)
    job['command']=command
    try:
        shutil.copytree(result,stage/'result')
        (stage/'job.json').write_text(json.dumps(job,ensure_ascii=False,indent=2));directory.parent.mkdir(parents=True,exist_ok=True);stage.replace(directory)
    finally:
        if stage.exists():shutil.rmtree(stage)
    print(json.dumps({'id':identity,'kind':kind,'name':a.name,'result':str(directory/'result')},ensure_ascii=False))


if __name__=='__main__':main()
