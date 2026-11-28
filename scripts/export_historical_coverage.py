"""Export the actual immutable qualification database without inventing eligibility."""
import argparse
from collections import Counter,defaultdict
from pathlib import Path
import csv
import json
import sqlite3

from lqw.data import canonical
from lqw.historical_data import check_version,sha_file

LABELS={
 'ambiguous_suspension_dates':'停复牌含义待核日数','benchmark_conflict_dates':'基准冲突日数',
 'benchmark_dates':'已有基准日数','benchmark_missing':'缺基准日数','boundary_conflict':'身份边界冲突',
 'calendar_known':'日历已取得','cross_source_amount_withheld_dates':'成交额差异暂禁用日数',
 'cross_source_checked_dates':'两渠道已比较日数','cross_source_conflict_dates':'两渠道价格或量冲突日数',
 'cross_source_missing_dates':'两渠道未核对日数','cross_source_observed_dates':'已有补充来源日数',
 'daily_expected_dates_observed':'应有交易日内已有行情日数','daily_missing_unexplained':'无价原因待核日数',
 'daily_received_dates':'已有行情日数','dense_conflict_dates':'同源或跨码字段差异日数',
 'dividend_originals_obtained':'已有相关分红原件','dividend_request_covered':'分红请求覆盖整段',
 'duplicate_event_dates':'重复事件记录日数','expected_sessions':'已知日历应有交易日数',
 'factor_missing':'缺因子日数','factor_received_dates':'已有因子日数','full_day_suspension_dates':'有全天停牌记录日数',
 'invalid_price_dates':'价格字段不合格日数','invalid_volume_dates':'成交量字段不合格日数',
 'limit_missing':'缺涨跌停日数','limit_received_dates':'已有涨跌停日数',
 'name_originals_obtained':'已有相关更名原件','name_request_covered':'更名请求覆盖整段',
 'possible_relisting_continuity_unresolved':'重新上市身份延续待核','price_suspension_conflicts':'有价与停牌冲突日数',
 'refresh_conflict_dates':'刷新改写冲突日数','risk_originals_obtained':'已有相关风险状态原件',
 'risk_request_covered':'风险状态请求覆盖整段','suspension_originals_obtained':'已有相关停复牌原件',
 'suspension_request_covered':'停复牌请求覆盖整段'}


def rows(path):
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        for row in db.execute('SELECT payload FROM facts ORDER BY provider_code,year'):
            yield json.loads(row[0])


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--version',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--compare',type=Path)
    args=parser.parse_args();version=check_version(args.version);out=args.output
    out.mkdir(parents=True,exist_ok=False)
    database=args.version/version['database']['path'];summary=defaultdict(Counter);keys=set();all_keys=set();total=0
    columns=None
    with (out/'逐证券年度资料资格.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=None
        for fact in rows(database):
            if writer is None:
                columns=sorted(fact['metrics'])
                writer=csv.writer(stream);writer.writerow(['供应商代码','候选稳定身份','年份','用途','区间起点','区间终点_不含',*[LABELS[k] for k in columns]])
            writer.writerow([fact['provider_code'],fact['security_id'],fact['year'],{'warmup':'预热','evaluation':'评价'}.get(fact['purpose'],fact['purpose']),fact['start'],fact['end_exclusive'],
                             *['未知' if fact['metrics'][k] is None else '是' if fact['metrics'][k] is True else '否' if fact['metrics'][k] is False else fact['metrics'][k] for k in columns]])
            key=(fact['provider_code'],fact['year']);keys.add(key);all_keys.add((fact['provider_code'],fact['security_id'],fact['year'],fact['start'],fact['end_exclusive']))
            current=summary[fact['year']];current['candidate_year_records']+=1;total+=1
            current['calendar_unknown_candidates']+=not fact['metrics']['calendar_known']
            for name,value in fact['metrics'].items():
                if value is not None:current[name]+=value
    with sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True) as db:
        with (out/'历史候选范围.csv').open('w',encoding='utf-8-sig',newline='') as stream:
            writer=csv.writer(stream);writer.writerow(['供应商代码','候选稳定身份','当前名称_仅辨认','市场','上市日期来源值','退市日期来源值',
                                                     '保守采集起点','保守采集终点_不含','历史查询代码','范围状态','仍待核实'])
            for (payload,) in db.execute('SELECT payload FROM securities ORDER BY provider_code'):
                row=json.loads(payload);raw=row['original_provider_record'];interval=row['conservative_collection_interval']
                writer.writerow([row['provider_code'],row['security_id'],raw['name'],row['venue'],raw.get('list_date'),raw.get('delist_date'),
                                 interval['start'],interval['end'],';'.join(row['historical_provider_addresses']),row['scope_status'],
                                 json.dumps(row.get('unresolved',[])+row.get('unresolved_identity_relations',[]),ensure_ascii=False)])
        conflicts=[dict(zip(('provider_code','api','day','reason','source_ids'),row))
                   for row in db.execute('SELECT provider_code,api,day,reason,source_ids FROM conflicts ORDER BY provider_code,day,api')]
    (out/'source-conflicts.json').write_bytes(canonical(conflicts))
    with (out/'逐年覆盖汇总.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['年份','候选代码年度区间数','日历分母未知区间数',*[LABELS[k]+'_已知值合计' for k in columns]])
        for year,values in sorted(summary.items()):
            writer.writerow([year,values['candidate_year_records'],values['calendar_unknown_candidates'],*[values[k] for k in columns]])
    result={'data_version_id':version['id'],'database_sha256':version['database']['sha256'],'candidate_year_records':total,
            'years':[{'year':year,**dict(values)} for year,values in sorted(summary.items())],
            'unknown_calendar_denominators_preserved':True,'full_historical_universe_certified':False,'account_qualification_granted':False}
    if args.compare:
        old_manifest=json.loads((args.compare/'manifest.json').read_bytes())
        old_database=args.compare/old_manifest['database']['path']
        if sha_file(old_database)!=old_manifest['database']['sha256']:raise ValueError('COMPARISON_VERSION_CHANGED')
        before=defaultdict(Counter);oldkeys=set()
        for fact in rows(old_database):
            oldkeys.add((fact['provider_code'],fact['security_id'],fact['year'],fact['start'],fact['end_exclusive']))
            for name,value in fact['metrics'].items():
                if value is not None:before[fact['year']][name]+=value
        result['comparison']={'previous_diagnostic_version_id':old_manifest['id'],'exact_intervals_retained':oldkeys==all_keys,
            'old_intervals_removed':len(oldkeys-all_keys),'new_intervals_added':len(all_keys-oldkeys),
            'year_changes':[{'year':year,'changes':{key:summary[year].get(key,0)-before[year].get(key,0)
               for key in ('daily_missing_unexplained','factor_missing','limit_missing','price_suspension_conflicts',
                           'name_request_covered','dividend_request_covered','cross_source_checked_dates','cross_source_conflict_dates')}}
                for year in sorted(summary)]}
    (out/'summary.json').write_bytes(canonical(result))
    print(json.dumps({'version_id':version['id'],'candidate_year_records':total,'output':str(out)}))


if __name__=='__main__':main()
