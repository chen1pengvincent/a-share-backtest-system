"""独立从逐日原件重算两套收益，校验所有登记案、证据摘要和输入版本。"""
from collections import Counter
from decimal import Decimal as D
from functools import lru_cache
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re

p=Path(__file__).resolve().parent
v=p/'PB修复'
root=p.parents[1]

def read(f):return json.loads(f.read_bytes())
@lru_cache(maxsize=None)
def sha(f):
    with f.open('rb') as stream:return file_digest(stream,'sha256').hexdigest()
def bound(entry):
    f=p/entry['path']
    assert sha(f.resolve())==entry['sha256'],f
    return f
def records(f):return [json.loads(l) for l in f.open('rb') if l.strip()]

def verify_closeout(final):
    """从收官前签发成绩和磁盘原件验证本次仅修改发布资料。"""
    archived = v/'工程收官前'
    fingerprint = read(archived/'指纹.json')
    for name, digest in fingerprint['previous_release'].items():
        assert sha(archived/name) == digest, name
    previous = read(archived/'完整对比结果.json')
    old_audit = read(archived/'最终成绩独立复读.json')
    assert old_audit['verified'] == 43
    assert old_audit['report_json_sha256'] == sha(archived/'完整对比结果.json')
    assert old_audit['report_markdown_sha256'] == sha(archived/'最终对比报告.md')
    for name in ('full','sample300','indicators','histories','summary'):
        assert previous[name] == final[name], ('本次收官改变了历史成绩或证据', name)
    drift = {}
    for name, entry in fingerprint['engine'].items():
        relative = Path(name[7:]) if name.startswith('source/') else Path('audit')/name
        frozen = sha((p/'冻结实测源码/source'/relative).resolve())
        package = sha((root/'股票系统交接包-v3.1.1/source'/relative).resolve())
        assert entry == {'signed':frozen, 'package':package}, name
        if package != frozen:
            drift[name] = entry
    rows = {row['key']:row for group in ('full','sample300','histories','indicators') for row in final[group]}
    assert len(fingerprint['engine']) == 131 and rows.keys() == fingerprint['strategies'].keys()
    inventory = {}
    for key, row in rows.items():
        result = p/row['results_path']
        run = result.parent/'run'
        for name, digest in fingerprint['strategies'][key].items():
            path = result if name == '结果.json' else run/name
            assert sha(path.resolve()) == digest, (key, name)
        for item in read(run/'code-inventory-run.json'):
            name = item['path']
            if not Path(name).name.startswith('._'):
                assert fingerprint['engine'][name]['signed'] == item['sha256'], (key, name)
                inventory[name] = item['sha256']
    assert inventory.keys() == fingerprint['engine'].keys()
    assert fingerprint['bases'].keys() == final['pb_repair'].keys()
    for name, files in fingerprint['bases'].items():
        base = p/'底座'/name
        for path, digest in files.items():
            assert sha((base/path).resolve()) == digest, (name,path)
        assert read(base/'manifest.json')['files_sha256']['bars.npz'] == files['bars.npz']
        assert final['pb_repair'][name]['new_manifest'] == files['manifest.json']
    spec_files = [root/'股票系统交接包-v3.1.1/docs/TUSHARE_DATA_SPEC.md',
                  p.parent/'TUSHARE_DATA_SPEC.md',v/'TUSHARE_DATA_SPEC.md']
    assert all(sha(f) == final['spec_sha256'] for f in spec_files)
    checks = read(v/'分档反例核验.json')
    assert len(checks) == 17 and all(value is True for value in checks.values())
    testlog = v/'全仓回归.log'
    log_lines = testlog.read_text().splitlines()
    marker = log_lines[-1]
    assert marker.startswith('PYTEST_RESULT ')
    result = json.loads(marker.removeprefix('PYTEST_RESULT '))
    assert result['spec_sha256'] == final['spec_sha256']
    assert result['finance33'] == 33 and result['grading17'] == 17
    assert result['finance_in_pytest'] and result['grading_in_pytest']
    summaries = [line for line in log_lines if re.search(r'\b\d+ passed\b.*\bin [\d.]+s\b',line)]
    assert len(summaries)==1,'全仓日志应含单次完整 pytest 结果'
    observed = dict((key,int(number)) for number,key in
                    re.findall(r'(\d+) (passed|skipped|failed|errors?)\b',summaries[0]))
    assert result['failed']==observed.get('failed',0)==0
    assert result['errors']==observed.get('error',0)+observed.get('errors',0)==0
    assert all(result[name]==observed.get(name,0) for name in ('passed','skipped'))
    assert any('17 项通过' in line for line in log_lines)
    acceptance = final['engineering_acceptance']
    assert acceptance['pytest'] == result and acceptance['backtests_rerun_for_close'] == 0
    assert bound(acceptance['test_log']).resolve() == testlog.resolve()
    assert bound(acceptance['pre_close_fingerprints']).resolve() == (archived/'指纹.json').resolve()
    for name, digest in acceptance['daily_operations_sha256'].items():
        assert sha((root/'股票系统交接包-v3.1.1'/name).resolve()) == digest, name
    sources = {k:d for k,d in acceptance['daily_operations_sha256'].items() if k.endswith('.py')}
    assert 'source/scripts/prepare_settlement_view.py' in sources
    assert result['operations_sha256_start']==sources==result['operations_sha256_end']
    reconstruction=read(bound(acceptance['index_rebuild']))
    for name,digest in reconstruction['exact_files'].items():
        assert sha((p/'索引'/name).resolve())==digest
    for name,digest in reconstruction['non_incremental_script_sha256'].items():
        assert sources['source/scripts/'+name]==digest
    assert read(bound(acceptance['daily_update']))==acceptance['daily_update_results']
    return dict(before_sha256=sha(archived/'指纹.json'), previous_score_sha256=sha(archived/'完整对比结果.json'),
                frozen_sources=131, package_sources_unchanged=131, preexisting_package_differences=drift,
                unchanged_runs=43, unchanged_bases=7, spec_sha256=final['spec_sha256'],
                daily_operations_sha256=acceptance['daily_operations_sha256'],
                pytest=result, test_log_sha256=sha(testlog), grading_sha256=sha(v/'分档反例核验.json'))

def grade(d,t):
    if abs(d)<=D('.05') and abs(t)<=D('.05'):return 'A'
    return 'B' if abs(d)<=D('.20') and abs(t)<=D('.30') else 'D'
def eq(a,b):return abs(D(a)-D(b))<D('1e-20')
def native(row,reg):
    if row.get('record'):
        f=p/'聚宽免费流水'/row['case']/'公开曲线.jsonl'
        assert sha(f)==row['record']['chart_dates_sha256']
        content=records(f);field='equity_display'
    else:
        if 'native_path' in reg:
            f=root/reg['native_path']
        else:
            n=next(n for n in reg['native_originals'] if n.endswith('_daily.jsonl'));f=p.parent/'聚宽/研究原件'/n
        if not f.is_file():f=p/'对账原件'/(row['native_sha256']+f.suffix)
        assert sha(f)==row['native_sha256']
        content=read(f)['daily'] if f.suffix=='.json' else records(f);field='equity'
    return f,[r['date'] for r in content],[D(str(r[field])) for r in content]

def audit_run(directory,base,digest,calendar,reference):
    run=directory/'run';m=read(run/'run_manifest.json')
    assert sha(run/'run_manifest.json')==digest and m['calendar']==calendar
    for a in m['files'].values():assert sha((run/a['path']).resolve())==a['sha256'],(directory,a['path'])
    bm=read(base/'manifest.json')
    for a in read(run/'data-inventory-run.json'):
        assert sha((base/a['path']).resolve())==a['sha256']==bm['files_sha256'][a['path']],(base,a['path'])
    for a in read(run/'code-inventory-run.json'):
        name=a['path'];relative=Path(name[7:]) if name.startswith('source/') else Path('audit')/name
        source=root/'股票系统交接包-v3.1.1/source' if relative.name.startswith('._') else p/'冻结实测源码/source'
        assert sha((source/relative).resolve())==a['sha256'],relative
    s=read(run/'summary-run.json');assert s['run_complete'] and not s.get('failure')
    raw=records(run/'daily-run.jsonl');assert [r['date'] for r in raw]==calendar
    cash=D(m['initial_cash']);equities=[D(str(r['equity'])) for r in raw]
    minimum=min(D(str(r['cash'])) for r in raw)
    daily=max(abs(a-b)*100/b for a,b in zip(equities,reference,strict=True))
    terminal=(equities[-1]-reference[-1])*100/cash
    assert minimum>=0
    return dict(input_manifest=sha(base/'manifest.json'),run_manifest=digest,days=len(raw),min_cash=str(minimum),
                daily=str(daily),terminal=str(terminal),local=str((equities[-1]/cash-1)*100),native=str((reference[-1]/cash-1)*100),numeric=grade(daily,terminal))

def verified_code_inventory(directory, manifest):
    rows=read(directory/'run/code-inventory-run.json')
    raw=json.dumps(rows,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    assert sha256(raw.encode()).hexdigest()==manifest['code_sha256']
    location=Path(manifest['parameters']['loaded_lqw_source'])
    assert location in (root/'股票系统交接包-v3.1.1/source',p/'冻结实测源码/source')
    all_rows={row['path']:row['sha256'] for row in rows}
    assert len(rows)==len(all_rows)
    executable={}
    metadata=[]
    for name,digest in all_rows.items():
        path=Path(name)
        if path.name.startswith('._'):
            assert name.startswith('source/lqw/') and str(path.with_name(path.name[2:])) in all_rows
            sidecar=location/name.removeprefix('source/')
            with sidecar.open('rb') as stream:assert stream.read(8)==bytes.fromhex('0005160700020000'),name
            assert sha(sidecar)==digest,name
            metadata.append(name)
        else:
            executable[name]=digest
    return executable,metadata

def compare_config(production,control):
    a,b=[read(d/'run/run_manifest.json') for d in (production,control)]
    for k in ('strategy_sha256','initial_cash','execution_config_sha256','calendar'):
        assert a[k]==b[k],(control,k)
    prod_code,prod_metadata=verified_code_inventory(production,a)
    cf_code,cf_metadata=verified_code_inventory(control,b)
    assert prod_code==cf_code,(control,'可执行源码清单')
    keys=set(a['parameters'])|set(b['parameters'])
    differences={k for k in keys if a['parameters'].get(k)!=b['parameters'].get(k)}
    assert differences<={'data','out','run_id','account_workspace','loaded_lqw_source'},(control,differences)
    return dict(parameters=sorted(differences),identical_source_files=len(prod_code),
                production_appledouble=len(prod_metadata),control_appledouble=len(cf_metadata),
                production_code_sha256=a['code_sha256'],control_code_sha256=b['code_sha256'])

def verify_tables(final):
    markdown=(v/'最终对比报告.md').read_text()
    groups={'full':'全市场 5,562 股','sample300':'300 股抽样','indicators':'39 股技术指标','histories':'历史 34 组（含季节性 10 股宇宙）'}
    section=None;table_rows={}
    for line in markdown.splitlines():
        if line.startswith('## '):section=None
        if line.startswith('### '):
            section=next((k for k,label in groups.items() if line=='### '+label),None)
        if section and line.startswith('| '):
            values=[word.strip() for word in line.strip('|').split('|')]
            if len(values)==10 and ' · ' in values[0]:
                case=values[0].split(' · ')[1];cash=int(values[1])*10000;key=(section,case,cash)
                assert key not in table_rows
                table_rows[key]=values
    assert len(table_rows)==43
    for group in groups:
        for row in final[group]:
            values=table_rows[group,row['case'],row['cash']]
            assert values[2:6]==[f'{D(row[k]):.4f}' for k in ('native','local','daily','terminal')]
            assert values[6]==row['numeric_grade'] and values[8].split(' → ')[-1]==row['grade']
            assert values[9].startswith(row['attribution']['rule']+' · ')
            evidence=row['attribution']
            if evidence['residual_daily'] is not None:
                assert values[7].startswith(f"{D(evidence['residual_daily']):.4f} / {D(evidence['residual_terminal']):.4f}")
    for name,cover in final['pb_repair'].items():
        prefix='| '+name+' | ';line=next(line for line in markdown.splitlines() if line.startswith(prefix))
        values=[x.strip() for x in line.strip('|').split('|')]
        assert [int(x.replace(',','')) for x in values[1:4]]==[cover[k] for k in ('denominator','previous','current')]
        assert values[4:6]==[f"{D(cover[k])*100/cover['denominator']:.4f}" for k in ('previous','current')]
        both=final['pb_denominators']['bases'][name]
        after=both['after']
        counts=[after[x] for x in ('nonpositive_parent','nonpositive_common_only','adjusted_denominator')]
        assert [int(n.replace(',','')) for n in values[8:11]]==counts
        for cell,item,n in zip(values[11:13],(both['before'],after),('previous','current'),strict=True):
            excluded=item['nonpositive_parent']+item['nonpositive_common_only']
            denominator=item['all_traded']-excluded
            assert denominator==item['adjusted_denominator'] and item['all_traded']==cover['denominator']
            assert item['positive_pb']==cover[n] and item['unresolved']==denominator-cover[n]
            assert cell.rstrip('%')==f"{D(cover[n])*100/denominator:.4f}"
        causes=cover['missing_causes']
        assert counts[:2]==[causes['归母权益非正'],causes['普通股权益非正']]
    candidate=final['pb_denominators']['candidate']
    native=final['pb_candidate_check']
    assert candidate['decision_sha256']==native['decision_sha256'] and candidate['valuation_sha256']==native['valuation_sha256']
    assert candidate['base_manifest_sha256']==final['pb_repair']['发布窗5562']['new_manifest']
    assert candidate['dates'].keys()==native['dates'].keys() and len(candidate['dates'])==59
    sums=Counter()
    fields=('all_traded','positive_pb','nonpositive_parent','nonpositive_common_only','native_positive',
            'both_positive','missing_native_positive','adjusted_denominator','unresolved','absent_bar')
    for date,row in candidate['dates'].items():
        ref=native['dates'][date]
        assert row['all_traded']==ref['eligible'] and row['missing_native_positive']==ref['pb_local_missing_native_positive']
        assert row['native_positive']-row['both_positive']==row['missing_native_positive']
        assert 0 <= row['both_positive'] <= row['positive_pb'] <= row['adjusted_denominator']
        assert row['adjusted_denominator']==row['all_traded']-row['nonpositive_parent']-row['nonpositive_common_only']
        assert row['unresolved']==row['adjusted_denominator']-row['positive_pb']
        sums.update({k:row[k] for k in fields})
    totals=candidate['totals']
    assert all(totals[k]==sums[k] for k in fields)
    for label,n,d,field in [('全部调仓候选','positive_pb','all_traded','all_coverage_pct'),
                            ('剔除已知权益非正后的调仓候选','positive_pb','adjusted_denominator','adjusted_coverage_pct'),
                            ('聚宽 PB 为正的调仓候选','both_positive','native_positive','positive_among_native_positive_pct')]:
        values=next(line for line in markdown.splitlines() if line.startswith('| '+label+' |')).strip('|').split('|')
        assert [int(word.strip().replace(',','')) for word in values[1:3]]==[totals[n],totals[d]]
        ratio=100*D(totals[n])/totals[d]
        assert ratio==D(totals[field]) and values[3].strip()==f'{ratio:.4f}'
    return {'registered_rows':43,'coverage_rows':7,'candidate_rows':3,'candidate_rebalances':59}

def main():
    final=read(v/'完整对比结果.json');previous=read(bound(final['previous_release']))
    prev_check=read(v/'修复前/最终成绩独立复读.json');assert prev_check['report_json_sha256']==final['previous_release']['sha256'] and prev_check['verified']==43
    assert sha(v/'TUSHARE_DATA_SPEC.md')==final['spec_sha256']
    for ent in final['receipts'].values():bound(ent)
    assert read(v/'正净资产有量日PB覆盖率.json')==final['pb_denominators']
    closeout=verify_closeout(final)
    rc=read(v/'索引/权益负控.json');bi=read(v/'索引/balance_index.json')
    assert sha(v/'索引/权益负控.json')==bi['negative_controls_sha256'] and rc['accepted_false_positives']==0 and rc['known_positive']==24453
    assert sha(v/'索引/balances.json.gz')==bi['timeline_sha256'] and bi['issuer_supplements']['versions']==1302 and len(bi['issuer_supplements']['blocks'])==8
    bounds=final['pb_repair'];assert len(bounds)==7
    for k,b in bounds.items():
        assert sha(v/'底座'/k/'manifest.json')==b['new_manifest'] and sha(v/'修复前/底座'/k/'manifest.json')==b['old_manifest']
        assert final['strict_run_window_coverage'][k]['base_manifest_sha256']==b['new_manifest']==final['signed_financial_metadata_correction']['signed_bases'][k]['manifest_sha256']
    assert bounds['发布窗5562']['new_manifest']==final['vendor_pb_crosscheck']['base_manifest_sha256']==final['pb_candidate_check']['base_manifest_sha256']
    assert bounds['share-transfer-v35-scope30']['new_manifest']==final['history_value_rank']['new_manifest_sha256']==final['history_missing_example']['base_manifest']
    calendar=[day for day in read(v/'底座/发布窗5562/meta.json')['calendar'] if '2012-01-04'<=day<='2026-10-08']
    assert len(calendar)==len(set(calendar))==3582
    reg=read(p.parent/'34组及新增实测.json')
    registry={r['key'].replace(':','-'):r for r in reg['historical']}
    for group,prefix in [('sample300','样本300-'),('full_market','全市场-')]:
        registry.update({prefix+r['case']:r for r in reg[group]})
    controls=read(bound(final['receipts']['单源底座逐列核验.json']))
    valid_pairs={(d['production'],d['control']) for d in controls.values()}
    dependencies=read(bound(final['receipts']['43组实际字段依赖.json']))['cases']
    cases={}
    for group in ('full','sample300','histories','indicators'):
        prev={r.get('key','指标39-'+r['case']):r for r in previous[group]}
        for r in final[group]:
            key=r['key'];src,days,ref=native(r,registry.get(key));assert days==calendar
            rf=p/r['results_path'];assert sha(rf)==r['results_sha256'];raw=read(rf)
            base=bound(r['signed_input']).parent
            a=audit_run(rf.parent,base,r['local_manifest_sha256'],calendar,ref)
            assert a['run_manifest']==raw['manifest']
            for k in ('min_cash','local','native','daily','terminal'):assert eq(a[k],r[k]),(key,k,a[k],r[k])
            assert a['numeric']==r['numeric_grade'] and key not in cases
            dependency=dependencies[key]
            assert dependency['preserved']!=r['production_rerun'] and dependency['previous_manifest']==prev[key]['local_manifest_sha256']
            assert dependency['strategy_sha256']==read(rf.parent/'run/run_manifest.json')['strategy_sha256']
            if not r['production_rerun']:assert not dependency['read_changed_columns']
            if r['production_rerun']:assert base==v/'底座'/base.name and a['run_manifest']!=prev[key]['local_manifest_sha256']
            else:assert base==v/'修复前/底座'/base.name and a['run_manifest']==prev[key]['local_manifest_sha256']
            proof=r['attribution'];rule=proof['rule'];a['rule']=rule;a['reference_sha256']=sha(src);a['production_rerun']=r['production_rerun']
            if r['production_rerun'] or key=='S01_DMA-1000000':
                cf=read(bound(proof['counterfactual_evidence']))
                ctr=v/'实测'/('价值归因-'+key) if r['production_rerun'] else p/'实测/价值归因-历史单字段-S01_DMA-1000000'
                cm=read(ctr/'run/run_manifest.json');cb=Path(cm['parameters']['data'])
                c=audit_run(ctr,cb,cf['counterfactual_manifest'],calendar,ref)
                assert cf['production_manifest']==a['run_manifest'] and cf['native']==sha(src)
                assert eq(c['daily'],cf['daily']) and eq(c['terminal'],cf['terminal']) and c['numeric']==cf['counterfactual_grade']
                assert eq(c['min_cash'],cf['counterfactual_min_cash']) and read(cb/'干预范围.json')['parent']==a['input_manifest']
                c['parameter_differences']=compare_config(rf.parent,ctr)
                assert (a['input_manifest'],c['input_manifest']) in valid_pairs
                a['counterfactual']=c
            if a['numeric'] in ('A','B'):assert r['grade']==a['numeric'] and rule=='数值'
            elif rule=='C-1':
                e=proof['equivalence'];assert e['days']==3582 and max(map(D,e['maximum_yuan'].values()))<=D('1e-9') and e['orders_before']==e['orders_after'] and not e['different_orders']
                assert r['before_grade']=='C' and proof['prior_proofs'] and r['grade']=='C'
            elif rule=='C-2':
                assert r['before_grade']==r['grade']=='C' and proof['prior_proofs'] and not proof['new_unexplained_events']
                d,t=D(r['daily']),abs(D(r['terminal']));od,ot=D(r['before_daily']),abs(D(r['before_terminal']))
                assert d<od or t<ot or (d==od and t==ot)
            elif rule=='C-3' and r.get('record'):
                ev=read(bound(proof['disclosed_evidence']));ct=read(bound(proof['counterfactual_evidence']))
                assert ev['production']==a['run_manifest'] and ct['counterfactual_manifest']==ev['counterfactual'] and ev['proof_on_disclosed_scope']
                assert ev['source_switched_quantity_equal']==ev['all_disclosed_dates'] and ev['observed_signals']==ev['source_switched_signals_equal']
                ctr=p/'实测'/('价值归因-'+key);cb=Path(read(ctr/'run/run_manifest.json')['parameters']['data']);c=audit_run(ctr,cb,ev['counterfactual'],calendar,ref)
                assert eq(c['daily'],proof['residual_daily']) and eq(c['terminal'],proof['residual_terminal']) and r['grade']=='C'
                assert (a['input_manifest'],c['input_manifest']) in valid_pairs
                c['parameter_differences']=compare_config(rf.parent,ctr);a['counterfactual']=c
            elif rule=='C-3' and proof.get('factor_evidence'):
                ev=read(bound(proof['factor_evidence']));f=v/'当前运行双账'/(key+'.json');lc=read(f)
                assert ev['ledger_sha256']==sha(f) and ev['proved'] and ev['new_manifest']==a['run_manifest'] and ev['original_sha256']==sha(src)
                assert ev['signals']==ev['native_factor_equal']==ev['production_reproduced'] and ev['dates_missing_native_factors']==0
                assert all(not arm['errors'] and arm['counts']['收盘现金']==3582 for arm in lc['arms']) and lc['kill_tests']
                assert r['grade']=='C'
            elif rule=='C-3':
                assert a['counterfactual']['numeric'] in ('A','B') and r['grade']=='C'
            else:assert rule=='D' and r['grade']=='D'
            a['grade']=r['grade'];cases[key]=a
    assert len(cases)==43 and sum(c['production_rerun'] for c in cases.values())==7
    for k,field in [('business','grade'),('numeric','numeric')]:
        counts=Counter(a[field] for a in cases.values());assert all(counts[g]==final['summary'][k][g] for g in 'ABCD')
    verified_tables=verify_tables(final)
    audit=dict(verified=43,markdown_tables=verified_tables,native_exact_cases=40,native_chart_cases=3,days_each=3582,report_json_sha256=sha(v/'完整对比结果.json'),report_markdown_sha256=sha(v/'最终对比报告.md'),prior_audit_sha256=sha(v/'修复前/最终成绩独立复读.json'),engineering_closeout=closeout,cases=cases)
    f=v/'最终成绩独立复读.json';t=f.with_suffix('.tmp');t.write_text(json.dumps(audit,ensure_ascii=False,indent=2));t.replace(f)
    print('43 次生产回测已逐日重算；输入、冻结源码、归因及报告摘要均已验证。',flush=True)
if __name__=='__main__':main()
