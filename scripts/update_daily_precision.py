"""从签发的 11 月 26 日基准连续更新沪深日常面板，完成核验后切换 current。"""
import argparse
from datetime import date, datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

import numpy as np

from build_precision_runtime import build, index_balances, index_factors, read
from collect_release_increment import save
from enrich_research_dataset import Archive, request_id
from extend_release_runtime import build as extend
from lqw.data_integrity import sha256

SCRIPTS = Path(__file__).resolve().parent
PACKAGE = SCRIPTS.parents[1]
RECORDS = Path(os.environ.get('ASHARE_RECORDS_DIR', str(PACKAGE.parent / '核验记录/数据规范升级')))
ISSUER = Path(os.environ.get('ASHARE_ISSUER_DIR', str(PACKAGE / 'data/market-repaired-20261120/share-transfer-v35-scope30')))


def cutoff(meta):
    return date.fromisoformat(meta.get('increment', {}).get('end', meta['calendar'][-1]))


def latest_end(*,close_hour=22):
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    return now.date() if now.hour >= close_hour else now.date() - timedelta(days=1)


def checked_seed(records, issuer=None):
    issuer = issuer or ISSUER
    seed = records / 'PB修复/底座/日常至1126'
    if not seed.is_dir() or not (issuer / 'meta.json').is_file():
        raise FileNotFoundError(
            f'未找到签发基准底座（{seed}）或发行人证据目录（{issuer}）。'
            '请通过 --records / --issuer（或环境变量 ASHARE_RECORDS_DIR / ASHARE_ISSUER_DIR）指定路径，'
            '或先按 docs/TUSHARE_DATA_SPEC.md 从零建立历史数据底座。'
        )
    verified = read(records / '最终成绩独立复读.json')
    if sha256(records / '完整对比结果.json') != verified['report_json_sha256'] or verified['verified'] != 43:
        raise ValueError('签发日常底座的报告和独立复读不一致')
    signed = read(records / '完整对比结果.json')['pb_repair']['日常至1126']['new_manifest']
    if sha256(seed / 'manifest.json') != signed:
        raise ValueError('签发基准身份不符')
    manifest = read(seed / 'manifest.json')
    report = read(seed / 'precision-report.json')
    idx = records / '索引'
    balance_index = read(idx / 'balance_index.json')
    expected = {
        seed/'precision-report.json': manifest['files_sha256']['precision-report.json'],
        idx/'factor_index.json': report['factor_index'], idx/'balance_index.json': report['balance_index'],
        records/'退市股回填事实.json': report['shares'],
        records/'balance/summary.json': balance_index['summary_sha256'],
        records/'PB修复/每股净资产原件/summary.json': balance_index['bps_archive_sha256'],
        idx/'权益负控.json': balance_index['negative_controls_sha256'],
        issuer/'meta.json': balance_index['issuer_supplements']['meta_sha256'],
        records/'factors/summary.json': read(records/'完整对比结果.json')['factor_receipt_sha256'],
    }
    if any(sha256(path) != digest for path, digest in expected.items()):
        raise ValueError('基准报表、BPS、因子或负控证据摘要不符')
    controls = read(idx / '权益负控.json')
    if controls['known_positive'] != 24453 or controls['accepted_false_positives']:
        raise ValueError('基准权益遮蔽负控未闭合')
    return seed


def active(work, seed):
    current = work / 'current'
    if not current.is_symlink():
        if current.exists():
            raise ValueError('current 应为本入口管理的符号链接')
        return seed, []
    release = current.resolve(strict=True)
    if release.parent != work/'releases':
        raise ValueError('current 未指向本工作目录的版本')
    receipt = read(release / 'receipt.json')
    data = release / 'data'
    if receipt['seed_manifest'] != sha256(seed/'manifest.json') or receipt['data_manifest'] != sha256(data/'manifest.json'):
        raise ValueError('日常版本与登记的签发基准或面板不符')
    roots = []
    for entry in receipt['archives']:
        root = work/'archives'/entry['name']
        if root.parent != work/'archives' or summaries(root) != entry:
            raise ValueError('历史增量原件登记变化')
        roots.append(root)
    return data, roots


def summaries(root):
    ledger=next(root/name for name in ('normalized-factor-halts','normalized-factor-overlap','normalized-complete')
                if (root/name/'manifest.json').is_file())
    manifest=read(ledger/'manifest.json')
    checks=ledger/'archive-sha256.json'
    if sha256(checks)!=manifest['files']['archive-sha256.json']:
        raise ValueError('增量原件索引摘要不符')
    for name,digest in read(checks).items():
        if Path(name).is_absolute() or '..' in Path(name).parts or sha256(root/name)!=digest:
            raise ValueError('增量原件内容变化 '+name)
    return dict(name=root.name,ledger=sha256(ledger/'manifest.json'),raw_index=sha256(checks),
                sections={name:[sha256(root/name/f) for f in ('summary.json','plan.json')]
                          for name in ('calendar','market','financial')})


def calendar_sessions(root, start, end):
    days = {}
    for _, rows, _ in Archive(root/'calendar').observations('trade_cal'):
        for row in rows:
            by_day = days.setdefault(row['exchange'], {})
            by_day[date.fromisoformat(row['cal_date'])] = int(row['is_open'])
    expected = {start + timedelta(days=i) for i in range((end-start).days+1)}
    if set(days.get('SSE', {})) != expected or days.get('SSE') != days.get('SZSE'):
        raise ValueError('沪深交易日历未完整覆盖更新区间')
    return [day.isoformat() for day in sorted(expected) if days['SSE'][day]]


def verify_plans(root, start, end, sessions):
    days = {s.replace('-', '') for s in sessions}
    market = Archive(root/'market')
    for api in ('daily','daily_basic','adj_factor'):
        if {r['params']['trade_date'] for r in market.plan if r['api']==api} != days:
            raise ValueError('行情分区不全 '+api)
    archive = Archive(root/'financial')
    first, last = start.strftime('%Y%m%d'), end.strftime('%Y%m%d')
    periods = {f'{y}{q}' for y in range(2009,end.year+1) for q in ('0331','0630','0930','1231')
               if f'{y}{q}' <= last}
    for api in ('balancesheet_vip','fina_indicator_vip','income_vip'):
        params = [r['params'] for r in archive.plan if r['api']==api]
        if {r['period'] for r in params} != periods or len(params) != len(periods):
            raise ValueError('财务分区不全 '+api)
        if any(set(r)!=(set(['period']) if api=='fina_indicator_vip' else {'period','report_type'}) or
               (api!='fina_indicator_vip' and r.get('report_type')!='1') for r in params):
            raise ValueError('财务季度采集条件不符 '+api)
    if read(root/'financial/visible-window.json')!={'start_date':first,'end_date':last}:
        raise ValueError('本地财务生效窗口不符')

def verify_roster(old, market):
    meta=read(old/'meta.json')
    with np.load(old/'bars.npz') as panel:
        prior_sids=panel['sid'][panel['date']==len(meta['calendar'])-1]
    previous={meta['securities'][int(sid)]['code'] for sid in prior_sids}
    received=set()
    for _,rows,_ in Archive(market).observations('stock_basic'):
        received.update(row['ts_code'] for row in rows)
    missing=previous-received
    if missing:
        raise ValueError('本次全状态名册未覆盖上期末登记证券 '+str(sorted(missing)[:10]))

def verify_financial_pages(root,seed_archive):
    seed=Archive(seed_archive)
    baseline={req['params']['period'] for req in seed.plan if seed.results[request_id(req)]['rows']>0}
    actual=Archive(root/'financial')
    for request in actual.plan:
        result=actual.results.get(request_id(request),{})
        if not result.get('complete') or (request['params']['period'] in baseline and not result['rows']):
            raise ValueError('已知有效财务季度缺少完整响应 '+str(request['params']))


def verify_data(old, new, sessions):
    before, after = (read(path/'meta.json') for path in (old,new))
    if before['calendar'] + sessions != after['calendar']:
        raise ValueError('输出日历不连续')
    inc = after['increment']
    if not inc['added_rows'] or inc['counts'].get('listed_without_bar_or_halt',0):
        raise ValueError('存在无日线且无停牌证据的在册证券，须核查原件')
    manifest = read(new/'manifest.json')
    for name in ('bars.npz','meta.json','precision-report.json','financial-valuation.json','day_index.npz','corporate.json'):
        if sha256(new/name) != manifest['files_sha256'][name]:
            raise ValueError('日常版本输出摘要不符 '+name)
    with np.load(old/'bars.npz') as a, np.load(new/'bars.npz') as b:
        dates = b['date']
        prior = dates < len(before['calendar'])
        # extend_release_runtime has already checked the unchanged historical prefix of every column.
        # The precision overlay can change a subset; check all columns again against yesterday's signed data.
        if set(a.files) != set(b.files):
            raise ValueError('行情字段集合发生变化')
        for field in a.files:
            if not np.array_equal(a[field],b[field][prior],equal_nan=True):
                raise ValueError('已签发历史行发生变化 '+field)
        traded = (b['volume']>0) & (b['close']>0) & ~prior
        factor, basic = b['adj_factor'][traded], b['daily_basic_observed'][traded]
        if len(set(dates[traded])) != len(sessions) or not np.all(np.isfinite(factor)&(factor>0)) or not np.all(basic==1):
            raise ValueError('有量行情未覆盖所有新增交易日，或日估值、正复权因子缺失')
        for name in ('total_share','total_mv'):
            values=b[name][traded]
            if not np.all(np.isfinite(values)&(values>0)):
                raise ValueError('新有量行情的总股本或总市值缺失 '+name)
        return {'sessions':len(sessions), 'new_rows':int((~prior).sum()), 'traded_rows':int(traded.sum()),
                'verified_prefix_rows':int(prior.sum()), 'verified_columns':len(a.files)}


def run(args):
    work=args.work.resolve()
    records=args.records.resolve() if getattr(args,'records',None) else RECORDS
    issuer=args.issuer.resolve() if getattr(args,'issuer',None) else ISSUER
    seed=checked_seed(records, issuer)
    old, previous_roots=active(work,seed)
    end=args.end or latest_end()
    start=cutoff(read(old/'meta.json'))+timedelta(days=1)
    if end>latest_end(close_hour=15):
        raise ValueError('请选择上海时间已收盘日期')
    print(json.dumps(dict(base=str(old),start=str(start),end=str(end),work=str(work)),ensure_ascii=False),flush=True)
    if end<start or args.plan:return
    root=work/'archives'/f'{start}_{end}'
    release=work/'releases'/root.name
    if args.refresh_incomplete and (release.exists() or root.exists()):
        attempts=work/'attempts'
        attempts.mkdir(exist_ok=True)
        preserved=Path(tempfile.mkdtemp(prefix=root.name+'.',dir=attempts))
        for path in (release,root):
            if path.exists():
                path.rename(preserved/path.parent.name)
        print('已保留未发布尝试',preserved,flush=True)
    subprocess.run([sys.executable,str(SCRIPTS/'collect_release_increment.py'),'--base',str(old),
                    '--end',str(end),'--out',str(root.parent),'--precision-financials'],check=True)
    sessions=calendar_sessions(root,start,end)
    if not sessions:
        print('交易所日历确认该区间全部休市；下次更新从原截止点继续。')
        return
    verify_plans(root,start,end,sessions)
    verify_roster(old,root/'market')
    verify_financial_pages(root,records/'balance')
    release.mkdir(parents=True,exist_ok=True)
    raw=release/'quoted'
    extend(old,root,raw)
    roots=[*previous_roots,root]
    idx=release/'index'
    idx.mkdir(exist_ok=True)
    prior_index=old.parent/'index' if previous_roots else records/'索引'
    if sha256(prior_index/'factor_index.json')!=read(old/'precision-report.json')['factor_index']:
        raise ValueError('上期四位因子索引不属于所选基准')
    index_factors(None,read(raw/'meta.json'),idx,increment_roots=[root],seed_index=prior_index)
    index_balances(records/'balance',idx,raw,issuer,records/'PB修复/每股净资产原件',increment_roots=roots)
    data=release/'data'
    if not data.exists():
        build(raw,idx,data,share_facts=records/'退市股回填事实.json')
    report=read(data/'precision-report.json')
    if (report['parent']!=sha256(raw/'manifest.json') or report['factor_index']!=sha256(idx/'factor_index.json')
            or report['balance_index']!=sha256(idx/'balance_index.json') or report['shares']!=sha256(records/'退市股回填事实.json')):
        raise ValueError('精度面板绑定的输入已变化，请保留失败版本并在独立工作目录复核')
    audit=verify_data(old,data,sessions)
    receipt=dict(seed_manifest=sha256(seed/'manifest.json'),parent_manifest=sha256(old/'manifest.json'),
                 data_manifest=sha256(data/'manifest.json'),archives=[summaries(r) for r in roots],
                 coverage=audit,negative_controls=read(idx/'权益负控.json'))
    save(release/'receipt.json',receipt)
    temp=work/'.current-next'
    temp.unlink(missing_ok=True)
    temp.symlink_to(release.relative_to(work))
    os.replace(temp,work/'current')
    print(json.dumps(dict(data=str(work/'current/data'),**audit),ensure_ascii=False))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--end',type=date.fromisoformat,help='截至日期 YYYY-MM-DD，默认最近的日终可采集日')
    parser.add_argument('--work',type=Path,default=PACKAGE.parent/'核验记录/日常增量',help='独立的原件、运行面板和版本目录')
    parser.add_argument('--records',type=Path,default=RECORDS,help='签发基准核验记录目录（亦可用环境变量 ASHARE_RECORDS_DIR 指定）')
    parser.add_argument('--issuer',type=Path,default=ISSUER,help='发行人补充证据目录（亦可用环境变量 ASHARE_ISSUER_DIR 指定）')
    parser.add_argument('--plan',action='store_true',help='只读检查签发基准、显示窗口，不联网')
    parser.add_argument('--refresh-incomplete',action='store_true',help='保留同窗口未发布尝试并重新获取原件')
    args=parser.parse_args()
    if args.plan:
        run(args)
        return
    args.work.mkdir(parents=True,exist_ok=True)
    with (args.work/'.update.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run(args)


if __name__=='__main__':
    main()
