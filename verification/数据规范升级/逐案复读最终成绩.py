"""从签发流水重算全窗收益差并验证七套输入与四十三次运行的绑定。"""
from decimal import Decimal as D
from functools import lru_cache
from hashlib import file_digest
import json
from pathlib import Path
import sys
from 核对历史归因继承 import find_previous

p = Path(__file__).resolve().parent
root = p.parents[1]


def read(f):
    return json.loads(f.read_bytes())


@lru_cache(maxsize=None)
def sha(f):
    with f.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def records(f):
    return [json.loads(line) for line in f.open('rb') if line.strip()]


if '--pb-repair' in sys.argv or ((p/'完整对比结果.json').is_file() and read(p/'完整对比结果.json').get('schema')=='普通股PB双口径-v1'):
    from 复读双口径最终成绩 import main
    main()
    raise SystemExit(0)
partial = '--partial' in sys.argv[1:]
final = read(p/('已完成对比结果.json' if partial else '完整对比结果.json'))
registry = read(p.parent/'34组及新增实测.json')
assert final['registered_runs'] == 43 and final['additional_credits_used'] == 0
if not partial:
    assert final['finished'] == 43 and not final['awaiting_counterfactual'] and not final['awaiting_indicator_factor_check'] and not final['awaiting_sample_old_data_control']
spec = root/'股票系统交接包-v3.1.1/docs/TUSHARE_DATA_SPEC.md'
assert sha(spec) == final['spec_sha256'] == sha(p.parent/'TUSHARE_DATA_SPEC.md')
calendar = [d for d in read(p/'底座/发布窗5562/meta.json')['calendar'] if '2012-01-04' <= d <= '2026-10-08']
assert len(calendar) == len(set(calendar)) == 3582
paths = {v['key'].replace(':','-'):root/v['native_path'] for v in registry['historical']}
old_cases={v['key'].replace(':','-'):v for v in registry['historical']}
for group,scope in [('sample300','样本300'),('full_market','全市场')]:
    for v in registry[group]:
        daily = next(n for n in v['native_originals'] if n.endswith('_daily.jsonl'))
        paths[scope+'-'+v['case']] = p.parent/'聚宽/研究原件'/daily
        old_cases[scope+'-'+v['case']]=v
checks = {}
for group in ('histories','full','sample300','indicators'):
    for row in final[group]:
        if partial and not row.get('local_manifest_sha256'):
            continue
        key = row.get('key','指标39-'+row['case'])
        folder = p/'实测'/key
        run = folder/'run'
        manifest = read(run/'run_manifest.json')
        assert manifest['calendar'] == calendar
        assert sha(run/'run_manifest.json') == row.get('local_manifest_sha256')
        for entry in manifest['files'].values():
            assert sha(run/entry['path']) == entry['sha256'], (key, entry['path'])
        data = Path(manifest['parameters']['data'])
        if group == 'sample300':
            assert data.resolve() == (p/'底座/样本300').resolve()
        elif group == 'indicators':
            assert data.resolve() == (p/'底座/指标39').resolve()
        elif group == 'full':
            assert data.resolve() == (p/'底座/发布窗5562').resolve()
        else:
            assert data.name.startswith('share-transfer-') and data.resolve() == (p/'底座'/data.name).resolve()
        base = read(data/'manifest.json')
        for v in read(run/'data-inventory-run.json'):
            assert sha((data/v['path']).resolve()) == v['sha256'] == base['files_sha256'][v['path']]
        for v in read(run/'code-inventory-run.json'):
            name=v['path']
            rel=Path(name[7:]) if name.startswith('source/') else Path('audit')/name
            owner=root/'股票系统交接包-v3.1.1/source' if rel.name.startswith('._') else p/'冻结实测源码/source'
            assert sha((owner/rel).resolve())==v['sha256'], (key,name)
        bars = records(run/'daily-run.jsonl')
        assert [v['date'] for v in bars] == calendar
        cash=D(manifest['initial_cash'])
        equity=[D(str(v['equity'])) for v in bars]
        last=(equity[-1]-cash)/cash*100
        assert last==D(row.get('local',row.get('local_return_pct')))
        check=dict(days=len(equity), min_cash=str(min(D(str(v['cash'])) for v in bars)),
                   local_return_pct=str(last), run_manifest_sha256=sha(run/'run_manifest.json'))
        if group=='indicators':
            src=p/'聚宽免费流水'/row['case']/'公开曲线.jsonl'
            assert sha(src)==row['record']['chart_dates_sha256']
            curve=records(src)
            assert [v['date'] for v in curve]==calendar
            ref=[D(v['equity_display']) for v in curve]
            expected_daily=row['max_daily_rel_pct_display']
            expected_term=row['terminal_pp_display']
            check.update(reference='网页显示权益',raw_month_days=row['exact_native_days'])
        else:
            prior=old_cases[key]
            old_manifest=prior.get('after_local_manifest') or prior.get('after_manifest') or prior.get('local_manifest')
            older=find_previous(prior,old_manifest)
            old_run=read(older/'run_manifest.json')
            assert old_run['strategy_sha256']==manifest['strategy_sha256'],key
            old_exec=read(older/'execution-config-run.json');new_exec=read(run/'execution-config-run.json')
            keys=set(old_exec)|set(new_exec)
            changes={k:[old_exec.get(k),new_exec.get(k)] for k in sorted(keys) if old_exec.get(k)!=new_exec.get(k)}
            check['old_manifest_sha256']=old_manifest
            check['execution_config_differences']=changes
            assert set(changes)<={'target_order_style','opening_prints','kdj_mode'},(key,changes)
            src=paths[key]
            if not src.is_file():
                src=p/'对账原件'/(row['native_sha256']+src.suffix)
            assert sha(src)==row['native_sha256']
            curve=read(src)['daily'] if src.suffix=='.json' else records(src)
            assert [v['date'] for v in curve]==calendar
            ref=[D(str(v['equity'])) for v in curve]
            expected_daily=row['daily']
            expected_term=row['terminal']
            assert (ref[-1]-cash)/cash*100==D(row['native'])
            assert last-D(row['native'])==D(row['terminal'])
            check['reference']='聚宽逐日原值'
        maximum=max(abs(x-y)*100/y for x,y in zip(equity,ref,strict=True))
        terminal=(equity[-1]-ref[-1])*100/cash
        assert abs(maximum-D(expected_daily))<D('1e-20') and abs(terminal-D(expected_term))<D('1e-20')
        check.update(max_daily_rel_pct=str(maximum),terminal_pp=str(terminal),native_sha256=sha(src))
        checks[key]=check
assert len(checks)==final['finished']
if partial:
    print('已复核',len(checks),'组')
    raise SystemExit(0)
assert len(checks)==43
out=dict(verified=43,native_exact_cases=40,native_chart_cases=3,days_each=3582,
         report_json_sha256=sha(p/'完整对比结果.json'),cases=checks)
(p/'最终成绩独立复读.json').write_text(json.dumps(out,ensure_ascii=False,indent=2))
print('43 组输入、原件、流水、最大日差和期末差复核通过。')
