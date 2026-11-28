"""Preregistered sequential market collection; no returns or qualification here."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path

from lqw.data import canonical
from lqw.multiyear_provider import atomic, digest, now, PROGRAMME, request_tushare, collect_akshare, status
from lqw.security import Keychain
from scripts.sample_real_boundaries import ReadOnlyCredentialReference

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE / 'evidence/multiyear-research-20261011'


def primary_requests():
    for exchange in ('SSE', 'SZSE'):
        for start, end in (('20101101', '20171231'), ('20180101', '20261011')):
            yield {'api': 'trade_cal', 'params': {'exchange': exchange, 'start_date': start, 'end_date': end}, 'limit': 6000}
    for api, code, start, limit in (
        ('daily', '000001.SZ', '20101101', 6000),
        ('adj_factor', '000001.SZ', '20101101', 6000),
        ('stk_limit', '000001.SZ', '20120101', 5800),
        ('suspend_d', '000001.SZ', '20101101', 5000),
        ('stock_st', '000001.SZ', '20120101', 1000),
        ('index_daily', '000300.SH', '20101101', 6000),
    ):
        yield {'api': api, 'params': {'ts_code': code, 'start_date': start, 'end_date': '20261009'}, 'limit': limit}


def universe_requests():
    # Separate status/exchange partitions prevent a 6000-row current survivor
    # table from being mistaken for a complete historical universe.
    for exchange in ('SSE', 'SZSE', 'BSE'):
        for state in ('L', 'D', 'P', 'G', 'UN'):
            yield {'api': 'stock_basic', 'params': {'exchange': exchange, 'list_status': state}, 'limit': 6000}
    yield {'api': 'bse_mapping', 'params': {}, 'limit': 1000}


def purpose_requests():
    registration = json.loads((ROOT/'purpose-samples-v2.json').read_bytes())
    scope = json.loads((ROOT/'review/purpose-sample-listing-intervals-v1.json').read_bytes())
    if digest(canonical(registration)) != scope['registration']['sha256']:
        raise ValueError('PURPOSE_REGISTRATION_CHANGED')
    for security in scope['securities']:
        if security['security_id'] == 'CN_A_SZ_SDB_1991':
            continue  # This exact scope already has frozen primary records.
        for alias in security['aliases']:
            start=max('2010-11-01',alias['start'])
            end=min('2026-10-09',(date.fromisoformat(alias['end'])-timedelta(days=1)).isoformat() if alias['end'] else '2026-10-09')
            for api,limit in (('daily',6000),('adj_factor',6000),('stk_limit',5800),('suspend_d',5000),('stock_st',1000)):
                first=max(start,'2012-01-01') if api in {'stk_limit','stock_st'} else start
                yield {'api':api,'params':{'ts_code':alias['code'],'start_date':first.replace('-',''),'end_date':end.replace('-','')},'limit':limit}
            for api in ('namechange','dividend'):
                yield {'api':api,'params':{'ts_code':alias['code']},'limit':1000}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=['pingan-primary', 'pingan-secondary', 'universe-primary', 'universe-secondary', 'purpose-primary'])
    args = parser.parse_args()
    programme = json.loads((ROOT / 'programme-v1.json').read_bytes())
    if digest(canonical(programme)) != PROGRAMME:
        raise ValueError('PROGRAMME_CHANGED')
    before = status()
    report = {'phase': args.phase, 'started_at': now(), 'programme_sha256': PROGRAMME,
              'before': before, 'receipts': [], 'qualification': 'not_granted'}
    if args.phase in {'pingan-primary', 'universe-primary', 'purpose-primary'}:
        universe = args.phase == 'universe-primary'
        purpose = args.phase == 'purpose-primary'
        requests = list(purpose_requests() if purpose else universe_requests() if universe else primary_requests())
        atomic(ROOT / ('collection-' + args.phase + '-plan.json'), canonical({'requests': requests, 'programme_sha256': PROGRAMME}))
        token = Keychain(ReadOnlyCredentialReference()).get()
        for request in requests:
            if status()['tushare']['new_attempts'] >= 200:
                report['pause_reason']='registered_soft_checkpoint_200_requests'
                break
            result = request_tushare(token, request, ROOT / ('purpose/primary' if purpose else 'universe/primary' if universe else 'primary'))
            item = {'request': request, 'id': result['id'], 'status': result['status'],
                    'rows': result.get('result', {}).get('row_count'), 'at_limit': result.get('result', {}).get('at_limit')}
            report['receipts'].append(item)
            atomic(ROOT / ('collection-' + args.phase + '-progress.json'), canonical(report))
            print(json.dumps(item, ensure_ascii=False), flush=True)
            if result['status'] in {'credential_invalid', 'rate_limited', 'network_error', 'network_timeout', 'service_unavailable'}:
                break
    elif args.phase == 'universe-secondary':
        requests = [('stock_info_sh_delist', {'symbol':'全部'}), ('stock_info_sz_delist', {'symbol':'终止上市公司'}),
                    ('stock_info_sh_name_code', {'symbol':'主板A股'}), ('stock_info_sh_name_code', {'symbol':'科创板'}),
                    ('stock_info_bj_name_code', {})]
        atomic(ROOT / 'collection-universe-secondary-plan.json', canonical({'requests':requests,'programme_sha256':PROGRAMME}))
        for function, params in requests:
            result = collect_akshare(function, params, ROOT/'universe/secondary')
            item = {'function':function,'params':params,'id':result['id'],'status':result['status'],
                    'rows':len(result.get('rows',[])),'http_receipts':len(result['http_receipts']),'error':result.get('error')}
            report['receipts'].append(item)
            atomic(ROOT/'collection-universe-secondary-progress.json',canonical(report))
            print(json.dumps(item,ensure_ascii=False),flush=True)
            if any(p['stops'] for p in status().values()):
                break
    else:
        function, params = 'stock_zh_a_hist', {'symbol': '000001', 'period': 'daily', 'start_date': '20101101', 'end_date': '20261009', 'adjust': ''}
        result = collect_akshare(function, params, ROOT / 'secondary')
        item = {'function': function, 'id': result['id'], 'status': result['status'], 'rows': len(result.get('rows', [])),
                'http_receipts': len(result['http_receipts']), 'error': result.get('error')}
        report['receipts'].append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)
    report.update(finished_at=now(), after=status())
    atomic(ROOT / ('collection-' + args.phase + '-' + digest(canonical(report)) + '.json'), canonical(report))
    print(json.dumps({'phase': args.phase, 'after': report['after']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
