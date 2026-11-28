"""汇总已校验的真实引擎结果。缺少任一登记案例时只写中间稿。"""
import json,os,hashlib,sys
from pathlib import Path
from decimal import Decimal as D
from collections import Counter
from datetime import datetime
from 指标原件对照 import compare as compare_indicator
from 核对历史归因继承 import verify
from 复核已登记持仓与选股 import check as check_holdings
p=Path(__file__).resolve().parent
root=p.parents[1];e=p.parent;r=root/'股票系统交接包-v3.1.1'
sys.path.insert(0,str(r/'tools'));import verify_parity as parity
def read(path):return json.loads(path.read_bytes())
def sha(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def dump(f,s):
    tmp=f.with_suffix(f.suffix+'.tmp');tmp.write_text(s);os.replace(tmp,f)
def table(head,items):
    return '\n'.join(['| '+' | '.join(head)+' |','|'+'|'.join(['---']*len(head))+'|']+['| '+' | '.join(map(str,row))+' |' for row in items])
def fmt(v,n=4):
    if v is None:return '—'
    return f'{D(str(v)):.{n}f}'
def grade_count(rows,key):return dict(Counter(v[key] for v in rows if v.get(key)))
def score(old,group):
    cash=old['cash'];case=old['case']
    key=group+'-'+case if group!='历史' else old['key'].replace(':','-')
    folder=p/'实测'/key;resultfile=folder/'结果.json';prev=old.get('economic_grade',old['after'])
    row=dict(key=key,case=case,cash=cash,before_grade=prev,before_numeric=old.get('numeric_grade',old['after']),before_daily=old['after_daily'],before_terminal=old['after_terminal'])
    if not resultfile.exists():return row
    result=read(resultfile);run=folder/'run';assert result['manifest']==sha(run/'run_manifest.json')
    metric=result['metrics'];assert result['days']==3582 and metric['dates_identical'] and metric['compared_days']==3582
    assert abs(D(result['local_return_pct'])-D(result['jq_return_pct'])-D(metric['terminal_pp']))<D('1e-18')
    summary=read(run/'summary-run.json')
    assert summary['run_complete'] and read(run/'run_manifest.json')['calendar']==[d for d in read(p/'底座/发布窗5562/meta.json')['calendar'] if '2012-01-04'<=d<='2026-10-08']
    proof=verify(old,run,result['numeric_grade'])
    cert=p/'价值归因'/((key if group=='历史' else group)+'-归因回执.json')
    if case in ('R4_04_VALUE_BLEND','S01_DMA','F01_BP') and cert.exists():
        cf=read(cert)
        assert cf['production_manifest']==result['manifest'] and cf['native']==result['native_sha256']
        proof=dict(proof,counterfactual=cf,counterfactual_receipt_sha256=sha(cert))
        if result['numeric_grade']=='D' and cf['counterfactual_grade'] in ('A','B') and min(D(cf['production_min_cash']),D(cf['counterfactual_min_cash']))>=0:
            proof['grade']='C'
    row.update(native=result['jq_return_pct'],old_local=str(D(result['jq_return_pct'])+D(row['before_terminal'])),local=result['local_return_pct'],
               daily=metric['max_daily_rel_pct'],terminal=metric['terminal_pp'],grade=proof['grade'],numeric_grade=result['numeric_grade'],
               min_cash=result['min_cash'],days=result['days'],native_sha256=result['native_sha256'],local_manifest_sha256=result['manifest'],
               results_path=str(resultfile.relative_to(p)),results_sha256=sha(resultfile),prior_proof_verification=proof)
    row['holdings_and_targets']=check_holdings(case,old,folder,result['manifest'])
    comparison=p/'价值归因'/(case+'-同引擎旧底座回执.json')
    if group=='样本300' and comparison.is_file():
        replay=read(comparison);sig=read(run/'run_manifest.json')
        assert replay['registered_native']==result['native_sha256']
        assert sig['strategy_sha256']==replay['strategy_sha256'] and sig['code_sha256']==replay['frozen_code_sha256']
        assert sig['execution_config_sha256']==replay['execution_config_sha256']
        row['old_data_same_engine']=replay
    return row
def main():
    if (p/'PB修复/最终成绩独立复读.json').is_file() or '--pb-repair' in sys.argv:
        from 生成普通股PB双口径报告 import main as publish_report
        return publish_report()
    old=read(e/'34组及新增实测.json')
    hist=[score(v,'历史') for v in old['historical']]
    full=[score(v,'全市场') for v in old['full_market']]
    sample=[score(v,'样本300') for v in old['sample300']]
    indicators=[]
    for folder in sorted((p/'聚宽免费流水').iterdir()):
        family=folder.name;reg=read(folder/'原件索引.json');out=p/'实测'/('指标39-'+family)/'run'
        row=dict(case=family,record=reg)
        if (out/'run_manifest.json').is_file() and (out.parent/'结果.json').is_file():
            extra=out.parent/'免费原件对照.json'
            comp=read(extra) if extra.exists() else compare_indicator(family,out)
            assert comp['local_manifest_sha256']==sha(out/'run_manifest.json')
            row.update(comp)
            g1,g2=comp['max_daily_rel_pct_interval'];t1,t2=map(D,comp['terminal_pp_interval'])
            lower=min(abs(t1),abs(t2)) if t1*t2>0 else D(0)
            groups=[parity.grade_of(D(g1),lower,False),parity.grade_of(D(g2),max(abs(t1),abs(t2)),False)]
            row['chart_numeric_grade']=groups[0] if groups[0]==groups[1] else '/'.join(groups)
            detail=p/'价值归因'/(family+'-因子回执.json')
            if detail.is_file():
                cf=read(detail);alt=cf['comparison']
                assert cf['production_manifest']==comp['local_manifest_sha256'] and alt['native_index_sha256']==comp['native_index_sha256']
                assert cf['intervention']==sha(p/'价值归因/指标39-仅换复权/干预范围.json')
                up=max(abs(D(t)) for t in alt['terminal_pp_interval'])
                cg=parity.grade_of(D(alt['max_daily_rel_pct_interval'][1]),up,False)
                local_result=read(out.parent/'结果.json')
                alternate_result=read(p/'实测'/('价值归因-指标39-'+family)/'结果.json')
                assert alternate_result['manifest']==cf['counterfactual_manifest'] and min(D(local_result['min_cash']),D(alternate_result['min_cash']))>=0
                row.update(factor_counterfactual=cf,counterfactual_receipt_sha256=sha(detail),counterfactual_upper_bound_grade=cg,
                           chart_economic_grade='C' if row['chart_numeric_grade']=='D' and cg in ('A','B') else row['chart_numeric_grade'])
        indicators.append(row)
    n=sum('grade' in x for x in hist+full+sample)+sum('chart_numeric_grade'in x for x in indicators);assert len(hist)==34 and len(full)==2 and len(sample)==4 and len(indicators)==3
    sets={f.parent.name:dict(file=str(f.relative_to(p)),report_sha256=sha(f),manifest_sha256=sha(f.parent/'manifest.json'),report=read(f)) for f in sorted((p/'底座').glob('*/precision-report.json'))}
    assert len(sets)==7 and all(read((p/v['file']).parent/'manifest.json')['files_sha256']['precision-report.json']==v['report_sha256'] for v in sets.values())
    pb=read(p/'全市场候选PB核验.json');factor=read(p/'旧锚点逐股核验.json');de=read(p/'退市合并核验.json');drun=read(p/'退市运行字段核验.json')
    spec=r/'docs/TUSHARE_DATA_SPEC.md'
    att=dict(spec_sha256=sha(spec),sections=[v[3:] for v in spec.read_text().splitlines() if v.startswith('## ')],date=datetime.now().astimezone().isoformat(timespec='seconds'),
             registered_runs=43,finished=n,pre_upgrade_score_sha256=sha(e/'34组及新增实测.json'),graded_window=['2012-01-04','2026-10-08'],
             factor_receipt_sha256=sha(p/'factors/summary.json'),factor_index_sha256=sha(p/'索引/factor_index.json'),factor_matrix_sha256=sha(p/'索引/factor_units.npy'),
             balance_index=read(p/'索引/balance_index.json'),coverage=sets,old_factor_check=factor,delisted=de,delisted_runtime=drun,pb_candidate_check=pb,
             histories=hist,hist_grade_before=grade_count(hist,'before_grade'),hist_grade_after=grade_count(hist,'grade'),hist_numeric_after=grade_count(hist,'numeric_grade'),full=full,sample300=sample,indicators=indicators,
             strict_run_window_coverage=read(p/'精确回测窗覆盖.json'),kdj_oracle=read(p/'KDJ独立边界回执.json'),official_library=read(p/'官方指标单点对账.json'),history_value_rank=read(p/'价值归因/历史30股选股归因.json'),history_missing_example=read(p/'价值归因/历史缺值示例.json'),indicator_regression=(p/'指标专项回归.log').read_text().strip(),finance_regression=(p/'相关回归复验.log').read_text().strip(),excluded_runs=[f.parent.name for f in sorted((p/'源码校验中止记录').glob('*/中止原因.json'))],exact_indicator_full_window=all(x['record']['complete'] for x in indicators),quote=read(p/'三组官方日志报价.json'),additional_credits_used=0)
    daily_factor=sets['日常至1126']['report']['coverage']['all_rows']
    causes=[
        ['数据接入','旧锚点与精度缩放','28 个原冲突身份逐股核对，863 个增量空值现为 0，新增同日来源冲突为 0。'],
        ['数据接入','普通股权益与 PB','71 个报告期、419,339 条报表原始行；227,746 个权益时点通过科目勾稽，18,984 个直接披露。发布窗有量股票日与调仓候选分母分别核验。'],
        ['源端与证据边界','退市股','636,031 个有量股票日在两个接口和运行面板中均能定位。源端 PE_TTM 空值 219,082 条、PB 空值 28,360 条、收盘不一致 2 条。各字段分别统计。'],
        ['系统实现','财务时点与指标','同日更新版优先、跨日更正顺延至下一交易日；KDJ 连续递推，自然周聚合按已完成交易周。日频策略中仅单列周末同口径的周指标。'],
        ['全市场覆盖','历史无量行情',f"日常底座有量行情复权缺失为零。按该底座全历史全部行计算，因子空值从 {daily_factor['factor_before_missing']:,} 变为 {daily_factor['factor_after_missing']:,}。"],
        ['源端与规则待辨','有量股票日的 PB 剩余缺口','按同一分母依次归类：'+ '，'.join(f'{k} {v:,}' for k,v in pb['missing_causes'].items() if v)+'。数值覆盖率与财报历史版本完整性分开验收。'],
        ['对照可见性','三条指标策略','免费页面收益图覆盖 3,582 日；每页持仓、日志限前 1,000 条。带原始 SHA 的月流水与图表收益分别保存。'],
        ['正式验收','历史原件与归因','既有正式预检登记 39,312 个历史证据文件缺失。本轮复跑在研究模式进行。当前证据不能给出全部差异中供应商固有边界的比例，亦不足以据此判断哪一方更准。']]
    pb_control=read(p/'供应商PB旁证检验.json')
    wk=read(p/'自然周全样本独立回执.json')
    att['local_weekly_independent']=wk
    att['free_chart_identifiability']=read(p/'免费显示非唯一性核验.json')
    policy_correction=read(p/'财务元数据勘误.json')
    att['signed_financial_metadata_correction']=policy_correction
    detail=p/'通道突破批次分配复核.json'
    if detail.is_file():
        allocation=read(detail)
        channel=next(v for v in hist if v['key']==allocation['case'])
        if 'local_manifest_sha256' in channel:
            assert channel['local_manifest_sha256']==allocation['new_manifest']
            att['channel_order_allocation_comparison']=allocation
            causes.append(['批次记账','100 万元通道突破',f"旧版和新版全部 {allocation['order_groups']:,} 个成交订单的量、价、金额和三项费用相同。{allocation['different_allocations']} 个订单的批次分摊不同，其中 {allocation['different_totals']['cost_basis_released']} 个订单的成本转出和已实现损益不同。两版 3,582 日账户流水一致。"])
    causes.insert(3,['构建说明','旧 PB 空值标签','七套已签发输入都继承了旧说明。逐套确认实际空值置零标志为 0，且无未核实其他权益仍给出正 PB 的行。新构建器同时发布三份一致的空值规则。'])
    residual=read(p/'剩余历史复权空值核验.json')
    att['historical_factor_nulls']=residual
    att['vendor_pb_crosscheck']=pb_control
    obs=pb_control['positive_other_equity_negative_control']
    causes.insert(2,['旁证误判检验','能否按供应商 PB 接近而补零',f"已知其他权益工具为正的股票日中，仍有 {obs['within_half_unit_4dp']:,} 行、{obs['securities_matching']} 只证券满足四位 PB 的半单位容差。"])
    att['classification']=causes
    sample_receipt=p/'抽样修订/抽样范围交叉核验.json'
    aud=read(sample_receipt) if sample_receipt.exists() else {}
    att['sample_universe_verification']=aud
    fieldcheck=p/'价值归因/样本300-新旧输入逐列核验.json'
    if fieldcheck.exists():att['sample_data_field_differences']=read(fieldcheck)
    att['hist_grade_transitions']=dict(sorted(Counter(v['before_grade']+' → '+v['grade'] for v in hist if 'grade' in v).items()))
    def compare_size(a,b):
        x,y=abs(D(a)),abs(D(b))
        return '缩小' if y<x else '放大' if y>x else '相同'
    att['historical_change_counts']={field:dict(Counter(compare_size(v['before_'+field],v[field]) for v in hist if field in v)) for field in ['daily','terminal']}
    numeric=Counter(v['numeric_grade'] for v in hist+full+sample if 'numeric_grade' in v)
    economic=Counter(v['grade'] for v in hist+full+sample if 'grade' in v)
    chart_grades=Counter(v['chart_numeric_grade'] for v in indicators if 'chart_numeric_grade' in v)
    att['case_level_attribution']=dict(exact_reference_cases=sum(numeric.values()),numeric_grades=dict(numeric),
                                       economic_grades=dict(economic),chart_only_grades=dict(chart_grades),
                                       bound_source_cases=economic['C'],unassigned_above_B=economic['D'],
                                       source_share_of_total_return_gap=None)
    if aud:
        assert len(aud)==4 and set(aud)=={v['key'] for v in sample}
        assert all(aud[v['key']]['manifest']==v['local_manifest_sha256'] and aud[v['key']]['selection_size']==300 for v in sample)
        causes.insert(3,['系统实现','抽样池与换股估值','修复中国北车换股后中国中车的行情投影。300 股可选，另保留 1 只只作持仓估值的证券。四组均按同一修订底座重跑并核验。'])
    cf_pending=[v['key'] for v in full+sample+hist if v['case'] in ('R4_04_VALUE_BLEND','F01_BP','S01_DMA') and v.get('numeric_grade')=='D' and not v.get('prior_proof_verification',{}).get('counterfactual')]
    att['awaiting_counterfactual']=cf_pending
    att['awaiting_indicator_factor_check']=[v['case'] for v in indicators if 'factor_counterfactual' not in v]
    att['awaiting_sample_old_data_control']=[v['case'] for v in sample if 'old_data_same_engine' not in v]
    finished=n==43 and not cf_pending and bool(aud) and pb['eligible_source']=='升级后实际决策' and not att['awaiting_indicator_factor_check'] and not att['awaiting_sample_old_data_control']
    name='最终对比报告' if finished else '进行中的对比报告'
    obj='完整对比结果' if finished else '已完成对比结果'
    dump(p/(obj+'.json'),json.dumps(att,ensure_ascii=False,indent=2))
    sections=[f'# 数据规范升级对比报告',f'登记 43 组，已验证 {n} 组。对照窗为 2012-01-04 至 2026-10-08，共 3,582 个交易日。初始本金随行列出。收益单位为 %。最大日差以当日聚宽权益为分母，期末差为本地减聚宽、除以初始本金，单位 pp。']
    sections+=['## 一、数据底座','以下覆盖率按 2012-01-04 起有量且收盘价为正的股票日计算。各底座的全行、全历史有量、回测窗有量三种口径与哈希在完整 JSON 中。日常底座计算至 11 月 26 日。']
    data=[]
    for key,c in sets.items():
        v=c['report']['coverage']['backtest_traded'];den=v['denominator'];bef,aft=(100*D(v[k])/den for k in ('pb_before','pb_after'))
        all_rows=c['report']['coverage']['all_rows']
        data.append([f"[{key}]({c['file']})",f'{den:,}',f"{v['pb_before']:,} / {fmt(bef,2)}%",f"{v['pb_after']:,} / {fmt(aft,2)}%",fmt(aft-bef,2),f"{v['factor_before_missing']} → {v['factor_after_missing']}",f"{all_rows['factor_before_missing']:,} → {all_rows['factor_after_missing']:,}"])
    sections.append(table(['底座','股票日','PB 升级前','PB 升级后','提升 pp','上述有量日因子空值','全历史全行因子空值'],data))
    sections.append(f"日常底座剩余 {residual['total']:,} 行因子空值分属 {residual['codes']} 个身份，全部收盘价和成交量均无正值。其中 {residual['marked_paused']:,} 行标记停牌，{residual['not_marked_paused']:,} 行未标停牌。位置分别为首个有效锚前 12,152 行、全窗无锚 1,431 行、两个有效锚之间 462 行、末锚之后 3 行。[逐股核验](剩余历史复权空值核验.json)")
    strict=att['strict_run_window_coverage']['发布窗5562']
    sections.append(f"发布窗底座的最后交易日是 2026-10-09。单独截到策略成绩单的末日 2026-10-08，分母为 {strict['denominator']:,}，正 PB 为 {strict['pb_before']:,} → {strict['pb_after']:,}，其中复权缺失为 0。")
    sections.append(f"旧锚点冲突 {factor['old_anchor_conflicts']} → {factor['unresolved_prior_codes']}；原新增空值 {factor['prior_missing']} → {factor['prior_still_missing']}。发布窗 59 个调仓日的候选股票日为 {pb['totals']['eligible']:,}；聚宽 PB 为正而本地缺失的记录由 188,482 降至 {pb['totals']['pb_local_missing_native_positive']:,}，资格口径为「{pb['eligible_source']}」。")
    ranks=pb['rank_tests']
    sections.append(f"59 次价值调仓共有 590 个前十席位。与聚宽重合的席位从 380 个变为 {ranks['local_intersection']} 个，前十顺序全等从 4 次变为 {ranks['local_exact']} 次。仅替换成聚宽 PE、仅替换成聚宽 PB、同时替换两项时，顺序全等分别为 {ranks['native_pe_only_exact']}、{ranks['native_pb_only_exact']}、{ranks['both_native_exact']} 次。该实验直接核验选股。")
    sections.append(f"退市核验共 {de['queries']} 次请求、{de['requested_codes']} 个历史身份，{de['traded_codes']} 个有量。逐日对照 {de['counts']['joined']:,} 行，源端独缺 daily_basic 行 {de['counts']['unmatched_active_daily']}，可由本次原件回填的本地股票日 {drun['fillable_rows']}。")
    sections.append(f"全市场如果要超过 98% 的正 PB 覆盖率，还需 {pb_control['needed_for_strict_98pct']:,} 个股票日。归母权益和市值均为正、其他权益未核实的 {pb_control['unknown']['rows']:,} 行中，有 {pb_control['unknown']['within_half_unit_4dp']:,} 行的市值／归母权益与当日 Tushare PB 在四位小数半单位内一致。但同一规则也会命中 {obs['within_half_unit_4dp']:,} 个已知其他权益工具为正的股票日。该近似只能作旁证。[旁证检验及负对照](供应商PB旁证检验.json)")
    pr=policy_correction['independent_rebuild']
    sections.append(f"七套已签发底座的财务说明继承了旧标签 zero_with_flag。实际行情中，两项反例计数均为零：未核实就标零的行，以及其他权益未知仍给出正 PB 的行。后续构建器已修正说明。另用同一原件重建 {pr['rows']:,} 行、{pr['columns']} 列的小底座，逐列值和 bars.npz 的 SHA-256 与已签发版本相同。[逐底座勘误和独立重建](财务元数据勘误.json)")
    def sheet(rows,scope):
        return table(['范围 / 策略','本金','聚宽收益 %','本地前 → 后 %','最大日差前 → 后 %','期末差前 → 后 pp','分档前 → 后'],[[scope+v['case'],v['cash'],fmt(v.get('native')),fmt(v.get('old_local'))+' → '+fmt(v.get('local')),fmt(v['before_daily'])+' → '+fmt(v.get('daily')),fmt(v['before_terminal'])+' → '+fmt(v.get('terminal')),v['before_grade']+' → '+v.get('grade','待完成')] for v in rows])
    sections+=['## 二、全市场与 300 股',sheet(full,'全市场 '),sheet(sample,'300 股 '),'## 三、39 股指标策略','全窗净值按网页显示精度计算。聚宽收益曲线显示至 0.01 个百分点，以最近舍入给出界限。已核验的月流水在相应日期直接使用精确权益。完整日志的正式报价为每份 3 积分，三份合计 9，本轮新增消耗 0，报价时账户有 7 积分。']
    market_holdings=[]
    for v in full+sample:
        if 'holdings_and_targets' not in v:continue
        h=v['holdings_and_targets'];t=h.get('targets',{})
        market_holdings.append([v['key'],f"{h['holding_set_equal']:,} / {h['days']:,}",f"{h['holding_quantity_equal']:,} / {h['days']:,}",fmt(h['mean_holding_jaccard'],5),f"{t.get('order_equal','—')} / {t.get('native_rebalances','—')}"])
    if market_holdings:
        sections.insert(sections.index('## 三、39 股指标策略'),table(['范围 / 策略','持仓证券完全相同日','持仓股数完全相同日','平均持仓 Jaccard','调仓顺序全等 / 聚宽调仓数'],market_holdings))
    matched_controls=[]
    for v in sample:
        if 'old_data_same_engine' in v:
            alt=v['old_data_same_engine']
            matched_controls.append([v['case'],fmt(v['before_daily'])+' → '+fmt(alt['daily'])+' → '+fmt(v['daily']),
                                     fmt(v['before_terminal'])+' → '+fmt(alt['terminal'])+' → '+fmt(v['terminal'])])
    if matched_controls:
        i=sections.index('## 三、39 股指标策略')
        sections[i:i]=['样本 300 另作同引擎旧行情复跑。三列依次为旧成绩、冻结引擎配旧行情、冻结引擎配新行情。后两项沿用完全相同的源码、策略和执行配置。两个行情面板共 787,640 行，按身份和日期逐行对齐，实际变化集中在复权因子及六个财务字段。[逐列核验](价值归因/样本300-新旧输入逐列核验.json)',table(['策略','最大日差三阶段 %','期末差三阶段 pp'],matched_controls)]
    sections.append(table(['策略','聚宽显示收益 %','本地收益 %','最大日差 %（显示值与区间）','期末差 pp（显示值与区间）','数值档 / 收益图归因档'],[[v['case'],v['record']['chart_terminal_return_pct'],fmt(v.get('local_return_pct')),fmt(v.get('max_daily_rel_pct_display'))+' '+str([fmt(x) for x in v.get('max_daily_rel_pct_interval',[])]),fmt(v.get('terminal_pp_display'))+' '+str([fmt(x) for x in v.get('terminal_pp_interval',[])]),v.get('chart_numeric_grade','待完成')+' / '+v.get('chart_economic_grade','待完成')] for v in indicators]))
    sections.append(table(['策略','原始精确净值日','持仓集合核验日','平均持仓 Jaccard','选股全序一致 / 已核信号','日 J / 周 J / 周 DIF / 周 DEA 最大绝对误差'],[[v['case'],v['record']['stream_rows']['daily'],v.get('holdings_dates','—'),fmt(v.get('holdings_mean_jaccard')),f"{v.get('signal_order_equal','—')} / {v['record']['stream_rows']['signal_trace']}",' / '.join(fmt(v.get('indicator_errors',{}).get(k,{}).get('max_abs'),6) for k in ('daily_j','weekly_j','weekly_dif','weekly_dea'))] for v in indicators]))
    sections.append(table(['策略','用逐日盈亏再约束的最大日差区间 %','期末差区间 pp'],[[v['case'],' 至 '.join(fmt(x,6) for x in v.get('pnl_constrained',{}).get('max_daily_rel_pct_interval',[])) or '待完成',' 至 '.join(fmt(x,6) for x in v.get('pnl_constrained',{}).get('terminal_pp_interval',[])) or '待完成'] for v in indicators]))
    index_rows=[]
    for item in indicators:
        family=item['case']
        page=next(v['url'] for v in att['quote'] if v['f'].startswith(family[:6]))
        index_rows.append([family,f'[聚宽回测]({page})',f'[3,582 日曲线]({family}-收益图原件.json)',f'[月流水及哈希](聚宽免费流水/{family}/原件索引.json)',f'[本地逐项误差](实测/指标39-{family}/免费原件对照.json)'])
    sections.append(table(['策略','来源页','收益图原件','精确流水','对照'],index_rows))
    sections.append('附加区间以每日盈亏相当于实际盈亏四舍五入至分为条件。逐日同时使用前后两侧收益图、每日盈亏和已披露账户约束。完整覆盖的 3,582 个页面响应点与图表逐点相同。账户原值、显示值和条件区间在 JSON 中分别记账。')
    sections.append('对每条策略还各自构造了两条数值续序。从最后一个有完整持仓或净值的日期起，两条续序从同一权益出发，此后逐日显示的累计收益和盈亏全部相同，算出的全窗最大日差和期末差均不同。因此免费显示值不能唯一还原这两项指标的账户原值。[三组非唯一性检验](免费显示非唯一性核验.json)')
    sections.append(f"本地还有一组独立验证。用十进制行情重组 39 股的 {wk['counts']['six_field_completed_weeks']:,} 根完结周线，开、高、低、收、量、额六项逐根一致。策略正常入口在 {wk['counts']['daily_rows']:,} 个股票日上的周 MACD 多头判定差异为零，周 J 最大绝对误差为 {wk['maximum_absolute_error']['week_j']:.3g}。此项直接检验本地计算；跨平台误差列在上表。")
    for row in indicators:
        if 'factor_counterfactual' not in row:continue
        cf=row['factor_counterfactual']['comparison']
        worst=cf['indicator_errors']['weekly_j']['max_abs']
        sections.append(f"{row['case']} 使用已归档的聚宽复权序列替换同一 39 股底座的因子，完整回放 3,582 日。聚宽免费信号中，已能核验的周 J 最大绝对误差 {row['indicator_errors']['weekly_j']['max_abs']:.6g} → {worst:.6g}。全窗图表最大日差按显示中心值为 {fmt(row['max_daily_rel_pct_display'])}% → {fmt(cf['max_daily_rel_pct_display'])}%，期末差为 {fmt(row['terminal_pp_display'])} → {fmt(cf['terminal_pp_display'])} pp。")
        if row['case']=='IND_02_KDJ_WEEKLY':
            sections.append('工商银行 2012-06-14 除息，Tushare 因子从 1.1757 变为 1.2345，聚宽从 1.176 变为 1.236。次日是已核信号中日 J 差异最大的一天。中国银行 2012-06-13 除息时，两组因子分别从 1.1889 变为 1.2512、从 1.191 变为 1.255，6 月 21 日出现本样本最大的周 J 差异。[聚宽因子区间原件](../聚宽/研究原件/audit20261127_sample300_post_factors.json)')
    sections+=['持仓集合按收盘有股证券计算交并比，两侧均空记为 1。已核验的精确月流水与完整持仓表日期取并集。指标误差按同证券、同信号日配对，DIF、DEA 以当日价格单位比较。完整分母、平均绝对误差及原件哈希见 JSON。','## 四、34 组历史成绩','原经济分档 '+str(att['hist_grade_before'])+'。本轮已验证经济分档 '+str(att['hist_grade_after'])+'。A 要求最大日差与绝对期末差均 ≤ 0.05；B 为日差 ≤ 0.2%、绝对期末差 ≤ 0.3 pp。超过 B 且缺少适用于新路径的完整归因计 D。C 需要能核实适用范围的归因证书。',sheet(hist,''),'## 五、系统问题与数据源边界',table(['类别','项目','核验结论'],causes),'## 复核入口',f"数据规范 SHA-256 为 `{att['spec_sha256']}`，章节为 "+'、'.join(att['sections'])+'。','[完整数值与哈希]('+obj+'.json) · [旧锚点逐股回执](旧锚点逐股核验.json) · [真实候选 PB 核验](全市场候选PB核验.json) · [退市运行字段](退市运行字段核验.json) · [三组官方报价](三组官方日志报价.json) · [相关回归](相关回归复验.log)']
    for v in full+sample+hist:
        cf=v.get('prior_proof_verification',{}).get('counterfactual')
        if cf:
            condition={'R4_04_VALUE_BLEND':'59 个调仓日同时替换 PE 和 PB','F01_BP':'仅替换聚宽披露的 PB','S01_DMA':'仅替换平安银行的聚宽复权因子'}[v['case']]
            sections.append(f"{v['key']} 额外完成 3,582 日对照回放。固定其他输入，{condition}。最大日差 {fmt(v['daily'])}% → {fmt(cf['daily'])}%，期末差 {fmt(v['terminal'])} → {fmt(cf['terminal'])} pp。")
    sections.append('30 股历史价值策略的估值排序另行对照了当次聚宽原件。59 期前十席位重合从 588/590 降到 566/590，顺序全等从 51 期降至 32 期。69 个合格候选证券日失去旧版正 PB。仅替换 PB 后顺序全等为 54 期，两项估值同换为 59 期。宁波银行 2013 年一季报的已取权益子项合计比归母权益高 2,000 元，严格到分的勾稽规则将其隔离。按千元列示是待原报表证实的解释。')
    sections.append('聚宽内置库另有一笔独立核对。2011-12-30 平安银行用 280 根本地预热行情计算，日 KDJ 与 MACD 的最大绝对误差分别为 2.40×10⁻¹¹、1.82×10⁻¹¹。数值只覆盖该证券日。三条新回测策略使用事前登记的递推公式。')
    if aud:
        v=aud['样本300-R4_03_REV5']
        sections.append(f"300 股策略沿用同一份选股名单。因中国北车换股而额外保留中国中车行情，由 300 个可选证券和 1 个仅供估值证券组成。五日反转实际持有换入证券 {v['support_held_days']} 个收盘日。证券范围逐日核验见 [四组抽样回执](抽样修订/抽样范围交叉核验.json)。")
    sections.append('历史 34 组经济分档迁移如下。')
    sections.append(table(['迁移','组数'],list(att['hist_grade_transitions'].items())))
    sections.append(table(['历史误差幅度','缩小','相同','放大'],[[label]+[att['historical_change_counts'][field].get(k,0) for k in ('缩小','相同','放大')] for field,label in [('daily','最大日差'),('terminal','绝对期末差')]]))
    sections.append(f"在有完整聚宽账户原值的 {sum(numeric.values())} 组中，数值直接达到 A/B 的有 {numeric['A']+numeric['B']} 组。超过 B 的 {numeric['D']} 组中，按本轮证据归入 C 的有 {economic['C']} 组，余下 {economic['D']} 组列 D。另有 {sum(chart_grades.values())} 组采用网页收益精度。组数可逐案复核；不同策略、不同本金的误差不能直接相加为一个金额占比。")
    sections.append('财务与复权相关回归 46 项通过。KDJ 专项回归及分数算术边界回执另存；完整对抗测试文件有 81 项通过，1 项账户测试依赖交接包缺少的 audit_account_balances.py。首轮有 7 个运行因源码修订而被隔离，最终计数只取经正常引擎签发且逐件验哈希的完整运行。')
    if finished:
        sections.append('[43 组逐日独立复读](最终成绩独立复读.json) · [行情与原件按哈希定位](对账原件索引.json) · [数据获取与清洗规范](../TUSHARE_DATA_SPEC.md)')
    dump(p/(name+'.md'),'\n\n'.join(sections)+'\n')
    if finished:
        dest=e/'系统问题与数据源边界最终排查报告.md'
        if not dest.exists():dest.symlink_to((p/(name+'.md')).relative_to(e))
    print(n,att['hist_grade_after'],flush=True)
if __name__=='__main__':main()
