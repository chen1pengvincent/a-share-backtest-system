"""Versioned historical scope and data admission, separate from account approval.

Provider addresses, retrospective candidate membership, and effective identities
are deliberately different facts. A missing row never changes the denominator.
The immutable database is replayed from original receipts, not coverage totals.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import hashlib
import json
import math
import shutil
import sqlite3
import tempfile
from zoneinfo import ZoneInfo

from .contracts import ResearchBlocked, iso_date
from .data import canonical
from .multiyear_provider import digest, validate_tushare

VERSION = 'lqw-historical-data-version-v1'
CONTRACT = 'lqw-historical-data-admission-v1'
RAW_START = '2010-11-01'
ORIGIN = date.fromisoformat(RAW_START).toordinal()
CATEGORIES = ('calendar', 'prices', 'volume_units', 'benchmark', 'identity',
              'suspensions', 'risk_state', 'price_limits', 'corporate_actions', 'cross_source')
BUILD_IMPLEMENTATION_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
# Exact frozen inputs preserve the three native-v9 scopes and its predeclared
# minimum-commission comparison. An edited or stripped new package has a new id.
LEGACY_MANIFESTS = frozenset({
    '84deb5053238c03ca03a516681ba816bca16243bd6825c2dce288ace97b1567c',
    '350b4971f91053abb129d7f58a287ed5019236637c356ea85895387d93d77182',
    '46132a7e5ddb62c854f25a8d53799267fcb837f5fa1a55bb1e4dda84be3f3520',
    'fde11fee49cb4acb7f489b4b1f290fcd27b8c8361cdd43e8ed3332f3a6cd2b7e',
    '31baa29e997fc09e8a02e9811c7eeeab2c1866fd8fc59c1adbf17088f683fe05',
})


def sha_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_ref(root, ref):
    root = Path(root).resolve()
    path = (root / ref['path']).resolve()
    if not path.is_relative_to(root) or path.is_symlink() or sha_file(path) != ref['sha256']:
        raise ResearchBlocked('historical_source_hash', '历史资料原件路径或校验值不一致。')
    return path


def bit(day):
    day = str(day)
    if len(day) == 8:
        day = day[:4] + '-' + day[4:6] + '-' + day[6:]
    offset = date.fromisoformat(day).toordinal() - ORIGIN
    return 0 if offset < 0 else 1 << offset


def mask(left, right):
    lo = max(0, date.fromisoformat(left).toordinal() - ORIGIN)
    hi = max(0, date.fromisoformat(right).toordinal() - ORIGIN)
    return ((1 << hi) - 1) ^ ((1 << lo) - 1) if hi > lo else 0


def compact(day):
    return day.replace('-', '')


def window_covered(ranges, left, right):
    """Inclusive source request bounds, half-open consumer interval."""
    cursor = date.fromisoformat(left)
    end = date.fromisoformat(right)
    for a, b in sorted(ranges):
        a = date.fromisoformat(a[:4] + '-' + a[4:6] + '-' + a[6:])
        b = date.fromisoformat(b[:4] + '-' + b[4:6] + '-' + b[6:])
        if b < cursor:
            continue
        if a > cursor:
            return False
        if b >= end - timedelta(days=1):
            return True
        cursor = b + timedelta(days=1)
    return False


def _valid_number(value, minimum=0, strictly=False):
    try:
        number = float(value)
        return not isinstance(value, bool) and math.isfinite(number) and (number > minimum if strictly else number >= minimum)
    except (TypeError, ValueError, OverflowError):
        return False


def _valid_cent_price(value):
    if not _valid_number(value,strictly=True):return False
    amount=Decimal(str(value))
    return amount*100 == (amount*100).to_integral_value()


def _valid_share_volume(value):
    if not _valid_number(value,strictly=True):return False
    shares=Decimal(str(value))*100
    return shares == shares.to_integral_value()


def category_records(fact):
    """Stable machine-readable semantics; structural checks do not certify time."""
    m = fact['metrics']
    common = {'provider_code': fact['provider_code'], 'security_id': fact['security_id'],
              'year': fact['year'], 'start': fact['start'], 'end_exclusive': fact['end_exclusive'],
              'original_publication_time_verified': False, 'account_qualified': False}
    values = {
        'calendar': (m['calendar_known'], m['calendar_known'], ['coverage_audit'],
                     [] if m['calendar_known'] else ['exchange_calendar_missing_denominator_unknown']),
        'prices': (m['daily_received_dates'] > 0,
            m['calendar_known'] and not m['daily_missing_unexplained'] and not m['price_suspension_conflicts'] and not m['invalid_price_dates'] and not m['dense_conflict_dates'],
            ['raw_price_inspection'],
            [name for name, count in [('missing_prices', m['daily_missing_unexplained']),
                ('price_suspension_conflict',m['price_suspension_conflicts']),('invalid_price_fields',m['invalid_price_dates']),
                ('dense_source_conflict',m['dense_conflict_dates'])] if count is None or count > 0]),
        'volume_units': (m['daily_received_dates'] > 0, not m['invalid_volume_dates'] and m['daily_received_dates'] > 0,
            ['received_volume_inspection'], ['turnover_amount_not_cross_verified']),
        'benchmark': (m['benchmark_dates'] > 0, m['calendar_known'] and m['benchmark_missing'] == 0 and not m['benchmark_conflict_dates'],
            ['received_index_inspection'], (['benchmark_conflicts'] if m['benchmark_conflict_dates'] else []) + ['full_bundle_cross_source_validation_required']),
        'identity': (True, False, ['retrospective_candidate_audit'],
            ['daily_membership_and_identity_history_not_fully_certified'] + (['boundary_conflict'] if m['boundary_conflict'] else []) +
            (['possible_relisting_continuity_unresolved'] if m.get('possible_relisting_continuity_unresolved') else [])),
        'suspensions': (m['suspension_originals_obtained'], False, ['source_state_inspection'],
            ([] if m['suspension_request_covered'] else ['suspension_request_span_incomplete']) +
            (['price_suspension_conflict'] if m['price_suspension_conflicts'] else []) + ['daily_state_semantics_require_bundle_validation']),
        'risk_state': (m['risk_originals_obtained'], False, ['source_state_inspection'],
            ([] if m['risk_request_covered'] else ['risk_request_span_incomplete']) + ['absence_of_ST_rows_is_not_normal_state_proof']),
        'price_limits': (m['limit_received_dates'] > 0, False, ['source_limit_inspection'],
            ([] if m['limit_missing'] == 0 else ['limit_fields_missing']) + ['dated_rules_and_state_not_fully_validated']),
        'corporate_actions': (m['dividend_originals_obtained'], False, ['received_event_inspection'],
            ([] if m['dividend_request_covered'] else ['company_action_request_span_incomplete']) +
            (['duplicate_source_event_records'] if m['duplicate_event_dates'] else [])+
            ['rights_delisting_and_other_event_completeness_unproved']),
        'cross_source': (m['cross_source_observed_dates']>0,
            m['cross_source_observed_dates']>0 and m['cross_source_missing_dates']==0 and not m['cross_source_conflict_dates'],
            ['received_cross_source_comparison'],
            (['cross_source_missing_dates'] if m['cross_source_missing_dates'] else [])+
            (['cross_source_price_or_volume_conflict'] if m['cross_source_conflict_dates'] else [])+
            ['two_channels_not_certified_independent','turnover_amount_differences_withheld']),
    }
    return [{**common, 'category': category, 'originals_obtained': bool(received),
        'field_checks_passed': bool(checked), 'time_relationships_verified': False,
        'coverage': 'see_exact_interval_metrics_not_inferred_from_nonempty_response',
        'fact_id':digest(canonical(fact)),
        'allowed_research': research, 'account_blockers': blockers + ['whole_bundle_and_account_acceptance_required'],
        'units': {'raw_volume': 'hands_100_shares', 'normalized_volume': 'shares', 'conversion': 'raw_vol * 100',
                  'primary_provider':'tushare',
                  'supplementary_conversion_when_present':{'stock_zh_a_daily':'volume_already_shares','stock_zh_a_hist':'volume_hands_times_100'},
                  'raw_amount': 'thousand_CNY', 'amount_strategy_use': False} if category == 'volume_units' else None}
        for category, (received, checked, research, blockers) in values.items()]


def append_update_sources(sources, updates):
    """Retain every observation; only an explicit refresh supersedes equal calls."""
    from .historical_update import checked_plan
    result=[dict(source) for source in sources]
    update_refs=[]
    known={source['id'] for source in result}
    observations=[]
    for directory in sorted({str(Path(p).resolve()) for p in updates}):
        directory=Path(directory)
        plan_path=directory/'plan.json';plan=json.loads(plan_path.read_bytes());identity=checked_plan(plan)
        update_refs.append({'path':str(directory),'plan_sha256':sha_file(plan_path),'observation_version':identity})
        for path in sorted((directory/'primary').glob('*.json')):
            receipt=json.loads(path.read_bytes())
            stamp=datetime.fromisoformat(receipt['finished_at'])
            if stamp.tzinfo is None:raise ResearchBlocked('historical_capture_time','采集时间缺时区。')
            observations.append((stamp.timestamp(),str(path),receipt,plan,identity))
    for _,path,receipt,plan,identity in sorted(observations,key=lambda item:(item[0],item[1])):
        path=Path(path);call=receipt['call']
        if receipt['id'] in known:continue
        request={k:call[k] for k in ('api','params','limit')}
        refresh=call.get('observation_version') is not None
        if ({'provider':'tushare','request':request,'refresh':refresh} not in plan['requests']
            or refresh and call['observation_version']!=identity):
            raise ResearchBlocked('historical_update_source_scope','更新原件不属于该登记计划。')
        accepted=receipt['status'] in ('accepted','accepted_empty')
        complete=accepted and not receipt.get('result',{}).get('at_limit',True)
        source={'id':receipt['id'],'api':call['api'],'params':call['params'],'source_root':str(path.parent),
            'receipt':{'path':path.name,'sha256':sha_file(path)},
            'body':{'path':receipt['body_path'],'sha256':receipt['body_sha256']} if 'body_path' in receipt else None,
            'row_count':receipt.get('result',{}).get('row_count'),
            'accepted':accepted,'at_limit':receipt.get('result',{}).get('at_limit'),
            'selected_for_availability':complete,'observation_version':identity,
            'availability_disposition':'selected_complete_request' if complete else 'retained_unsuccessful_update',
            'captured_at':receipt['finished_at'],'call':call}
        if complete and refresh:
            priors=[prior for prior in result if prior['api']==call['api'] and prior['params']==call['params']
                    and prior.get('selected_for_availability')]
            if receipt['result']['row_count']==0 and any(prior.get('row_count',0)>0 for prior in priors):
                source['selected_for_availability']=False
                source['availability_disposition']='empty_refresh_conflicts_with_previous_nonempty_preserved'
                source['previous_nonempty_receipt_ids']=[prior['id'] for prior in priors if prior.get('row_count',0)>0]
            else:
                # The current observation's actual time determines precedence.
                # A plan's earliest allowed time cannot replace receipt time.
                eligible=True
                for prior in priors:
                    prior_root=Path(prior.get('source_root',plan.get('seed_source_root',''))) if prior.get('source_root') else None
                    if prior_root is None:continue  # Frozen seed predates registered updates; checked below by the builder.
                    previous=json.loads(read_ref(prior_root,prior['receipt']).read_bytes())
                    before=datetime.fromisoformat(previous['finished_at']).timestamp()
                    current=datetime.fromisoformat(receipt['finished_at']).timestamp()
                    if before>=current:
                        eligible=False
                        source['selected_for_availability']=False
                        source['availability_disposition']='same_time_or_older_observation_retained_for_review'
                        source['observation_conflict']=previous['result']['rows']!=receipt['result']['rows']
                if eligible:
                    # Appended observations can add missing rows, but cannot
                    # silently erase or rewrite an already observed fact.
                    # Master boundary changes have their own per-code audit.
                    changed=[]
                    if call['api'] != 'stock_basic':
                        current_rows=Counter(digest(canonical(r)) for r in receipt['result']['rows'])
                        for prior in priors:
                            previous=json.loads(read_ref(Path(prior['source_root']),prior['receipt']).read_bytes())
                            previous_rows=Counter(digest(canonical(r)) for r in previous['result']['rows'])
                            if previous_rows-current_rows:
                                changed.append(prior['id'])
                    if changed:
                        source['observation_conflict']=True
                        source['changed_or_removed_previous_receipt_ids']=changed
                    for prior in priors:
                        prior['selected_for_availability']=False
                        prior['availability_disposition']='superseded_by_explicit_complete_observation'
                        prior['superseded_by']=source['id']
        result.append(source);known.add(source['id'])
    return result,update_refs


def verify_seed_partitions(root, by_year):
    """Reconstruct every frozen request tree from re-decoded responses."""
    from scripts.historical_contract import annual_plan, full_call, monthly_intervals, suspension_request
    summary=[]
    for year in range(2012,2027):
        plan=annual_plan(root,year)
        entries=by_year.get(year,{})
        visited=set();leaves=set();parents=set()
        def fetch(request,days):
            key=digest(canonical(full_call(request)))
            if key not in entries or key in visited:
                raise ResearchBlocked('historical_partition_missing','原始请求分区缺失或重复。')
            visited.add(key);entry=entries[key]
            if not set(entry['dates']) <= {d.replace('-','') for d in days}:
                raise ResearchBlocked('historical_partition_dates','原始分区返回日期超出请求。')
            return entry
        for request in plan['requests']:
            if request['api']=='suspend_d':continue
            day=request['params']['trade_date']
            item=fetch(request,[day[:4]+'-'+day[4:6]+'-'+day[6:]])
            if item['at_limit']:raise ResearchBlocked('historical_partition_truncated','行情分区仍截断。')
            leaves.add(item['id'])
        def walk(days):
            item=fetch(suspension_request(days),days)
            if item['at_limit']:
                parents.add(item['id'])
                if len(days)<=1:raise ResearchBlocked('historical_partition_truncated','单日停牌分区仍截断。')
                middle=len(days)//2;walk(days[:middle]);walk(days[middle:])
            else:leaves.add(item['id'])
        for month in monthly_intervals(plan['dates']):walk(month)
        if visited!=set(entries) or any(item['selected']!=(item['id'] in leaves) for item in entries.values()):
            raise ResearchBlocked('historical_partition_selection','来源选择与实际递归分区树不一致。')
        summary.append({'year':year,'selected_complete_leaves':len(leaves),'excluded_capped_parents':len(parents)})
    return summary


def build_request(evidence_root, *, end, latest_evidence, updates=(), benchmark_code='000300.SH'):
    """Bind repeat execution to the same inputs, never just the output folder."""
    iso_date(end)
    from . import historical_update
    historical_update.checked_latest_evidence(latest_evidence)
    if end != latest_evidence.get('latest_closed_day'):
        raise ResearchBlocked('historical_cutoff_mismatch','资料终点必须明确对应本次核验的最近收盘日。')
    originals=[]
    for directory in sorted({str(Path(p).resolve()) for p in updates}):
        path=Path(directory)
        originals.append({'path':directory,'plan_sha256':sha_file(path/'plan.json'),
            'receipts':[{'path':p.name,'sha256':sha_file(p)} for p in sorted((path/'primary').glob('*.json'))]})
    from . import historical_source_compare
    secondary=[{'path':str(path.resolve()),'sha256':sha_file(path)} for path in historical_source_compare.files(evidence_root,updates)]
    return {'evidence_root':str(Path(evidence_root).resolve()),'end':end,
        'latest_evidence':latest_evidence,'updates':originals,'benchmark_code':benchmark_code,
        'secondary_sources':secondary,'implementation_sha256':BUILD_IMPLEMENTATION_SHA256,
        'update_validation_implementation_sha256':sha_file(historical_update.__file__),
        'comparison_implementation_sha256':sha_file(historical_source_compare.__file__)}


def reuse_version(output, request):
    value=check_version(output)
    if value['metadata'].get('build_request') != request:
        raise ResearchBlocked('historical_new_version_required','终点、原件或核验程序已变化，请使用新的版本目录；旧版本不会覆盖。')
    return value


def build_version(evidence_root, output, *, end, latest_evidence, updates=(), benchmark_code='000300.SH', progress=lambda value: None, cancelled=lambda: False):
    """Re-decode every retained primary receipt and recalculate date coverage."""
    root, output = Path(evidence_root).resolve(), Path(output).resolve()
    request=build_request(root,end=end,latest_evidence=latest_evidence,updates=updates,benchmark_code=benchmark_code)
    iso_date(end)
    end_exclusive = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    output.mkdir(parents=True, exist_ok=True)
    if (output / 'manifest.json').exists():
        return reuse_version(output,request)
    registry_path = root / 'review/universe-candidate-registry-v17.json'
    inventory_path = root / 'review/universe-primary-availability-source-inventory-v17.json'
    registry = json.loads(registry_path.read_bytes())
    inventory = json.loads(inventory_path.read_bytes())
    if (sha_file(registry_path) != 'b893327407ea69a07cfbd55ee36fccb1b6f8e48999664a9a8f7ffe6ea86ff667'
        or sha_file(inventory_path) != '8d76948709890770aba07b1bd12001ebdef0166abcc92edaca4b0d7566dbb111'):
        raise ResearchBlocked('historical_bootstrap_changed','既有历史范围基线被修改，须另行核实来源，不能覆盖基线。')
    sources,update_refs = append_update_sources([{**source,'source_root':str(root)} for source in inventory['original_primary_receipts']],updates)
    if len({r['provider_code'] for r in registry['records']}) != registry['raw_original_provider_code_count']:
        raise ResearchBlocked('historical_identity_duplicate', '历史候选原码数量或唯一性不一致。')
    temporary = output / 'building.sqlite3'
    if temporary.exists():
        # Partial derivations are never published. Preserve them for diagnosis.
        temporary.rename(output / ('interrupted-' + sha_file(temporary) + '.sqlite3'))
    db = sqlite3.connect(temporary)
    db.execute('PRAGMA max_page_count=250000')
    db.executescript('''
      CREATE TABLE securities(provider_code TEXT PRIMARY KEY,security_id TEXT NOT NULL,payload TEXT NOT NULL);
      CREATE INDEX security_identity ON securities(security_id);
      CREATE TABLE facts(provider_code TEXT,security_id TEXT,year INTEGER,start TEXT,end_exclusive TEXT,payload TEXT,
        PRIMARY KEY(provider_code,year));
      CREATE INDEX facts_identity ON facts(security_id,year);
      CREATE TABLE sources(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
      CREATE TABLE source_groups(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
      CREATE TABLE metadata(key TEXT PRIMARY KEY,payload TEXT NOT NULL);
      CREATE TABLE observed_outside_registry(provider_code TEXT PRIMARY KEY,payload TEXT NOT NULL);
      CREATE TABLE conflicts(provider_code TEXT,api TEXT,day TEXT,reason TEXT,source_ids TEXT);
    ''')
    observed = defaultdict(lambda: defaultdict(int))
    calendars, calendar_coverage, benchmarks = defaultdict(int), defaultdict(int), defaultdict(int)
    benchmark_conflicts=defaultdict(int);benchmark_values={}
    calendar_status = {}
    requests, global_requests = defaultdict(lambda: defaultdict(list)), defaultdict(list)
    received_requests=defaultdict(lambda:defaultdict(list))
    received_masks=defaultdict(lambda:defaultdict(int));global_received_masks=defaultdict(int)
    source_roles=defaultdict(list)
    from . import historical_source_compare
    secondary_sources,secondary_prices,secondary_conflicts=historical_source_compare.load(root,updates)
    for source in secondary_sources:
        db.execute('INSERT INTO sources VALUES(?,?)',(source['id'],canonical(source).decode()))
    refresh_conflicts=defaultdict(int)
    request_masks, global_masks = defaultdict(lambda: defaultdict(int)), defaultdict(int)
    seen_overlap, global_partitions = {}, set()
    overlap_codes = {s['params'].get('ts_code') for s in sources if s['params'].get('ts_code')}
    address_owners=defaultdict(set)
    for record in registry['records']:
        if len(record['historical_provider_addresses'])>1:
            for address in record['historical_provider_addresses']:
                address_owners[address].add(record['provider_code'])
    outside_codes, replay = set(), Counter()
    captured = []
    address_codes = {c for r in registry['records'] for c in r['historical_provider_addresses']}
    master_codes = set(); master_observations=defaultdict(list)
    partition_calls=defaultdict(dict)
    actual_per_address=defaultdict(lambda:defaultdict(list))
    actual_groups=defaultdict(list)
    try:
        for index, source in enumerate(sources):
            if cancelled():
                raise ResearchBlocked('historical_update_cancelled', '资料核验已取消，未发布半成品版本。')
            source_root=Path(source.get('source_root',root))
            receipt_path = read_ref(source_root, source['receipt'])
            receipt = json.loads(receipt_path.read_bytes())
            if receipt.get('id') != source['id'] or receipt['id'] != digest(canonical({k:v for k,v in receipt.items() if k != 'id'})):
                raise ResearchBlocked('historical_receipt_hash', '原始采集回执指纹不一致。')
            accepted = receipt['status'] in ('accepted','accepted_empty')
            if accepted:
                validate_tushare(receipt, receipt_path.parent, receipt['call'])
            if source.get('body'):read_ref(source_root, source['body'])
            selected = source['selected_for_availability']
            parts=Path(source['receipt']['path']).parts
            if len(parts)>2 and parts[0]=='full-market':
                year=int(parts[1]);key=digest(canonical(receipt['call']))
                if key in partition_calls[year]:raise ResearchBlocked('historical_partition_duplicate','全市场分区重复。')
                partition_calls[year][key]={'id':receipt['id'],'selected':selected,
                    'at_limit':receipt['result']['at_limit'],
                    'dates':list({r.get('trade_date') for r in receipt['result']['rows']})}
            if selected and (not accepted or receipt['result']['at_limit']):
                raise ResearchBlocked('historical_truncation', '截断或失败原件不能作为完整分区。')
            if not selected and accepted and not receipt['result']['at_limit'] and source.get('availability_disposition') not in {
                'superseded_by_explicit_complete_observation','empty_refresh_conflicts_with_previous_nonempty_preserved',
                'same_time_or_older_observation_retained_for_review'}:
                raise ResearchBlocked('historical_source_omitted','完整正常回执不得从分母或来源中静默排除。')
            if receipt['call']['api']=='stock_basic' and accepted:
                master_codes.update(r['ts_code'] for r in receipt['result']['rows'])
                for master in receipt['result']['rows']:
                    master_observations[master['ts_code']].append({'record':master,'receipt_id':receipt['id']})
            db.execute('INSERT INTO sources VALUES(?,?)', (source['id'], canonical({**source,
                'captured_at': receipt['finished_at'], 'wire_replayed_this_build': accepted,
                'original_bytes_integrity_checked':True}).decode()))
            replay['all_original_receipts'] += 1
            captured.append(receipt['finished_at'])
            if (source.get('observation_conflict') or source.get('availability_disposition')=='empty_refresh_conflicts_with_previous_nonempty_preserved'):
                p=source['params'];left=p.get('trade_date',p.get('start_date',compact(RAW_START)))
                right=p.get('trade_date',p.get('end_date',compact(end)))
                left=max(compact(RAW_START),left);right=min(compact(end),right)
                if left<=right:
                    last=(date.fromisoformat(right[:4]+'-'+right[4:6]+'-'+right[6:])+timedelta(days=1)).isoformat()
                    refresh_conflicts[p.get('ts_code','*')] |= mask(left[:4]+'-'+left[4:6]+'-'+left[6:],last)
            if not selected:
                replay['excluded_'+source.get('availability_disposition','unknown')] += 1
                continue
            replay['selected_receipts'] += 1
            api, params = receipt['call']['api'], receipt['call']['params']
            rows = receipt['result']['rows']
            query = params.get('ts_code')
            first = params.get('trade_date', params.get('start_date','00010101'))
            last = params.get('trade_date', params.get('end_date','99991231'))
            capture_day=datetime.fromisoformat(receipt['finished_at']).astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d')
            last=min(last,capture_day)
            if query:
                actual_per_address[query][api].append(source['id'])
            else:
                for source_year in range(int(RAW_START[:4]),int(end[:4])+1):
                    if first<=f'{source_year}1231' and last>=f'{source_year}0101':
                        actual_groups[f'market-{source_year}/{api}'].append(source['id'])
            if api in ('trade_cal','index_daily'):
                source_roles[api].append(source['id'])
            if api in ('namechange','dividend','stock_st','suspend_d'):
                received_requests[query or '*'][api].append((first,last,source['id']))
                lo,hi=max(first,compact(RAW_START)),min(last,compact(end))
                if lo<=hi:
                    after=(date.fromisoformat(hi[:4]+'-'+hi[4:6]+'-'+hi[6:])+timedelta(days=1)).isoformat()
                    received=mask(lo[:4]+'-'+lo[4:6]+'-'+lo[6:],after)
                    if query:received_masks[query][api] |= received
                    else:global_received_masks[api] |= received
                # namechange date filters are announcement dates, not name
                # effective dates. A dated dividend query is likewise not the
                # full event history. Only whole-security calls cover history.
                full_history = query and set(params)=={'ts_code'}
                if api in ('stock_st','suspend_d') or full_history:
                    target = requests[query][api] if query else global_requests[api]
                    target.append((first,last))
                if api in ('stock_st','suspend_d'):
                    lo, hi = max(first,compact(RAW_START)), min(last,compact(end))
                    if lo <= hi:
                        hi_date=date.fromisoformat(hi[:4]+'-'+hi[4:6]+'-'+hi[6:])+timedelta(days=1)
                        bits=mask(lo[:4]+'-'+lo[4:6]+'-'+lo[6:],hi_date.isoformat())
                        if query: request_masks[query][api] |= bits
                        else: global_masks[api] |= bits
            if not query and api in ('daily','adj_factor','stk_limit'):
                part=(api,first,last)
                if part in global_partitions:
                    raise ResearchBlocked('historical_partition_overlap', '全市场行情分区重复，须明确选择版本。')
                global_partitions.add(part)
            dense_in_receipt=set();index_in_receipt=set();events_in_receipt=set()
            for row in rows:
                if api == 'stock_basic':
                    master_codes.add(row['ts_code'])
                    continue
                dt = row.get('trade_date', row.get('cal_date'))
                if api == 'trade_cal':
                    if compact(RAW_START) <= dt <= compact(end):
                        key=(row['exchange'],dt)
                        if (type(row['is_open']) is not int or row['is_open'] not in (0,1)
                            or key in calendar_status and calendar_status[key] != row['is_open']):
                            raise ResearchBlocked('historical_calendar_conflict','日历字段未知或来源日期状态冲突。')
                        calendar_status[key]=row['is_open']
                        calendar_coverage[row['exchange']] |= bit(dt)
                        if row['is_open'] == 1:calendars[row['exchange']] |= bit(dt)
                    continue
                if api == 'index_daily':
                    if compact(RAW_START) <= dt <= compact(end) and _valid_number(row['close'], strictly=True):
                        key=(row['ts_code'],dt);value=digest(canonical(row));prior=benchmark_values.get(key)
                        if key in index_in_receipt or prior and prior[0]!=value:
                            benchmark_conflicts[row['ts_code']] |= bit(dt)
                            db.execute('INSERT INTO conflicts VALUES(?,?,?,?,?)',(row['ts_code'],api,dt,
                                'duplicate_or_conflicting_benchmark',json.dumps(([prior[1]] if prior else [])+[source['id']])))
                        benchmark_values[key]=(value,source['id']);index_in_receipt.add(key)
                        benchmarks[row['ts_code']] |= bit(dt)
                    continue
                code = row.get('ts_code')
                if code is None:
                    continue
                if code not in address_codes:
                    outside_codes.add(code)
                if api in ('namechange','dividend'):
                    event_key=(code,digest(canonical(row)))
                    if event_key in events_in_receipt:
                        event_day=row.get('ex_date') or row.get('start_date') or row.get('ann_date')
                        try:
                            event_mask=bit(event_day) if event_day else mask(RAW_START,end_exclusive)
                        except (ValueError,TypeError):
                            event_mask=mask(RAW_START,end_exclusive)
                        observed[code]['duplicate_event'] |= event_mask
                        db.execute('INSERT INTO conflicts VALUES(?,?,?,?,?)',(code,api,event_day,
                            'duplicate_source_event_row_not_an_executed_entitlement',json.dumps([source['id']])))
                    events_in_receipt.add(event_key)
                    continue
                if not dt or not compact(RAW_START) <= dt <= compact(end):
                    continue
                b = bit(dt)
                facts = observed[code]
                if api in ('daily','adj_factor','stk_limit'):
                    if (code,dt) in dense_in_receipt:
                        facts['dense_conflict'] |= b
                        db.execute('INSERT INTO conflicts VALUES(?,?,?,?,?)',(code,api,dt,'duplicate_row_within_original_response',json.dumps([source['id']])))
                    dense_in_receipt.add((code,dt))
                    if code in overlap_codes or code in address_owners:
                        value=digest(canonical({k:v for k,v in row.items() if k!='ts_code'}))
                        for owner in address_owners.get(code,{code}):
                            key=(owner,api,dt)
                            prior=seen_overlap.get(key)
                            if prior and prior[0] != value:
                                observed[owner]['dense_conflict'] |= b
                                db.execute('INSERT INTO conflicts VALUES(?,?,?,?,?)',
                                    (owner,api,dt,'conflicting_received_values',json.dumps([prior[1],source['id']])))
                            else: seen_overlap[key]=(value,source['id'])
                    elif facts[api] & b:
                        facts['dense_conflict'] |= b
                        db.execute('INSERT INTO conflicts VALUES(?,?,?,?,?)', (code,api,dt,'repeated_dense_row_requires_review',json.dumps([source['id']])))
                    facts[api] |= b
                    if api == 'daily':
                        prices=[row.get(k) for k in ('open','high','low','close')]
                        if not all(_valid_cent_price(v) for v in prices) or not float(prices[2]) <= min(float(prices[0]),float(prices[3])) <= max(float(prices[0]),float(prices[3])) <= float(prices[1]):
                            facts['invalid_price'] |= b
                        if not _valid_share_volume(row.get('vol')):
                            facts['invalid_volume'] |= b
                        comparable=secondary_prices.get(code,{}).get(dt[:4]+'-'+dt[4:6]+'-'+dt[6:])
                        if comparable:
                            comparison=historical_source_compare.compare(row,comparable['values'])
                            facts['cross_source_checked'] |= b
                            if comparison['prices'] or comparison['volume']:
                                facts['cross_source_conflict'] |= b
                                db.execute('INSERT INTO conflicts VALUES(?,?,?,?,?)',(code,'cross_source',dt,
                                    json.dumps(comparison,ensure_ascii=False),json.dumps([source['id'],comparable['source_id']])))
                            if comparison['amount']:facts['cross_source_amount_withheld'] |= b
                elif api == 'suspend_d':
                    facts['suspend_any'] |= b
                    if row['suspend_type'] == 'S' and not row.get('suspend_timing'):
                        facts['full_s_any'] |= b
                    else:
                        facts['nonfull_s'] |= b
                elif api == 'stock_st':
                    facts['stock_st'] |= b
            if (index+1) % 250 == 0:
                db.commit()
                progress({'replayed':index+1,'total':len(sources)})
        partition_replay=verify_seed_partitions(root,partition_calls)
        # A revised shared benchmark affects every consumer, even though the
        # benchmark query code is not one of that stock's historical addresses.
        benchmark_conflicts[benchmark_code] |= refresh_conflicts[benchmark_code]
        # New observations extend candidates. They never remove delisted old
        # rows or automatically assert a stable identity/history.
        registered_codes={r['provider_code'] for r in registry['records']}
        for code in sorted(master_codes-registered_codes):
            observation=master_observations[code][-1];row=observation['record'];ref=observation['receipt_id']
            def iso_or_none(value):
                return value[:4]+'-'+value[4:6]+'-'+value[6:] if value else None
            start=iso_or_none(row.get('list_date'));end_date=iso_or_none(row.get('delist_date'))
            venue=row.get('exchange');venue_start=max(start,'2021-11-15') if start and venue=='BSE' else start
            record={'provider_code':code,'security_id':'UNVERIFIED_A_'+code.replace('.','_')+'_'+(row.get('list_date') or 'UNKNOWN'),
                'original_provider_record':row,'original_master_receipt_id':ref,
                'identity_quality':'new_provider_candidate_identity_continuity_unverified',
                'scope_status':'new_candidate_requires_identity_verification','asset_type':'unverified_A_candidate','venue':venue,
                'current_board_for_reference_only':row.get('market'),'provider_listing_interval':{'start':start,'end':end_date},
                'venue_listing_interval':{'start':venue_start,'end':end_date,'source_refs':[ref]},
                'conservative_collection_interval':{'start':venue_start,'end':end_date,'meaning':'collection only; identity not certified'},
                'aliases':[],'historical_provider_addresses':[code],'scope_flags':['new_identity_unverified'],
                'date_conflict':None,'year_end_membership_evidence':[],'available_primary_receipt_ids':{},
                'available_primary_global_request_groups':{},'qualification_granted':False,
                'unresolved':['new_identity_and_listing_boundaries_require_independent_evidence']}
            registry['records'].append(record);outside_codes.discard(code)
        if master_codes != {r['provider_code'] for r in registry['records']}:
            raise ResearchBlocked('historical_master_scope', '历史范围与实际重读主表不一致，不能删减候选。')
        for group,ids in actual_groups.items():
            db.execute('INSERT INTO source_groups VALUES(?,?)',(group,canonical({'receipt_ids':sorted(set(ids))}).decode()))
        year_summary=defaultdict(Counter)
        for record in registry['records']:
            code, sid=record['provider_code'],record['security_id']
            record['master_observations']=master_observations[code]
            baseline=record['original_provider_record']
            changes=[o for o in master_observations[code] if any(o['record'].get(k)!=baseline.get(k)
                for k in ('list_date','delist_date','exchange'))]
            if changes:
                record['date_conflict']={'previous':record.get('date_conflict'),'new_master_boundary_claims':changes}
                record['scope_flags']=record.get('scope_flags',[])+['updated_boundary_unresolved']
                claims=[baseline]+[o['record'] for o in changes]
                starts=[r['list_date'] for r in claims if r.get('list_date')]
                ends=[r['delist_date'] for r in claims if r.get('delist_date')]
                record['conservative_collection_interval']['start']=min(starts)[:4]+'-'+min(starts)[4:6]+'-'+min(starts)[6:] if starts else None
                record['conservative_collection_interval']['end']=None if any(not r.get('delist_date') for r in claims) else max(ends)[:4]+'-'+max(ends)[4:6]+'-'+max(ends)[6:]
            if code in ('600087.SH','601975.SH'):
                record['unresolved_identity_relations']=[{'other_provider_code':'601975.SH' if code=='600087.SH' else '600087.SH',
                    'relation':'possible_relisting_continuity_unresolved',
                    'effect':'do_not_merge_prices_or_treat_independent_identity_as_certified'}]
            db.execute('INSERT INTO securities VALUES(?,?,?)',(code,sid,canonical(record).decode()))
            interval=record['conservative_collection_interval']
            if not interval['start']:
                continue  # Preserved above as unknown identity, never disappears from scope.
            union=defaultdict(int)
            for address in record['historical_provider_addresses']:
                for api,bits in observed[address].items(): union[api] |= bits
                union['refresh_conflict'] |= refresh_conflicts[address] | refresh_conflicts['*']
                union['cross_source_conflict'] |= secondary_conflicts[address]
                for day in secondary_prices.get(address,{}):union['cross_source_observed'] |= bit(day)
            calendar=calendars[record['venue']]
            for year in range(int(RAW_START[:4]),int(end[:4])+1):
                left=max(RAW_START,interval['start'],f'{year}-01-01')
                right=min(interval['end'] or end_exclusive,end_exclusive,f'{year+1}-01-01')
                if left >= right: continue
                active=mask(left,right); expected=calendar & active
                known=bool(calendar) and not (active & ~calendar_coverage[record['venue']])
                data={k:v & active for k,v in union.items()}
                def count(k): return data.get(k,0).bit_count()
                full=data.get('full_s_any',0) & ~data.get('nonfull_s',0)
                daily=data.get('daily',0)
                sparse={}
                originals={}
                for api in ('suspend_d','stock_st','dividend','namechange'):
                    ranges=global_requests[api]+[p for a in record['historical_provider_addresses'] for p in requests[a][api]]
                    if api in ('suspend_d','stock_st'):
                        request_days=global_masks[api]
                        for a in record['historical_provider_addresses']: request_days |= request_masks[a][api]
                        sparse[api]=known and bool(expected) and not (expected & ~request_days)
                    else: sparse[api]=window_covered(ranges,left,right)
                    original_days=global_received_masks[api]
                    for address in record['historical_provider_addresses']:original_days |= received_masks[address][api]
                    originals[api]=bool(original_days & active)
                metrics={'calendar_known':known,'expected_sessions':expected.bit_count() if known else None,
                    'boundary_conflict':bool(record['date_conflict']),
                    'possible_relisting_continuity_unresolved':code in ('600087.SH','601975.SH'),
                    'daily_received_dates':count('daily'),'daily_expected_dates_observed':(daily & expected).bit_count() if known else None,
                    'full_day_suspension_dates':full.bit_count(),
                    'daily_missing_unexplained':(expected & ~daily & ~full).bit_count() if known else None,
                    'price_suspension_conflicts':(daily & data.get('full_s_any',0)).bit_count(),
                    'ambiguous_suspension_dates':(data.get('full_s_any',0) & data.get('nonfull_s',0)).bit_count(),
                    'factor_received_dates':count('adj_factor'),'factor_missing':(expected & ~data.get('adj_factor',0)).bit_count() if known else None,
                    'limit_received_dates':count('stk_limit'),'limit_missing':(expected & ~data.get('stk_limit',0)).bit_count() if known else None,
                    'invalid_price_dates':count('invalid_price'),'invalid_volume_dates':count('invalid_volume'),'dense_conflict_dates':count('dense_conflict'),
                    'refresh_conflict_dates':count('refresh_conflict'),
                    'duplicate_event_dates':count('duplicate_event'),
                    'cross_source_observed_dates':count('cross_source_observed'),
                    'cross_source_checked_dates':count('cross_source_checked'),
                    'cross_source_missing_dates':(daily & ~data.get('cross_source_checked',0)).bit_count(),
                    'cross_source_conflict_dates':count('cross_source_conflict'),
                    'cross_source_amount_withheld_dates':count('cross_source_amount_withheld'),
                    'suspension_request_covered':sparse['suspend_d'],'risk_request_covered':sparse['stock_st'],
                    'dividend_request_covered':sparse['dividend'],'name_request_covered':sparse['namechange'],
                    'suspension_originals_obtained':originals['suspend_d'],'risk_originals_obtained':originals['stock_st'],
                    'dividend_originals_obtained':originals['dividend'],'name_originals_obtained':originals['namechange'],
                    'benchmark_dates':(benchmarks[benchmark_code] & active).bit_count(),
                    'benchmark_conflict_dates':(benchmark_conflicts[benchmark_code] & active).bit_count(),
                    'benchmark_missing':(expected & ~benchmarks[benchmark_code]).bit_count() if known else None}
                offset=max(0,date(year,1,1).toordinal()-ORIGIN)
                date_masks={**data,'calendar':expected,'benchmark':benchmarks[benchmark_code] & active,
                            'benchmark_conflict':benchmark_conflicts[benchmark_code] & active}
                for api in ('suspend_d','stock_st'):
                    coverage=global_masks[api]
                    for address in record['historical_provider_addresses']:coverage |= request_masks[address][api]
                    date_masks[api+'_request']=coverage & active
                for api in ('suspend_d','stock_st','namechange','dividend'):
                    original_days=global_received_masks[api]
                    for address in record['historical_provider_addresses']:original_days |= received_masks[address][api]
                    date_masks[api+'_original_request']=original_days & active
                fact={'provider_code':code,'security_id':sid,'year':year,'start':left,'end_exclusive':right,
                    'purpose':'warmup_only' if year<2012 else 'evaluation','metrics':metrics,
                    'mask_offset':offset,'date_masks':{k:hex(v >> offset) for k,v in date_masks.items()},
                    'source_refs':{'per_address':{a:dict(actual_per_address[a]) for a in record['historical_provider_addresses']},
                                   'updated_requests':{api:[ref for a in record['historical_provider_addresses'] for _,_,ref in received_requests[a][api]]
                                        for api in ('suspend_d','stock_st','dividend','namechange')},
                                   'calendar_and_benchmark':dict(source_roles),
                                   'secondary':[s['id'] for s in secondary_sources if s['call']['params'].get('symbol','')[-6:]==code[:6]],
                                   'market_groups':[g for g in actual_groups if g.startswith(f'market-{year}/')]},
                    'full_history_request_ranges':{api:[p for a in record['historical_provider_addresses'] for p in requests[a][api]]
                                                   for api in ('namechange','dividend')}}
                db.execute('INSERT INTO facts VALUES(?,?,?,?,?,?)',(code,sid,year,left,right,canonical(fact).decode()))
                summary=year_summary[year];summary['candidate_provider_codes']+=1
                summary['calendar_unknown_candidates']+=not known
                for k in ('expected_sessions','daily_missing_unexplained','price_suspension_conflicts','factor_missing','limit_missing','invalid_price_dates','invalid_volume_dates','dense_conflict_dates'):
                    if metrics[k] is not None: summary[k]+=metrics[k]
                for k in ('name_request_covered','dividend_request_covered'):summary[k]+=metrics[k]
        for code in sorted(outside_codes):
            db.execute('INSERT INTO observed_outside_registry VALUES(?,?)',(code,canonical({'code':code,
                'status':'observed_address_not_automatically_A_share_or_BSE_identity','account_qualified':False}).decode()))
        metadata={'schema_version':VERSION,'evaluation_start':'2012-01-01','raw_start':RAW_START,
            'build_request':request,
            'build_implementation_sha256':BUILD_IMPLEMENTATION_SHA256,
            'data_end':end,'latest_closed_evidence':latest_evidence,'built_at':datetime.now(timezone.utc).isoformat(),
            'benchmark_code':benchmark_code,
            'update_sources':update_refs,
            'source_root':str(root),'registry_source':{'path':str(registry_path.relative_to(root)),'sha256':sha_file(registry_path)},
            'inventory_source':{'path':str(inventory_path.relative_to(root)),'sha256':sha_file(inventory_path)},
            'raw_original_provider_codes':len(registry['records']),
            'candidate_identity_groups':len({r['security_id'] for r in registry['records']}),
            'unregistered_observed_addresses':len(outside_codes),'full_historical_universe_certified':False,
            'replay':dict(replay),'original_capture_range':[min(captured),max(captured)],
            'secondary_replayed':len([s for s in secondary_sources if s['wire_replayed_this_build']]),
            'secondary_failures_preserved':len([s for s in secondary_sources if not s['wire_replayed_this_build']]),
            'seed_partition_reconstruction':partition_replay,
            'current_historical_vintage_only':True,'channels_not_guaranteed_independent':True,
            'categories':list(CATEGORIES),'years':[{'year':y,**dict(v)} for y,v in sorted(year_summary.items())],
            'legacy_field_tables':inventory.get('legacy_field_tables',[]),
            'legacy_field_table_policy':'not promoted to new original-wire qualification',
            'account_qualification_granted':False}
        metadata['database_counts']={table:db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]
            for table in ('securities','facts','sources','source_groups','observed_outside_registry','conflicts')}
        db.execute('INSERT INTO metadata VALUES(?,?)',('version',canonical(metadata).decode()))
        db.commit()
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ResearchBlocked('historical_database_integrity','资料资格数据库完整性检查失败。')
        db.close()
        target=output/'qualification.sqlite3'
        if target.exists(): raise ResearchBlocked('historical_version_exists','旧版本不能覆盖。')
        temporary.rename(target)
        manifest={'schema_version':VERSION,'database':{'path':target.name,'sha256':sha_file(target),'bytes':target.stat().st_size},
                  'metadata':metadata}
        manifest['id']=digest(canonical(manifest))
        (output/'manifest.json').write_bytes(canonical(manifest))
        verified=_inspect_version(output)
        # Only this full-source successful build path registers qualification.
        # Reuse and import deliberately cannot register arbitrary supplied files.
        from .multiyear_provider import ledger
        binding=_replay_binding(verified)
        with ledger() as (registration_db,_):
            registration_db.executescript('''
                CREATE TABLE IF NOT EXISTS historical_verified_versions(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS historical_versions_no_update BEFORE UPDATE ON historical_verified_versions
                  BEGIN SELECT RAISE(ABORT,'HISTORICAL_VERSION_IMMUTABLE'); END;
                CREATE TRIGGER IF NOT EXISTS historical_versions_no_delete BEFORE DELETE ON historical_verified_versions
                  BEGIN SELECT RAISE(ABORT,'HISTORICAL_VERSION_IMMUTABLE'); END;
                CREATE TRIGGER IF NOT EXISTS historical_versions_no_replace BEFORE INSERT ON historical_verified_versions
                  WHEN EXISTS(SELECT 1 FROM historical_verified_versions WHERE id=NEW.id)
                  BEGIN SELECT RAISE(ABORT,'HISTORICAL_VERSION_ALREADY_REGISTERED'); END;
            ''')
            registration_db.execute('INSERT INTO historical_verified_versions VALUES(?,?)',(verified['id'],canonical(binding).decode()))
            registration_db.commit()
        return check_version(output)
    finally:
        db.close()


def _replay_binding(value):
    metadata=value['metadata']
    return {'id':value['id'],'database_sha256':value['database']['sha256'],
        'build_request_sha256':digest(canonical(metadata.get('build_request'))),
        'implementation_sha256':metadata.get('build_implementation_sha256')}


def _inspect_version(path):
    """Integrity diagnostics only. This function grants no data admission."""
    root=Path(path).resolve()
    value=json.loads((root/'manifest.json').read_bytes())
    if value.get('schema_version') != VERSION or value.get('id') != digest(canonical({k:v for k,v in value.items() if k!='id'})):
        raise ResearchBlocked('historical_version_hash','历史资料版本清单校验失败。')
    target=read_ref(root,value['database'])
    if target.stat().st_size != value['database']['bytes']:
        raise ResearchBlocked('historical_version_size','历史资料版本长度不一致。')
    with sqlite3.connect(target.as_uri()+'?mode=ro',uri=True) as db:
        actual=json.loads(db.execute("SELECT payload FROM metadata WHERE key='version'").fetchone()[0])
        if actual != value['metadata']:
            raise ResearchBlocked('historical_version_metadata','历史资料版本元数据不一致。')
        tables={'securities','facts','sources','source_groups','observed_outside_registry','conflicts','metadata'}
        if not tables<={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            raise ResearchBlocked('historical_version_schema','历史资料库缺必要表。')
        for table in tables-{'metadata'}:
            if actual.get('database_counts',{}).get(table)!=db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]:
                raise ResearchBlocked('historical_version_counts','历史范围或资格记录数与生成清单不一致。')
        scopes=[json.loads(row[0]) for row in db.execute('SELECT payload FROM securities')]
        if len(scopes)!=actual['raw_original_provider_codes'] or len({r['security_id'] for r in scopes})!=actual['candidate_identity_groups']:
            raise ResearchBlocked('historical_version_counts','保留证券数量与版本登记不一致。')
        expected=set();end_exclusive=(date.fromisoformat(actual['data_end'])+timedelta(days=1)).isoformat()
        for scope in scopes:
            interval=scope['conservative_collection_interval']
            if not interval['start']:continue
            for year in range(int(actual['raw_start'][:4]),int(actual['data_end'][:4])+1):
                left=max(actual['raw_start'],interval['start'],f'{year}-01-01')
                right=min(interval['end'] or end_exclusive,end_exclusive,f'{year+1}-01-01')
                if left<right:expected.add((scope['provider_code'],scope['security_id'],year,left,right))
        recorded=set(db.execute('SELECT provider_code,security_id,year,start,end_exclusive FROM facts'))
        if recorded!=expected:
            raise ResearchBlocked('historical_version_intervals','历史年度区间缺失或额外出现，不能少留冲突年份。')
    return value


def check_version(path):
    from .multiyear_provider import ledger_root
    # Read-only lookup: checking a supplied file must not create a ledger or
    # register it. A self-consistent manifest is not proof of source replay.
    value=json.loads((Path(path)/'manifest.json').read_bytes())
    try:
        with sqlite3.connect((ledger_root()/'budget.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=30) as db:
            row=db.execute('SELECT payload FROM historical_verified_versions WHERE id=?',(value.get('id'),)).fetchone()
    except sqlite3.Error:
        raise ResearchBlocked('historical_registry_unavailable',
            '本机资格登记暂时无法读取，请待正在执行的资料登记结束后重试；本次未授予资格，也不需要据此重建原件。') from None
    if not row or json.loads(row[0])!=_replay_binding(value):
        raise ResearchBlocked('historical_version_not_locally_replayed',
            '该版本尚无本机全原件重放完成记录，不能作为资料资格；请用原件生成新版本。')
    return _inspect_version(path)


def assess(path, security_ids, start, end, *, purpose='data_inspection'):
    value=check_version(path)
    iso_date(start);iso_date(end)
    if not isinstance(security_ids,list) or not security_ids or len(set(security_ids)) != len(security_ids):
        raise ResearchBlocked('historical_selection','研究身份不能为空或重复。')
    if purpose not in ('data_inspection','raw_price_research','account') or not value['metadata']['raw_start'] <= start <= end <= value['metadata']['data_end']:
        raise ResearchBlocked('historical_dates_or_purpose','用途或日期超出该资料版本，不能自动缩短。')
    records=[];retained=[];missing=[];fact_records=[]
    target=Path(path).resolve()/value['database']['path']
    with sqlite3.connect(target.as_uri()+'?mode=ro',uri=True) as db:
        for sid in security_ids:
            scope=[json.loads(r[0]) for r in db.execute('SELECT payload FROM securities WHERE security_id=?',(sid,))]
            if not scope:
                missing.append({'security_id':sid,'reason':'identity_not_registered'})
                continue
            retained.extend(scope)
            for row in db.execute('SELECT payload FROM facts WHERE security_id=? AND start<=? AND end_exclusive>? ORDER BY year,provider_code',(sid,end,start)):
                fact=json.loads(row[0])
                left=max(start,fact['start'])
                right=min((date.fromisoformat(end)+timedelta(days=1)).isoformat(),fact['end_exclusive'])
                selected=mask(left,right)
                bits={k:(int(v,16) << fact['mask_offset']) & selected for k,v in fact['date_masks'].items()}
                def count(key):return bits.get(key,0).bit_count()
                m=fact['metrics'];daily=bits.get('daily',0);expected=bits['calendar'];full=bits.get('full_s_any',0) & ~bits.get('nonfull_s',0)
                m.update(expected_sessions=expected.bit_count() if m['calendar_known'] else None,
                    daily_received_dates=count('daily'),
                    daily_expected_dates_observed=(daily & expected).bit_count() if m['calendar_known'] else None,
                    full_day_suspension_dates=full.bit_count(),
                    ambiguous_suspension_dates=(bits.get('full_s_any',0) & bits.get('nonfull_s',0)).bit_count(),
                    factor_received_dates=count('adj_factor'),
                    factor_missing=(expected & ~bits.get('adj_factor',0)).bit_count() if m['calendar_known'] else None,
                    daily_missing_unexplained=(expected & ~daily & ~full).bit_count() if m['calendar_known'] else None,
                    price_suspension_conflicts=(daily & bits.get('full_s_any',0)).bit_count(),
                    invalid_price_dates=count('invalid_price'),invalid_volume_dates=count('invalid_volume'),
                    dense_conflict_dates=count('dense_conflict'),limit_received_dates=count('stk_limit'),
                    benchmark_conflict_dates=count('benchmark_conflict'),
                    refresh_conflict_dates=count('refresh_conflict'),
                    duplicate_event_dates=count('duplicate_event'),
                    cross_source_observed_dates=count('cross_source_observed'),
                    cross_source_checked_dates=count('cross_source_checked'),
                    cross_source_missing_dates=(daily & ~bits.get('cross_source_checked',0)).bit_count(),
                    cross_source_conflict_dates=count('cross_source_conflict'),
                    cross_source_amount_withheld_dates=count('cross_source_amount_withheld'),
                    limit_missing=(expected & ~bits.get('stk_limit',0)).bit_count() if m['calendar_known'] else None,
                    benchmark_dates=count('benchmark'),benchmark_missing=(expected & ~bits['benchmark']).bit_count() if m['calendar_known'] else None)
                for api,key in [('suspend_d','suspension_request_covered'),('stock_st','risk_request_covered')]:
                    m[key]=m['calendar_known'] and bool(expected) and not (expected & ~bits.get(api+'_request',0))
                for api,key in [('namechange','name_request_covered'),('dividend','dividend_request_covered')]:
                    m[key]=window_covered(fact.get('full_history_request_ranges',{}).get(api,[]),left,right)
                for api,key in [('suspend_d','suspension_originals_obtained'),('stock_st','risk_originals_obtained'),
                                ('namechange','name_originals_obtained'),('dividend','dividend_originals_obtained')]:
                    m[key]=bool(bits.get(api+'_original_request',0))
                fact['date_masks']={k:hex(v >> fact['mask_offset']) for k,v in bits.items()}
                fact.update(start=left,end_exclusive=right)
                fact_records.append({'fact_id':digest(canonical(fact)),**fact})
                records.extend(category_records(fact))
    account_blockers=[{'security_id':r['security_id'],'provider_code':r['provider_code'],'year':r['year'],
                      'category':r['category'],'reasons':r['account_blockers']} for r in records if r['account_blockers']]
    for record in retained:
        if not record['conservative_collection_interval']['start']:
            missing.append({'security_id':record['security_id'],'reason':'historical_listing_start_unknown'})
    return {'schema_version':CONTRACT,'data_version_id':value['id'],'database_sha256':value['database']['sha256'],
        'selection':security_ids,'requested_start':start,'requested_end':end,'purpose':purpose,
        'status':'ready_for_data_inspection' if purpose=='data_inspection' and not missing else 'blocked',
        'retained_scope':retained,'categories':records,'fact_records':fact_records,'missing':missing,'account_blockers':account_blockers,
        'data_input_ready':False,'account_qualified':False,
        'boundary':'Retrospective source inspection only. No future identity or current status is exposed as a historical strategy signal.'}


def import_version(store,path, *, cancelled=lambda:False):
    value=check_version(path)
    directory=store.root/'historical-data'/value['id']
    with store.freeze():
        if not directory.exists():
            directory.parent.mkdir(exist_ok=True)
            temp=Path(tempfile.mkdtemp(prefix='.historical-',dir=directory.parent))
            try:
                shutil.copy2(Path(path)/'manifest.json',temp/'manifest.json')
                shutil.copy2(Path(path)/value['database']['path'],temp/value['database']['path'])
                check_version(temp)
                if cancelled():
                    raise ResearchBlocked('historical_import_cancelled','资料版本导入已取消，没有发布半成品。')
                temp.rename(directory)
            finally:
                if temp.exists():shutil.rmtree(temp)
        check_version(directory)
        if cancelled():
            raise ResearchBlocked('historical_import_cancelled','资料版本导入已取消，没有发布半成品。')
        from .store import utcnow
        payload={'version_id':value['id'], 'manifest':value,
            'path':directory.relative_to(store.root).as_posix(),'account_qualified':False}
        identity='historical-data-'+value['id'];raw=canonical(payload)
        files=[(p.relative_to(store.root).as_posix(),identity,p.stat().st_size,sha_file(p)) for p in directory.iterdir() if p.is_file()]
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT kind,payload_sha256 FROM documents WHERE id=?',(identity,)).fetchone()
            if old and tuple(old)!=('historical_data',digest(raw)):
                raise ResearchBlocked('historical_import_changed','相同历史版本不能替换内容。')
            db.execute('INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)',(identity,'historical_data',utcnow(),raw.decode(),digest(raw)))
            for row in files:
                old=db.execute('SELECT owner_id,size,sha256 FROM files WHERE path=?',(row[0],)).fetchone()
                if old and tuple(old)!=row[1:]:
                    raise ResearchBlocked('historical_import_changed','相同历史版本文件不能替换内容。')
                db.execute('INSERT OR IGNORE INTO files VALUES(?,?,?,?)',row)
        return store.get_document(identity)


def search_securities(path, query, *, limit=30):
    value=check_version(path)
    target=Path(path).resolve()/value['database']['path']
    with sqlite3.connect(target.as_uri()+'?mode=ro',uri=True) as db:
        rows=db.execute('SELECT payload FROM securities WHERE provider_code LIKE ? OR security_id=? ORDER BY provider_code LIMIT ?',
                        (query+'%',query,limit)).fetchall()
    return [{'provider_code':r['provider_code'],'security_id':r['security_id'],
        'display_name_for_reference_only':r['original_provider_record']['name'],
        'listing_interval':r['venue_listing_interval'],'scope_status':r['scope_status']}
        for r in map(lambda row:json.loads(row[0]),rows)]


def require_bundle_admission(path, manifest, plan, *, for_account=False, for_compilation=False):
    """Actual import/compiler/worker boundary; a version label is not eligibility."""
    contract=plan.get('historical_data_contract')
    if contract is None:
        if (for_account or for_compilation) and manifest['id'] not in LEGACY_MANIFESTS:
            raise ResearchBlocked('historical_admission_required','新输入须先登记历史范围和数据资格；旧版资格只保留原冻结包。')
        return None
    if contract.get('schema_version') != CONTRACT or manifest.get('historical_data_file') != 'historical-data.json':
        raise ResearchBlocked('historical_admission_contract','历史范围和数据资格合同缺失。')
    raw=(Path(path)/manifest['historical_data_file']).read_bytes()
    if digest(raw) != contract.get('qualification_sha256'):
        raise ResearchBlocked('historical_admission_hash','新输入所用历史资格与登记版本不一致。')
    qualification=json.loads(raw)
    version_path=Path(path)/'historical-data-version'
    recomputed=assess(version_path,plan['selection']['security_ids'],plan['dates']['raw_start'],plan['dates']['raw_end'])
    if qualification != recomputed:
        raise ResearchBlocked('historical_admission_replay','输入中的资格不能由冻结的历史范围版本重算，拒绝使用。')
    retained=qualification['retained_scope']
    registered={sid:[r for r in retained if r['security_id']==sid] for sid in plan['selection']['security_ids']}
    allowed_codes={code for record in retained for code in record['historical_provider_addresses']}
    planned_codes=plan['selection'].get('vendor_codes')
    if (not isinstance(planned_codes,list) or not planned_codes or len(set(planned_codes))!=len(planned_codes)
        or not set(planned_codes)<=allowed_codes):
        raise ResearchBlocked('historical_admission_address','计划查询代码不属于登记的稳定身份。')
    identities=json.loads((Path(path)/manifest['identities_file']).read_bytes())
    if {r['security_id'] for r in identities}!=set(registered) or len(identities)!=len(registered):
        raise ResearchBlocked('historical_admission_identity','实际输入身份与资料资格不一致。')
    from .listing_intervals import checked_intervals
    for security in identities:
        candidates=registered[security['security_id']]
        codes={c for r in candidates for c in r['historical_provider_addresses']}
        if security['vendor_code'] not in codes:
            raise ResearchBlocked('historical_admission_address','实际原件代码与稳定身份不一致。')
        intervals=checked_intervals(security)
        actual_intervals={(i['exchange'],i['start'],i['end']) for i in intervals}
        complete_intervals={(r['venue'],r['venue_listing_interval']['start'],r['venue_listing_interval']['end']) for r in candidates}
        if actual_intervals != complete_intervals:
            raise ResearchBlocked('historical_admission_interval','输入须保留该身份全部历史上市区间，不能只选后来的市场。')
        for interval in intervals:
            matching=[r for r in candidates if r['venue']==interval['exchange']
                and r['venue_listing_interval']['start']==interval['start']
                and r['venue_listing_interval']['end']==interval['end']]
            if not matching:
                raise ResearchBlocked('historical_admission_interval','实际上市区间与历史范围不一致，须先核实身份变动。')
    if (qualification.get('schema_version') != CONTRACT or qualification.get('data_version_id') != contract.get('data_version_id')
        or qualification.get('selection') != plan['selection']['security_ids']
        or qualification.get('requested_start') != plan['dates']['raw_start']
        or qualification.get('requested_end') != plan['dates']['raw_end']):
        raise ResearchBlocked('historical_admission_scope','历史资格的证券或完整日期区间与输入计划不一致，禁止删减。')
    if qualification.get('missing'):
        raise ResearchBlocked('historical_scope_missing','历史身份或日期区间仍有缺口，不能进入计算。')
    if for_compilation:
        hard=[]
        for fact in qualification['fact_records']:
            m=fact['metrics']
            reasons=[key for key in ('boundary_conflict','possible_relisting_continuity_unresolved',
                'price_suspension_conflicts','invalid_price_dates','invalid_volume_dates','dense_conflict_dates',
                'refresh_conflict_dates','cross_source_conflict_dates','duplicate_event_dates') if m.get(key)]
            if m['benchmark_conflict_dates']:reasons.append('benchmark_conflicts')
            if not m['calendar_known']:reasons.append('calendar_denominator_unknown')
            if m['daily_missing_unexplained'] is None or m['daily_missing_unexplained']>0:reasons.append('missing_prices')
            if reasons:hard.append({'code':fact['provider_code'],'start':fact['start'],'end_exclusive':fact['end_exclusive'],'reasons':reasons})
        if not qualification['fact_records']:
            hard.append({'reason':'no_registered_interval_overlaps_requested_dates'})
        if hard:
            raise ResearchBlocked('historical_data_hard_blockers',
                '完整资料版本仍有关键缺失或冲突；不能靠在输入包中少选原件绕过：'+json.dumps(hard,ensure_ascii=False))
    if for_account:
        # Phase 1 cannot mint account approval, even by editing a JSON boolean.
        raise ResearchBlocked('historical_account_not_accepted','新资料已登记；本期未授予完整账户资格，须先完成逐项数据核验及第2期账户验收。')
    return qualification
