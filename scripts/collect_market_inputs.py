"""Portable raw-market acquisition using the existing retained-body collector.

bootstrap: dated calendars and current/historical listing candidates.
market: daily inputs and per-security events within an explicit calendar.
export: verify the archive and materialize original bytes for the SQLite builder.
No command changes a published dataset or grants historical membership evidence.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import gzip
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data import API_FIELDS
from lqw.security import Keychain
from audit_tushare_contracts import CredentialReference
from collect_research_fields import Collector, identity
from enrich_research_dataset import Archive

LIMITS = dict(trade_cal=6000, stock_basic=6000, daily=6000, adj_factor=6000,
              daily_basic=6000, stk_limit=5800, suspend_d=5000, stock_st=1000,
              dividend=2000, namechange=1000, index_daily=6000)
DAY_APIS = ('daily', 'adj_factor', 'daily_basic', 'stk_limit', 'suspend_d', 'stock_st')


def contracts(schemas):
    result = dict(API_FIELDS)
    for path in schemas.glob('*.schema.json'):
        if path.name.startswith('._'):
            continue
        result[path.name.split('.')[0]] = ','.join(json.loads(path.read_text())['fields'])
    return result


def request(api, params, fields):
    return dict(api=api, params=params, limit=LIMITS[api], fields=fields[api])


def bootstrap_plan(start, end, fields):
    plan = []
    for market in ('SSE', 'SZSE'):
        for year in range(start.year, end.year + 1):
            first, last = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
            plan.append(request('trade_cal', dict(exchange=market,
                start_date=first.strftime('%Y%m%d'), end_date=last.strftime('%Y%m%d')), fields))
        for status in ('L', 'D', 'P', 'G', 'UN'):
            plan.append(request('stock_basic', dict(exchange=market, list_status=status), fields))
    return plan


def bootstrap_values(root, start, end):
    archive = Archive(root)
    calendars = {'SSE': {}, 'SZSE': {}}
    for _, rows, _ in archive.observations('trade_cal'):
        for row in rows:
            on = date.fromisoformat(str(row['cal_date']))
            if start <= on <= end:
                prior = calendars[row['exchange']].setdefault(on.isoformat(), int(row['is_open']))
                if prior != int(row['is_open']):
                    raise ValueError('交易日历出现冲突')
    expected = (end - start).days + 1
    if calendars['SSE'] != calendars['SZSE'] or len(calendars['SSE']) != expected:
        raise ValueError('所选日期缺少完整且一致的沪深日历')
    codes = set()
    for _, rows, _ in archive.observations('stock_basic'):
        for row in rows:
            # Provider exchange tables also contain B shares; select A-share
            # address prefixes here, without claiming this is membership proof.
            code = row['ts_code']
            if code.startswith(('60', '68', '00', '30')) and code.endswith(('.SH', '.SZ')):
                codes.add(code)
    return [on for on, opened in sorted(calendars['SSE'].items()) if opened], sorted(codes)


def market_plan(calendar, codes, fields, *, selected_codes=None, families=None):
    families = families or [*DAY_APIS, 'dividend', 'namechange']
    selected = sorted(set(selected_codes or codes))
    if not selected or set(selected) - set(codes):
        raise ValueError('股票代码不在本次取得的候选表中；历史换码请先更新明确地址映射')
    plan = []
    for api in families:
        if api in DAY_APIS:
            for day in calendar:
                for code in selected if selected_codes else [None]:
                    params = {'trade_date': day.replace('-', '')}
                    if code:
                        params['ts_code'] = code
                    plan.append(request(api, params, fields))
        elif api in ('dividend', 'namechange'):
            plan.extend(request(api, {'ts_code': code}, fields) for code in selected)
        else:
            raise ValueError('尚未定义此接口的完整分区方式: ' + api)
    return plan


def collect(plan, fields, output, workspace, *, interval, workers, retry_failed, plan_only):
    output.mkdir(parents=True, exist_ok=True)
    target = output / 'plan.json'
    if target.exists() and json.loads(target.read_text()) != plan:
        raise ValueError('取数范围变化，请使用新的输出目录')
    target.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + '\n')
    if plan_only:
        return dict(plan_only=True, requests=len(plan))
    collector = Collector(Keychain(CredentialReference(workspace)).get(), fields, output,
                          retry_failed=retry_failed, interval=interval)
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(collector.collect, plan):
            results.append(result)
            with (output / 'progress.jsonl').open('a') as stream:
                stream.write(json.dumps(result) + '\n')
            if len(results) % 20 == 0 or not result['complete']:
                print(json.dumps({'done':len(results), 'total':len(plan), 'last':result['status']}), flush=True)
    summary = dict(requests=len(plan), complete=sum(v['complete'] for v in results),
                   statuses=dict(Counter(v['status'] for v in results)), results=results)
    (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    return {k:v for k,v in summary.items() if k != 'results'}


def export(archive_root, output):
    archive = Archive(archive_root)
    output.mkdir(parents=True, exist_ok=False)
    entries = []
    for api in sorted({v['api'] for v in archive.plan}):
        for req, _, digest in archive.observations(api):
            # The existing SQLite reader consumes original complete requests.
            # A paginated archive is valid for research enrichment, but must be
            # recollected in smaller code/date partitions for this reader.
            result = archive.results[identity(req)]
            if result.get('pages'):
                raise ValueError('基础转换需非截断分区；请用 --codes 或较短区间重取此接口: ' + api)
            receipt_path = archive.root / 'receipts' / (identity(req) + '.json')
            receipt = json.loads(receipt_path.read_text())
            body = next(v for v in receipt['bodies'] if v['sha256'] == digest)
            raw = gzip.decompress((archive.root / body['file']).read_bytes())
            original = output / (digest + '.json')
            original.write_bytes(raw)
            entries.append(dict(id=identity(req), api=api, params=req['params'],
                body_path=str(original.resolve()), body_sha256=digest,
                receipt_path=str(receipt_path.resolve()), receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
                accepted=True, at_limit=False, wire_has_more=False,
                row_count=receipt['result']['row_count'], captured_at=receipt['retrieved_at'],
                availability_disposition='complete_original_latest_series'))
    (output / 'source-index.json').write_text(json.dumps(entries, ensure_ascii=False, indent=2) + '\n')
    return dict(sources=len(entries), output=str(output / 'source-index.json'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for name in ('bootstrap', 'market'):
        p = sub.add_parser(name)
        p.add_argument('--start', required=True, type=date.fromisoformat)
        p.add_argument('--end', required=True, type=date.fromisoformat)
        p.add_argument('--workspace', required=True, type=Path)
        p.add_argument('--out', required=True, type=Path)
        p.add_argument('--schemas', type=Path, default=ROOT/'config/data-schemas')
        p.add_argument('--workers', type=int, choices=range(1,5), default=2)
        p.add_argument('--interval', type=float, default=1.3 if name=='bootstrap' else .35)
        p.add_argument('--retry-failed', action='store_true')
        p.add_argument('--plan-only', action='store_true')
        if name == 'market':
            p.add_argument('--bootstrap', required=True, type=Path)
            p.add_argument('--codes', nargs='+')
            p.add_argument('--families', nargs='+', choices=[*DAY_APIS,'dividend','namechange'])
    p = sub.add_parser('export')
    p.add_argument('--archive', type=Path, required=True); p.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'export':
        report = export(args.archive, args.out)
    else:
        if args.start > args.end or not .25 <= args.interval <= 60:
            raise ValueError('日期或请求间隔不合法')
        fields = contracts(args.schemas)
        if args.action == 'bootstrap':
            if args.interval < 1.3:
                raise ValueError('股票列表按每分钟50次限速，请使用至少1.3秒间隔')
            plan = bootstrap_plan(args.start, args.end, fields)
        else:
            calendar, codes = bootstrap_values(args.bootstrap, args.start, args.end)
            plan = market_plan(calendar, codes, fields, selected_codes=args.codes, families=args.families)
        report = collect(plan, fields, args.out, args.workspace, interval=args.interval,
                         workers=args.workers, retry_failed=args.retry_failed, plan_only=args.plan_only)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return int(not report.get('plan_only') and report.get('requests',0) != report.get('complete',0)) * 2


if __name__ == '__main__':
    raise SystemExit(main())
