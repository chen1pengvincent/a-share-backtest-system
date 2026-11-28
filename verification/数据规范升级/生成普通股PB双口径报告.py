"""从已签发的七套底座、43 份生产成绩和实际归因回执生成双口径成绩单。"""
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal as D, ROUND_CEILING
import gzip
import hashlib
import json
import os
from pathlib import Path
import numpy as np

from 核对历史归因继承 import business_grade

p = Path(__file__).resolve().parent
v = p/'PB修复'
prior = v/'修复前'
root = p.parents[1]
targets = {'share-transfer-v35-scope30':'99.78','发布窗5562':'98.49','日常至1126':'98.48','样本300':'98.58','指标39':'98.55'}
groups = {'full':'全市场 5,562 股','sample300':'300 股抽样','indicators':'39 股技术指标','histories':'历史 34 组（含季节性 10 股宇宙）'}
names = {'F01_BP':'账面市值比','F02_DEBT':'负债率','F03_REVERSE':'短期反转','F04_VOL':'波动率','F05_TURN':'换手率','S02_BOLL':'布林带','S03_HALLOWEEN':'季节性轮动','S01_DMA':'均线','S04_MOM_ROT':'动量轮动','S05_VALUE':'季度估值','R4_01_CHANNEL55':'通道突破','R4_02_RSI2':'短期 RSI','R4_03_REV5':'五日反转','R4_04_VALUE_BLEND':'PE 与 PB 综合价值','R4_05_DOWNSIDE60':'下行风险','R4_06_VOLUME_EVENT':'成交量事件','R4_07_ROT120_20':'动量轮动','R4_08_RANGE20':'区间波幅','PXVOL10':'价量','IND_01_KDJ_DAILY':'日 KDJ','IND_02_KDJ_WEEKLY':'周 KDJ','IND_03_MACD_KDJ_RESONANCE':'MACD 与 KDJ 共振'}
def read(f): return json.loads(f.read_bytes())
def sha(f):
    with f.open('rb') as stream: return hashlib.file_digest(stream,'sha256').hexdigest()
def atomic(f,s):
    temp=f.with_name(f.name+'.tmp');temp.write_text(s);os.replace(temp,f)
def save(f,obj): atomic(f,json.dumps(obj,ensure_ascii=False,indent=2)+'\n')
def fmt(value,n=4):
    return '—' if value is None else f'{D(str(value)):.{n}f}'
def pct(n,d): return D(100)*n/d
def dist(rows,field): return {k:sum(r[field]==k for r in rows) for k in 'ABCD'}
def tag(f): return {'path':str(f.relative_to(p)),'sha256':sha(f)}
def table(cols,rows):
    return '\n'.join(['| '+' | '.join(cols)+' |','|'+'|'.join(['---']*len(cols))+'|']+
                     ['| '+' | '.join(map(str,row))+' |' for row in rows])
def financial(key): return key.startswith(('F01_BP-','S05_VALUE-')) or 'R4_04_VALUE_BLEND' in key

def audit_settlement_smoke(ops,package):
    """独立核对行情截止日、空日索引、末日成交的可售日及五日逐笔现金。"""
    view=ops['settlement_view']
    view_file=v/view['manifest']['path']
    parent_file=v/ops['data']['path']
    assert sha(view_file)==view['manifest']['sha256']
    assert sha(parent_file)==ops['data']['sha256']==view['parent_manifest_sha256']
    last,next_day=view['last_market_session'],view['next_settlement_session']
    assert last==ops['data_date'] and last<next_day
    market,settlement=parent_file.parent,view_file.parent
    day_proof=read(settlement/'settlement-calendar.json')
    assert read(view_file)['settlement_view']==day_proof
    assert day_proof['next_settlement_session']==next_day and day_proof['last_market_session']==last
    assert day_proof['exchange_response_sha256']==view['exchange_response_sha256']
    assert set(day_proof['exchange_response_sha256'])=={'SSE','SZSE'}
    archive=Path(day_proof['calendar_archive'])
    for exchange,digests in day_proof['exchange_response_sha256'].items():
        sessions={}
        for digest in digests:
            raw=gzip.decompress((archive/'raw'/(digest+'.json.gz')).read_bytes())
            assert hashlib.sha256(raw).hexdigest()==digest
            envelope=json.loads(raw);assert envelope['code']==0
            data=envelope['data']
            for values in data['items']:
                entry=dict(zip(data['fields'],values,strict=True))
                d=date.fromisoformat(entry['cal_date'])
                assert entry['exchange']==exchange and d not in sessions
                sessions[d]=int(entry['is_open'])
        d=date.fromisoformat(last)+timedelta(days=1)
        while d<date.fromisoformat(next_day):
            assert sessions[d]==0
            d+=timedelta(days=1)
        assert sessions[d]==1
    parent,child=read(parent_file)['files_sha256'],read(view_file)['files_sha256']
    assert set(child)==set(parent)|{'settlement-calendar.json'}
    assert all(d==child[k] for k,d in parent.items() if k not in ('meta.json','day_index.npz'))
    for name in ('bars.npz','meta.json','day_index.npz','settlement-calendar.json'):
        assert sha(settlement/name)==child[name]
    previous=read(market/'meta.json')['calendar']
    assert previous[-1]==last and read(settlement/'meta.json')['calendar']==previous+[next_day]
    with np.load(market/'day_index.npz') as old,np.load(settlement/'day_index.npz') as new:
        assert np.array_equal(old['day_rows'],new['day_rows']) and np.array_equal(old['day_ptr'],new['day_ptr'][:-1])
        assert new['day_ptr'][-1]==new['day_ptr'][-2]==len(new['day_rows'])
    audited={}
    for family,case in ops['short_window_runs'].items():
        f=v/case['run']['path']; run=f.parent; m=read(f)
        assert sha(f)==case['run']['sha256'] and Path(m['parameters']['data']).resolve()==settlement.resolve()
        assert m['calendar'][-1]==last and m['parameters']['end']==last and next_day not in m['calendar']
        original=package/'示例策略_18策略对照'/(family+'.json')
        assert sha(original)==case['registered_strategy_sha256']
        expected=read(original);expected['parameters']['last_signal']=last
        local_spec=v/case['local_spec']['path']
        assert read(local_spec)==expected and sha(local_spec)==case['local_spec']['sha256']
        assert Path(m['parameters']['strategy']).resolve()==local_spec.resolve()
        def original_file(alias):
            ref=m['files'][alias]
            path=run/ref['path']
            assert sha(path)==ref['sha256']
            return path
        def records(alias):return [json.loads(line) for line in original_file(alias).read_bytes().splitlines() if line.strip()]
        trades=records('trades');daily=records('daily');events=records('corporate_events')
        assert [row['date'] for row in daily]==m['calendar'] and len(trades)==case['fills']
        assert min(D(row['cash']) for row in daily)==D(case['min_cash'])
        assert all(t['date'] in m['calendar'] and t['side'] in ('buy','sell') for t in trades)
        cash=D(m['initial_cash'])
        for row in daily:
            day=row['date']
            for t in (t for t in trades if t['date']==day):
                cash+=(1 if t['side']=='sell' else -1)*D(t['notional'])-sum(D(fee) for fee in t['fees'].values())
            cash+=sum(D(payment['amount']) for event in events if event['date']==day for payment in event['paid'])
            assert cash==D(row['cash'])>=0,(family,day)
        lots={lot['lot_id']:lot for lot in read(original_file('final_account'))['lots']}
        buys=[t for t in trades if t['date']==last and t['side']=='buy']
        for t in buys:
            lot=lots[t['lot_id']]
            assert lot['security_id']==t['security_id'] and lot['buy_date']==last and lot['sellable_date']==next_day
            assert lot['entry_order_id']==t['order_id'] and lot['quantity']==t['quantity']>0
        audited[family]=dict(fills=len(trades),last_day_buys=len(buys),cash_days_checked=len(daily),
                             terminal_cash=str(cash),min_cash=case['min_cash'])
    assert sum(r['last_day_buys'] for r in audited.values())>0
    return audited
def source_row(previous,r):
    key=r['key']; rerun=financial(key)
    folder=(v if rerun else p)/'实测'/key
    rf=folder/'结果.json';run=folder/'run';result=read(rf);manifest=read(run/'run_manifest.json')
    assert sha(run/'run_manifest.json')==result['manifest']
    if not rerun: assert sha(rf)==r['results_sha256'] and result['manifest']==r['local_manifest_sha256']
    else: assert (folder/'逐日持仓与选股.json').is_file()
    cf=(v if rerun else prior)/'价值归因'/(key+'-归因回执.json')
    ledger=v/'当前运行双账'/(key+'-因子订单核验.json')
    proof=business_grade(previous,run,result,counterfactual=read(cf) if cf.is_file() else None,ledger=read(ledger) if ledger.is_file() else None)
    if cf.is_file(): proof['counterfactual_evidence']=tag(cf);proof['measured_counterfactual']=read(cf)
    if ledger.is_file():
        proof['factor_evidence']=tag(ledger)
        dual=v/'当前运行双账'/(key+'.json');assert sha(dual)==read(ledger)['ledger_sha256']
        proof['ledger_arms']=[{'side':a['arm'],'max_errors':a['max_errors']} for a in read(dual)['arms']]
    signed=(v/'底座' if rerun else prior/'底座')/Path(manifest['parameters']['data']).name
    row={k:r[k] for k in ('key','case','cash','before_grade','before_numeric','before_daily','before_terminal','old_local')}
    hold=read(folder/'逐日持仓与选股.json');assert hold['local_manifest']==result['manifest']
    row.update(repair_before={k:r[k] for k in ('local','daily','terminal','grade','numeric_grade','local_manifest_sha256')},
               family=names.get(r['case'],r['case']),grade=proof['grade'],numeric_grade=result['numeric_grade'],attribution=proof,
               native=result['jq_return_pct'],native_sha256=result['native_sha256'],local=result['local_return_pct'],
               local_manifest_sha256=result['manifest'],days=result['days'],min_cash=result['min_cash'],
               daily=result['metrics']['max_daily_rel_pct'],terminal=result['metrics']['terminal_pp'],
               results_path=str(rf.relative_to(p)),results_sha256=sha(rf),production_rerun=rerun,
               signed_input=tag(signed/'manifest.json'),holdings_and_targets=hold)
    return row

def indicator(r):
    key='指标39-'+r['case'];folder=p/'实测'/key;rf=folder/'结果.json';res=read(rf)
    file=v/(r['case']+'-披露及临界点.json');ev=read(file)
    assert r['local_manifest_sha256']==res['manifest']==ev['production']==sha(folder/'run/run_manifest.json')
    cf_result=read(p/'实测'/('价值归因-'+key)/'结果.json')
    assert D(ev['min_cash'])==min(D(res['min_cash']),D(cf_result['min_cash']))>=0
    assert read(folder/'run/summary-run.json')['run_complete']
    cert=prior/'价值归因'/(r['case']+'-因子回执.json'); cf=read(cert); comp=cf['comparison']
    assert cf['counterfactual_manifest']==ev['counterfactual'] and r['counterfactual_receipt_sha256']==sha(cert)
    assert ev['native_index_sha256']==sha(p/'聚宽免费流水'/r['case']/'原件索引.json')
    disclosed=ev['proof_on_disclosed_scope'] and ev['all_disclosed_dates']==ev['source_switched_quantity_equal']>0 and ev['observed_signals']==ev['source_switched_signals_equal']>0 and ev['changed_membership_dates']>0
    valid=r['counterfactual_upper_bound_grade'] in ('A','B') or disclosed
    g=r['chart_numeric_grade']; direct=g in ('A','B')
    grade=g if direct else ('C' if valid else 'D')
    proof=dict(rule='数值' if direct else ('C-3' if valid else 'D'),scope='仅换复权因子；全窗网页显示及已披露精确持仓与选股',
               residual_daily=comp['max_daily_rel_pct_display'],residual_terminal=comp['terminal_pp_display'],
               residual_grade=r['counterfactual_upper_bound_grade'],max_daily_interval=comp['pnl_constrained']['max_daily_rel_pct_interval'],
               terminal_interval=comp['pnl_constrained']['terminal_pp_interval'],disclosed_evidence=tag(file),counterfactual_evidence=tag(cert),observations=ev,
               reason=f"换源后持仓数量 {ev['source_switched_quantity_equal']}/{ev['all_disclosed_dates']} 日、选股顺序 {ev['source_switched_signals_equal']}/{ev['observed_signals']} 次一致；{ev['changed_membership_dates']} 次调仓改变入选集合")
    return dict(r,key=key,cash=100000,family=names[r['case']],before_grade=None,grade=grade,numeric_grade=g,attribution=proof,
                repair_before=dict(grade=r['chart_economic_grade'],numeric_grade=g),days=3582,min_cash=res['min_cash'],native=r['jq_display_return_pct'],
                local=r['local_return_pct'],daily=r['max_daily_rel_pct_display'],terminal=r['terminal_pp_display'],results_path=str(rf.relative_to(p)),
                results_sha256=sha(rf),production_rerun=False,signed_input=tag(prior/'底座/指标39/manifest.json'))

def write_report(out):
    coverage=out['pb_repair']; allrows=[r for k in groups for r in out[k]]
    adjusted=out['pb_denominators']['bases']
    candidate=out['pb_denominators']['candidate']['totals']
    test=out['engineering_acceptance']['pytest']
    ops=out['engineering_acceptance']['daily_update_results']
    settlement=ops['settlement_view']; smoke=out['engineering_acceptance']['settlement_smoke']
    lines=['# 普通股 PB 修复与 43 组回测双口径对比','',
           '比较窗口为 2012-01-04 至 2026-10-08，共 3,582 个交易日。误差以聚宽为参考，日差分母为当日聚宽权益，期末差为本地收益减聚宽收益。收益与最大日差单位为 %，期末差单位为百分点。','',
           '## 验收结果','',table(['范围','组数','表面数值 A/B/C/D','表面 A+B 占比','业务 A/B/C/D','业务合格率'],
           [[label,len(rs),'/'.join(map(str,dist(rs,'numeric_grade').values())),fmt(pct(sum(r['numeric_grade'] in ('A','B') for r in rs),len(rs)),2)+'%','/'.join(map(str,dist(rs,'grade').values())),fmt(pct(sum(r['grade']!='D' for r in rs),len(rs)),2)+'%'] for label,rs in [('全部',allrows)]+[(label,out[k]) for k,label in groups.items()]]),'',
           '上一轮普通股 PB 修复重跑了 7 个生产案例和 7 个单源对照，沿用其余 36 个生产成绩。本次工程收官沿用全部 43 个已签发生产运行。40 组取得全窗聚宽逐日权益原值，3 组指标策略使用免费页全窗显示曲线和已披露的精确记录。新增聚宽积分消耗为 0。','',
           '## 七套底座的有量股票日正 PB 覆盖率','',
           '第一种分母取 2012-01-04 至各底座末日，成交量、收盘价均为正的登记成员股票日。第二种分母从中剔除已知归母权益或普通股权益非正的股票日，按归母优先去重。权益未知的股票日保留在分母。两种口径均以有效正 PB 股票日为分子。表中剔除数和调整后分母取修复后底座，修复前调整率使用修复前当时可核实的权益。原指定目标对应第一种分母。','',
           table(['底座','有量分母','修复前有效行','修复后有效行','修复前 %','修复后 %','增量 pp','原指定目标 %','归母非正日','另有普通股非正日','调整后分母','正净资产有量日修复前 %','正净资产有量日修复后 %'],[
              [k,f"{a['denominator']:,}",f"{a['previous']:,}",f"{a['current']:,}",fmt(pct(a['previous'],a['denominator'])),fmt(pct(a['current'],a['denominator'])),fmt(pct(a['current']-a['previous'],a['denominator'])),targets.get(k,'—'),
               f"{adjusted[k]['after']['nonpositive_parent']:,}",f"{adjusted[k]['after']['nonpositive_common_only']:,}",
               f"{adjusted[k]['after']['adjusted_denominator']:,}",fmt(adjusted[k]['before']['adjusted_coverage_pct']),fmt(adjusted[k]['after']['adjusted_coverage_pct'])] for k,a in coverage.items()]),'',
           '全市场共剔除 88,910 个已知归母或普通股权益非正的股票日。两个 30 股底座各剔除 000927.SZ 的 682 日后均达到 100%。季节性 10 股仍有 2,907 个其他权益工具金额待核的股票日。指标 39 股的调整分母也保留这 2,907 日。','',
           '季度调仓候选取全市场 R4_04 的 59 次签发决策，在检验 PE、PB 正值之前确定股票资格。聚宽 PB 为正的子集另按双方同日正值统计。','',
           table(['季度候选口径','分子','分母','本地正 PB 覆盖率 %'],[
               [label,f"{candidate[n]:,}",f"{candidate[d]:,}",fmt(pct(candidate[n],candidate[d]))]
               for label,n,d in [('全部调仓候选','positive_pb','all_traded'),('剔除已知权益非正后的调仓候选','positive_pb','adjusted_denominator'),('聚宽 PB 为正的调仓候选','both_positive','native_positive')]]),'',
           '全局索引纳入 8 块发行人证据的 1,302 个版本。证据层级为交接包签发的事实记录、报表精度及原 PDF 摘要。宁波银行 2013 年一季报在原件索引的可见日为 2013-04-24，归母权益 23,378,044,000 元。2013-07-01 的 PB 已恢复。同报告期后续空值只能继承同归母权益且没有明示冲突的已核实证据。','',
           '屏蔽已知其他权益工具合计后跑全部 24,453 个正额版本，正式规则误判为零。裸用整数股本变动条件会误收 985 个版本；另有 2 个有工具的版本能通过一元残差。正式索引纳入期末与公告日股本交叉检验和 71 季每股净资产旁证。在四条件外仅凭每股净资产和期末股数会误收 29 个版本。','',
           '两个 30 股底座剩余 682 个缺口全部来自 000927.SZ 归母权益非正。即使把其余未知工具全部视作零，该分母下正 PB 上限仍为 99.3474%。四条原始规则一律放行、仍按既定版本顺序回放时，发布窗为 98.1044%。进一步允许在冲突版本中择优、承接已被替代的同归母权益旧证据，得到故意放宽的数学上界。发布窗为 98.2970%，日常为 98.2924%，300 股为 98.5740%，39 股为 97.9872%，均低于指定目标。发布窗达到 98.40% 还需确认 53,044 个有效股票日，达到 98.49% 还需 64,875 个。按每个缺失报告版本覆盖的股票日从多到少排列，即使每个新增版本均能证实正 PB，两项目标也至少需要 451 和 571 个当时可见的报告版本。清单列有证券、报告期、披露日与影响行数。','',
           '## 双口径成绩','',
           'A 要求最大日差 ≤ 0.05% 且绝对期末差 ≤ 0.05pp；B 的两道门槛为 0.20% 与 0.30pp。生产现金最低值必须非负。C-1 核验新旧账户等价，C-2 根据原证书和误差改善继承，C-3 依据实测单源反事实、逐单双账或披露日对照。证书继承和双账自洽均分别标示，跨平台同源残差只有实测后才列数值。业务档依次列初次登记、上次发布、本次；指标策略从上次发布开始。','']
    for k,label in groups.items():
        lines+=['### '+label,'']
        rows=[]
        for r in sorted(out[k],key=lambda x:(x['case'],x['cash'])):
            a=r['attribution']; ev=a.get('equivalence',{})
            detail=a['reason']
            if a.get('factor_orders'):
                f=a['factor_orders']; detail=f"复权换源后 {f['native_factor_equal']}/{f['signals']} 次信号一致；双端逐单记账"
            elif a['rule']=='C-1': detail=f"{ev['days']:,} 日逐日等价，{ev['orders_after']:,} 单成交及费用一致"
            elif a['rule']=='C-3' and a.get('measured_counterfactual'):detail='聚宽估值替换 '+', '.join(a['measured_counterfactual']['intervention'].get('changed_fields') or a['measured_counterfactual']['intervention']['fields'])
            residual=fmt(a['residual_daily'])+' / '+fmt(a['residual_terminal'])+' · '+a['residual_grade'] if a['residual_daily'] is not None else a['residual_grade']
            if a.get('factor_orders'):
                local=next(x['max_errors'] for x in a['ledger_arms'] if x['side']=='本地严格账本')
                source=next(x['max_errors'] for x in a['ledger_arms'] if x['side']=='聚宽原件')
                residual='双账通过；本地总权益 '+fmt(local['本地逐日总权益'],2)+' 元、聚宽现金 '+format(D(source['收盘现金']),'.2E')+' 元'
            elif a['rule']=='C-1':
                residual='账户三项最大 '+format(max(D(n) for n in ev['maximum_yuan'].values()),'f')+' 元；差异订单 '+str(ev['different_orders'])
            rows.append([r['family']+' · '+r['case'],fmt(D(r['cash'])/10000,0),fmt(r['native']),fmt(r['local']),fmt(r['daily']),fmt(r['terminal']),r['numeric_grade'],residual,' → '.join(x for x in (r['before_grade'],r['repair_before']['grade'],r['grade']) if x),a['rule']+' · '+detail])
        lines+=[table(['策略家族与登记号','本金 万元','聚宽收益','本地收益','最大日差','期末差','数值档','同口径日差 / 期末差 · 结果','业务档','依据'],rows),'']
        if k=='indicators':
            lines+=[table(['策略','生产持仓数量相同 / 披露日','生产选股顺序相同 / 披露次数','换源后持仓与排名','生产最大日差区间 %','生产期末差区间 pp'], [
                     [r['case'],f"{r['holdings_equal_quantities']}/{r['holdings_dates']}",f"{r['signal_order_equal']}/{r['signal_dates']}",
                     f"{r['attribution']['observations']['source_switched_quantity_equal']}/{r['holdings_dates']} 日、{r['attribution']['observations']['source_switched_signals_equal']}/{r['signal_dates']} 次",
                     ' ～ '.join(fmt(x,5) for x in r['pnl_constrained']['max_daily_rel_pct_interval']),
                     ' ～ '.join(fmt(x,5) for x in r['pnl_constrained']['terminal_pp_interval'])] for r in out[k]]),'',
                     '三组全窗聚宽收益和误差均按免费网页显示精度列示。持仓和买卖信号的吻合限于实际披露日期；JSON 同时提供逐日盈亏约束区间、两端误差、指标误差和首次改变选股的交易日。','']
            lines+=[table(['策略','披露评分样本','评分最大绝对差','日 J 最大绝对差','周 J 最大绝对差','周 DIF / DEA 最大绝对差'],
                    [[r['case'],r['score_errors']['n'],format(r['score_errors']['max_abs'],'.6g'),
                      format(r['indicator_errors']['daily_j']['max_abs'],'.6g'),format(r['indicator_errors']['weekly_j']['max_abs'],'.6g'),
                      ' / '.join(format(r['indicator_errors'][k]['max_abs'],'.6g') for k in ('weekly_dif','weekly_dea'))] for r in out[k]]),'']
    lines+=['## 七个价值案例的修复效果','',table(['案例','初次登记期末差','修复前最大日差','修复后最大日差','修复前期末差','修复后期末差','单源对照最大日差','单源对照期末差','单源档'],
           [[r['key'],fmt(r['before_terminal']),fmt(r['repair_before']['daily']),fmt(r['daily']),fmt(r['repair_before']['terminal']),fmt(r['terminal']),fmt(r['attribution']['measured_counterfactual']['daily']),fmt(r['attribution']['measured_counterfactual']['terminal']),r['attribution']['measured_counterfactual']['counterfactual_grade']] for r in allrows if r['production_rerun']]),'','## 证据与剩余边界','',
           '全市场、抽样、分档和单字段替换均绑定运行及原件 SHA-256。旧版报告、底座和被替换流水保存在 PB修复/修复前。其余 36 组使用已签发的生产结果和原输入快照；逐列对比记录新旧底座确实发生变化的财务列。','',
           '反事实估值替换仅用于定位误差。生产使用时点可见的普通股权益并扣除已知其他权益工具。技术策略双账分别按各自成交、公司行为、现金和估值规则重建。差异归因以相应运行、披露范围和控制样本为限。','',
           '[完整机器结果](完整对比结果.json) · [底座逐列与缺因](七套底座分母及输入差异.json) · [负控反例](索引/权益负控.json) · [原条件回放](原提议覆盖率上界.json) · [宽松数学上界](四规则宽松数学上界.json) · [按缺口排序的财报补证清单](剩余财报补证清单.json) · [精确回测窗](精确回测窗覆盖.json) · [全市场调仓候选](全市场候选PB核验.json) · [逐案独立复读](最终成绩独立复读.json)']
    lines[-1:-1]=[f"工程收官沿用全部 43 组已签发运行，只复读原件。全仓 pytest 通过 {test['passed']} 项，跳过 {test['skipped']} 项，失败 {test['failed']} 项，收集或运行错误 {test['errors']} 项。财务和指标专项 {test['finance33']} 项及分档反例 {test['grading17']} 项均纳入 pytest。分档反例还通过了独立入口复验。原始日志位于 PB修复/全仓回归.log。",'',
                   f"{ops['verification_scope']}。新增面板 {ops['panel']['new_rows']:,} 行，其中有量行 {ops['panel']['traded_rows']:,}。逐列验证 {ops['panel']['verified_prefix_rows']:,} 个历史行；{ops['known_positive_controls']:,} 条正额权益工具遮蔽负控误收 {ops['false_positives']} 条。11 月 26 日签发基准的可选正式预检状态为 {ops['portable_formal_preflight']['status']}，{ops['portable_formal_preflight']['blocking_units']:,} 个证据单位阻断正式运行。",'',
                   f"三个独立短窗研究样例共成交 {sum(s['fills'] for s in smoke.values())} 笔。行情末日 {settlement['last_market_session']} 的 {sum(s['last_day_buys'] for s in smoke.values())} 笔买入均绑定下一开市日 {settlement['next_settlement_session']} 作为可售日。该结算日的行情行数为零，净值序列截止于行情末日。按成交、费用和实际发放的股息逐日重建了三个账户的现金。",'',
                   '[正净资产有量日及候选分母回执](正净资产有量日PB覆盖率.json)','']
    lines[-1:-1]=['《Tushare 数据获取与清洗使用规范》SHA-256 为 `'+out['spec_sha256']+'`。章节包括 '+'、'.join(out['sections'])+'。','']
    a=out['pb_candidate_check']
    n=out['history_value_rank']['counts']
    lines[-1:-1]=[
        table(['排查项','已核实结果'],[
            ['旧因子锚点','28 个旧冲突和 863 个新增空值均清零。有量行缺失为 0。日常底座全历史另有 14,048 个无正收盘、无正成交量的空值。'],
            ['退市 daily_basic','两接口和运行面板匹配 636,031 个有量股票日。源端 PE_TTM 缺 219,082 行、PB 缺 28,360 行，两接口收盘价有 2 行差异。缺乏新增可确定回填的行情行。'],
            ['全市场正 PB 净增加', '新增 125,057 个正 PB 股票日，其中 109,667 个采用股本跨日条件与同日每股净资产交叉勾稽，3,738 个来自发行人补证。另有 1,159 个原正值因期末股本冲突转为待核，净增 123,898 个。'],
            ['全市场价值候选',f"同一调仓资格内，聚宽 PB 为正而本地为空由最初 188,482 行、上次 4,768 行变为 {a['totals']['pb_local_missing_native_positive']:,} 行；修复后分母 {a['totals']['eligible']:,}。"],
            ['全市场价值排序',f"59 次调仓中，本地原排序完全一致 {a['rank_tests']['local_exact']} 次。仅换聚宽 PB 后为 {a['rank_tests']['native_pb_only_exact']} 次，仅换 PE 后为 {a['rank_tests']['native_pe_only_exact']} 次，两者同换为 {a['rank_tests']['both_native_exact']} 次。"],
            ['30 股价值排名',f"59 次季度调仓中，本地排序完全一致 {n['new_order_equal']} 次，聚宽估值代入后完全一致 {n['native_order_equal']} 次。"],
            ['字段依赖','43 份已签发策略逐案核对。6 个案例读取变动的财务列，S05_VALUE 仅读季度 PE，按要求另行复跑。其余 36 个案例的行情输入列与生产底座逐列相同。'],
            ['正 PB 剩余缺口', '发布窗依互斥顺序归类为 '+ '、'.join(k+' '+f'{n:,}' for k,n in coverage['发布窗5562']['missing_causes'].items() if n)+'。'],
            ['负控与可重复性','24,453 个正额报表负控全部通过。独立重建余额索引、时间线和负控文件逐字节相同。'],
            ['发行人版本', '1,302 条入索引。600021.SH 的 2018 年报与 2019 年一季报同日披露，当日使用较新报告期。其余 1,301 条发行人版本可在生效时间线逐条复核。']]),'']
    atomic(v/'最终对比报告.md','\n'.join(lines)+'\n')

def main():
    last=read(prior/'完整对比结果.json');reg=read(p.parent/'34组及新增实测.json')
    cov=read(v/'七套底座分母及输入差异.json')
    package=root/'股票系统交接包-v3.1.1'
    spec=package/'docs/TUSHARE_DATA_SPEC.md'
    assert sha(spec)==sha(v/'TUSHARE_DATA_SPEC.md')==sha(p.parent/'TUSHARE_DATA_SPEC.md')
    adjusted=read(v/'正净资产有量日PB覆盖率.json')
    assert adjusted['prior_coverage_sha256']==sha(v/'七套底座分母及输入差异.json')
    assert adjusted['prior_candidate_sha256']==sha(v/'全市场候选PB核验.json')
    assert adjusted['bases'].keys()==cov.keys()
    for name,pair in adjusted['bases'].items():
        for stage,column,manifest_key in [('before','previous','old_manifest'),('after','current','new_manifest')]:
            data=pair[stage]
            assert data['manifest_sha256']==cov[name][manifest_key]
            assert data['positive_pb']==cov[name][column] and data['all_traded']==cov[name]['denominator']
    log=v/'全仓回归.log'
    last_line=log.read_text().rstrip().splitlines()[-1]
    assert last_line.startswith('PYTEST_RESULT '),'全仓测试日志需包含实际运行的 PYTEST_RESULT 汇总'
    test=json.loads(last_line.removeprefix('PYTEST_RESULT '))
    assert test['failed']==test['errors']==test['command_exit']==test['standalone_exit']==0
    assert test['standalone_grading_passed']==test['grading17']
    assert test['finance33']==33 and test['grading17']==17 and test['finance_in_pytest'] and test['grading_in_pytest']
    assert test['spec_sha256']==sha(spec) and test['passed']>=test['finance33']
    checks=read(v/'分档反例核验.json')
    assert len(checks)==test['grading17'] and all(value is True for value in checks.values())
    operations=('docs/DAILY_OPERATIONS.md','source/scripts/update_daily_precision.py',
                'source/scripts/collect_release_increment.py','source/scripts/stage_release_increment.py',
                'source/scripts/extend_release_runtime.py','source/scripts/build_precision_runtime.py',
                'source/scripts/precision_equity.py','source/scripts/prepare_settlement_view.py')
    acceptance=dict(pytest=test,test_log=tag(log),pre_close_fingerprints=tag(v/'工程收官前/指纹.json'),
                    daily_operations_sha256={name:sha(package/name) for name in operations},
                    index_rebuild=tag(v/'工程收官基准索引重建.json'),daily_update=tag(v/'日常增量工程验收.json'),
                    backtests_rerun_for_close=0)
    signed_scripts={name:digest for name,digest in acceptance['daily_operations_sha256'].items() if name.startswith('source/scripts/')}
    assert signed_scripts==test['operations_sha256_start']==test['operations_sha256_end']
    rebuild=read(v/'工程收官基准索引重建.json')
    for name,digest in rebuild['non_incremental_script_sha256'].items():
        assert acceptance['daily_operations_sha256']['source/scripts/'+name]==digest
    for name,digest in rebuild['exact_files'].items():
        assert sha(v/'索引'/name)==digest
    ops=read(v/'日常增量工程验收.json')
    assert {'source/'+name:digest for name,digest in ops['daily_source_sha256'].items()}==signed_scripts
    assert acceptance['daily_operations_sha256']['docs/DAILY_OPERATIONS.md']==ops['manual_sha256']
    assert ops['official_seed']==cov['日常至1126']['new_manifest'] and ops['false_positives']==ops['jq_credits']==0
    for evidence in (ops['release'],ops['data'],ops['portable_formal_preflight']['receipt']):
        assert sha(v/evidence['path'])==evidence['sha256']
    acceptance['daily_update_results']=ops
    acceptance['settlement_smoke']=audit_settlement_smoke(ops,package)
    out={k:last[k] for k in ('registered_runs','finished','graded_window','pre_upgrade_score_sha256','factor_receipt_sha256','factor_index_sha256','factor_matrix_sha256','delisted','delisted_runtime','old_factor_check','historical_factor_nulls','free_chart_identifiability','additional_credits_used','official_library','local_weekly_independent','kdj_oracle')}
    out.update(schema='普通股PB双口径-v1',date='2026-11-28',sections=[line[3:] for line in spec.read_text().splitlines() if line.startswith('## ')],spec_sha256=sha(spec),previous_release=tag(prior/'完整对比结果.json'),
               pb_repair=cov,pb_targets=targets,pb_denominators=adjusted,engineering_acceptance=acceptance,
               coverage={k:read(v/'底座'/k/'precision-report.json') for k in cov},
               old_factor_check=read(v/'旧锚点逐股核验.json'),historical_factor_nulls=read(v/'剩余历史复权空值核验.json'),balance_index=read(v/'索引/balance_index.json'),negative_controls=read(v/'索引/权益负控.json'),raw_four_rule_replay=read(v/'原提议覆盖率上界.json'),pb_possible_upper=read(v/'四规则宽松数学上界.json'),
               strict_run_window_coverage=read(v/'精确回测窗覆盖.json'),signed_financial_metadata_correction=read(v/'财务元数据勘误.json'),
               vendor_pb_crosscheck=read(v/'供应商PB旁证检验.json'),pb_candidate_check=read(v/'全市场候选PB核验.json'),
               history_value_rank=read(v/'价值归因/历史30股选股归因.json'),history_missing_example=read(v/'价值归因/历史缺值示例.json'))
    for oldgroup,group in [('historical','histories'),('full_market','full'),('sample300','sample300')]:
        regs={r['key'].replace(':','-') if group=='histories' else ('全市场' if group=='full' else '样本300')+'-'+r['case']:r for r in reg[oldgroup]}
        out[group]=[source_row(regs[row['key']],row) for row in last[group]]
    out['indicators']=[indicator(r) for r in last['indicators']]
    rows=[r for group in groups for r in out[group]]
    assert len({r['key'] for r in rows})==43 and sum(r['production_rerun'] for r in rows)==7
    assert all(r['days']==3582 and D(r['min_cash'])>=0 for r in rows)
    out['pb_target_tests']={}
    for name,target in targets.items():
        c=cov[name];wanted=int((D(target)*c['denominator']/100).to_integral_value(rounding=ROUND_CEILING))
        out['pb_target_tests'][name]=dict(target_pct=target,actual_pct=str(pct(c['current'],c['denominator'])),
                                            minimum_positive_rows=wanted,shortfall_rows=max(0,wanted-c['current']),met=c['current']>=wanted)
    out['summary']={'business':dist(rows,'grade'),'numeric':dist(rows,'numeric_grade'),'previous_release':dict(Counter(r['repair_before']['grade'] for r in rows)),'surface_AB_pct':str(pct(sum(r['numeric_grade'] in ('A','B') for r in rows),43)),'business_pass_pct':str(pct(sum(r['grade']!='D' for r in rows),43)),'production_reruns':7,'retained_productions':36,'counterfactual_reruns':7,'rules':dict(Counter(r['attribution']['rule'] for r in rows))}
    out['receipts']={name:tag(v/name) for name in ('七套底座分母及输入差异.json','精确回测窗覆盖.json','财务元数据勘误.json','供应商PB旁证检验.json','全市场候选PB核验.json','价值归因/历史30股选股归因.json','价值归因/历史缺值示例.json','原提议覆盖率上界.json','四规则宽松数学上界.json','四规则外BPS检验.json','索引/权益负控.json','每股净资产鉴别力.json','权益索引独立重建.json','发行人补丁时点复核.json','发行人核实版本清单.json','发行人补丁冲突检查.json','分档反例核验.json','正PB增减逐类回执.json','单源底座逐列核验.json','43组实际字段依赖.json','36组沿用生产独立复核.json','剩余财报补证清单.json','独立期末股本替换检验.json','旧锚点逐股核验.json','剩余历史复权空值核验.json')}
    for name in ('正净资产有量日PB覆盖率.json','全仓回归.log','工程收官前/指纹.json','工程收官基准索引重建.json','日常增量工程验收.json'):
        out['receipts'][name]=tag(v/name)
    save(v/'完整对比结果.json',out);write_report(out)
    print(json.dumps(out['summary'],ensure_ascii=False),flush=True)
if __name__=='__main__':main()
