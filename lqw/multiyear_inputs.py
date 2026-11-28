"""Compile frozen source records into versioned, dated research capabilities.

The manifest is an evidence inventory, never an acceptance badge. Each import
replays the saved provider bytes, checks every eligible day and all event stages,
and writes the resulting coverage report alongside the snapshot.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
import re
from pathlib import Path
import shutil
import tempfile

from .akshare_provider import validate_result, replay_frozen_result
from .contracts import ResearchBlocked, decimal
from .corporate_actions import RESEARCH_VERSION, terms_hash, validate_event
from .daily_contract import WARNINGS, EVIDENCE
from .data import API_FIELDS, canonical, _normalise, write_snapshot
from .listing_intervals import checked_intervals, interval_at
from .daily_research import _file
from .ingestion import validate_collection
from .multiyear_contract import make_contract
from .multiyear_provider import PROGRAMME, digest, validate_tushare, validate_akshare, replay_akshare
from .provider_addresses import load_provider_addresses
from .share_exchange_inputs import compile_share_exchanges
from .historical_states import load_historical_states
from .dated_price_rules import load_dated_state_prices, expected_limits, check_opening_bounds, report_rule
from .store import StoreError, utcnow

VERSION = "lqw-multiyear-inputs-v1"
MARKET_PARTITION_POLICY = "bounded-market-responses-select-registered-identities-v1"
MARKET_PARTITION_LIMITS = {'daily': 6000, 'adj_factor': 6000, 'stk_limit': 5800,
                         'stock_st': 1000, 'suspend_d': 5000}


def fail(code, message):
    raise ResearchBlocked(code, message)


def day(value):
    if value is None or value == "":
        return None
    value = str(value)
    if len(value) == 8 and value.isdigit():
        value = value[:4] + "-" + value[4:6] + "-" + value[6:]
    try:
        return date.fromisoformat(value).isoformat() if len(value) == 10 else datetime.fromisoformat(value).date().isoformat()
    except (ValueError, TypeError):
        fail('multiyear_invalid_date', '日期字段含无效格式或多余内容。')


def unique(rows, key, label):
    result = {}
    for row in rows:
        identity = key(row)
        if identity in result:
            fail("multiyear_duplicate", label + "有重复记录；未自动去重。")
        result[identity] = row
    return result


def require_requested_days(sources, api, code, expected):
    covered = set()
    for source in sources.get(api, []):
        params = source.get('request', {}).get('params', {})
        if params.get('ts_code') not in (None, '', code):
            continue
        if params.get('trade_date'):
            covered.add(day(params['trade_date']))
        elif params.get('ts_code') == code and params.get('start_date') and params.get('end_date'):
            first, last = day(params['start_date']), day(params['end_date'])
            covered.update(d for d in expected if first <= d <= last)
        elif source.get('complete_market_interval') == MARKET_PARTITION_POLICY:
            first, last = day(params['start_date']), day(params['end_date'])
            covered.update(d for d in expected if first <= d <= last)
    if not set(expected) <= covered:
        fail('multiyear_request_coverage', code + api + '稀疏事件接口的实际请求未覆盖所用日期，空表不能证明没有事件。')


def select_market_rows(receipt, item, policy, registered_codes):
    """Filter only an explicitly registered, bounded all-identity request.

    The entire response stays in the bundle. Returned rows cannot define which
    identities are eligible, and empty sparse tables cannot define coverage.
    """
    selection = item.get('row_selection')
    if selection is None:
        return receipt['result']['rows'], {}
    call, result = receipt['call'], receipt['result']
    api, params = call['api'], call['params']
    if (policy != MARKET_PARTITION_POLICY or selection != 'registered_provider_codes'
            or api not in MARKET_PARTITION_LIMITS or not registered_codes
            or call.get('provider') != 'tushare' or call.get('programme_sha256') != PROGRAMME
            or call['limit'] != MARKET_PARTITION_LIMITS[api] or call['fields'] != API_FIELDS[api]
            or result.get('accepted') is not True or result.get('at_limit') is not False):
        fail('multiyear_market_partition', '全市场原件未登记用途、字段不全或仍未取完。')
    if set(params) == {'trade_date'}:
        first = last = day(params['trade_date'])
    elif api == 'suspend_d' and set(params) == {'start_date', 'end_date'}:
        first, last = day(params['start_date']), day(params['end_date'])
    else:
        fail('multiyear_market_partition', '全市场分区必须是已支持的逐日查询或完整停牌日期区间。')
    if first is None or last is None or first > last:
        fail('multiyear_market_partition', '全市场分区请求日期无效。')
    if any(not isinstance(r.get('ts_code'), str) or day(r.get('trade_date')) is None
           or not first <= day(r['trade_date']) <= last for r in result['rows']):
        fail('multiyear_market_partition', '全市场原件含无身份行或请求范围外的日期。')
    selected = [r for r in result['rows'] if r['ts_code'] in registered_codes]
    return selected, {'complete_market_interval': MARKET_PARTITION_POLICY,
        'registered_provider_codes': sorted(registered_codes), 'original_row_count': result['row_count'],
        'selected_row_count': len(selected), 'other_identity_rows_preserved_in_wire': result['row_count'] - len(selected),
        'coverage_basis': 'accepted_below_limit_no_continuation_actual_request_dates_not_returned_row_dates'}


def dated_price_limit_rule(rules, security, current, calendar, *, enabled=False):
    """Additional boards require explicit dated rules; legacy inputs stay exact."""
    if not enabled:
        if security['board'] not in {'SZ_MAIN', 'SH_MAIN'}:
            fail('multiyear_price_rule', '其他板块必须登记按日期的价格限制合同，不能默认主板10%。')
        return {"unrestricted": False, "rate": Decimal('.1'), "rule_id": None}
    matching = [r for r in rules if r["board"] == security["board"] and r.get("state") == "normal"
                and r["effective_from"] <= current <= (r.get("effective_to") or '9999-12-31')]
    if len(matching) != 1:
        fail('multiyear_price_rule', current + '价格限制规则缺失或重叠。')
    rule = matching[0]
    if rule.get('price_limit_contract') != 'dated-normal-price-limit-v1':
        fail('multiyear_price_rule', current + '未明确登记板块价格限制合同。')
    rate = decimal(rule.get('normal_price_limit_rate'))
    initial = rule.get('initial_unrestricted_sessions')
    if rate <= 0 or rate >= 1 or type(initial) is not int or not 0 <= initial <= 10:
        fail('multiyear_price_rule', current + '涨跌幅或上市初期交易日数量无效。')
    first_sessions = []
    if initial:
        if len(security.get('listing_intervals', [])) > 1:
            fail('multiyear_ipo_calendar', '多段上市身份尚未逐段核定上市初期规则的起算日，不能自动沿用首次上市日或重置。')
        if security['list_date'] < calendar[0] or security['list_date'] not in calendar:
            fail('multiyear_ipo_calendar', '计算上市初期限制必须取得上市日起真实日历，不能按已有行情行数推算。')
        first_sessions = [d for d in calendar if d >= security['list_date']][:initial]
        if len(first_sessions) != initial:
            fail('multiyear_ipo_calendar', '尚未取得全部上市初期日历。')
    return {"unrestricted": current in first_sessions, "rate": rate,
            "rule_id": rule['id'], "initial_sessions": first_sessions,
            "source_refs": rule['source_refs']}


def opening_suspension(records, current, *, timed_open_proxy=False, policy=None):
    """A bounded timed halt after 09:30 is not converted to a full-day halt."""
    if policy is not None:
        from .intraday_halts import POLICY, opening_suspension as precise_suspension
        if policy != POLICY:
            fail('multiyear_intraday_suspension', '未知的日内停牌处理合同。')
        return precise_suspension(records, current)
    full_day = False
    timing_checks = []
    for row in records:
        kind, timing = row.get('suspend_type'), row.get('suspend_timing')
        if kind not in {'S', 'R'}:
            fail('multiyear_intraday_suspension', current + '未知停复牌状态。')
        if timing is None or timing == '':
            full_day |= kind == 'S'
            continue
        if not timed_open_proxy or kind != 'S' or not isinstance(timing, str):
            fail('multiyear_intraday_suspension', current + '日内停复牌状态尚未证明开盘可用于代理成交。')
        match = re.fullmatch(r'(\d{2}:\d{2})-(\d{2}:\d{2})', timing)
        if match is None:
            fail('multiyear_intraday_suspension', current + '临停时段缺失或格式不能明确解释。')
        first, last = match.groups()
        try:
            datetime.strptime(first, '%H:%M')
            datetime.strptime(last, '%H:%M')
        except ValueError:
            fail('multiyear_intraday_suspension', current + '临停时刻无效。')
        if not '09:30' < first < last <= '15:00':
            fail('multiyear_intraday_suspension', current + '临停覆盖开盘或时段不成立，不能使用日线首笔价冒充开盘价。')
        timing_checks.append({'source_record': row, 'start': first, 'end': last,
            'opening_proxy_basis': 'explicit_halt_interval_starts_after_0930_and_complete_daily_prices_required',
            'original_opening_publication_time': None})
    return full_day, timing_checks


def reviewed_model_limits(root, manifest, sources, disposition, security, current,
                          provider_row, daily_row, previous_close, unchanged_factor,
                          has_event, suspension, price_rule):
    """Resolve only a preregistered, source-bound conflict, retaining raw values."""
    audit_raw = _file(Path(root), disposition['audit_file']).read_bytes()
    audit = json.loads(audit_raw)
    proposal = audit.get('recommended_disposition_proposal', {})
    expected_identity = (security['security_id'], security['vendor_code'], current)
    if (digest(audit_raw) != disposition.get('audit_sha256')
            or audit.get('schema_version') != 'lqw-independent-688001-rule-derived-limit-review-v1'
            or (audit.get('security_id'), audit.get('code'), audit.get('anomaly_date')) != expected_identity
            or (proposal.get('security_id'), proposal.get('code'), proposal.get('date')) != expected_identity
            or proposal.get('value_kind') != 'rule_derived_model_limit_not_supplier_limit_verified'
            or proposal.get('supplier_limits_verified') is not False
            or proposal.get('allow_other_dates_or_codes') is not False
            or proposal.get('allow_any_mismatch_without_review') is not False
            or provider_row != proposal.get('raw_wide_limit')
            or provider_row != proposal.get('raw_narrow_limit')
            or price_rule['unrestricted'] or not unchanged_factor or has_event or suspension
            or daily_row is None or previous_close is None
            or previous_close != decimal(daily_row['pre_close'])
            or previous_close != decimal(provider_row['pre_close'])
            or previous_close != decimal(proposal.get('reference_value'))):
        fail('multiyear_limit_disposition', current + '限价专项处置与原件或适用前提不一致。')
    refs = proposal.get('mandatory_binding_refs', {})
    official = {p['id']: p for p in audit.get('official_document_sources', [])}
    proofs = {p['id']: p for p in manifest.get('proofs', [])}
    if (not official or not set(official) <= set(proofs)
            or any(proofs[k]['sha256'] != v['source']['sha256'] or proofs[k]['url'] != v['url']
                   for k, v in official.items())
            or not set(official) <= set(disposition.get('source_refs', []))):
        fail('multiyear_limit_disposition', current + '限价专项处置没有绑定全部官方规则及身份原件。')
    for api, reference in refs.get('primary', {}).items():
        if not any(r['id'] == reference['receipt_id'] for r in sources.get(api, [])):
            fail('multiyear_limit_disposition', current + '专项核查引用的主原件不属于本输入。')
        bound_raw = _file(Path(root), reference['receipt']['path']).read_bytes()
        bound = json.loads(bound_raw)
        if (digest(bound_raw) != reference['receipt']['sha256']
                or bound.get('id') != reference['receipt_id'] or bound.get('call') != reference['call']
                or bound.get('call', {}).get('api') != api
                or bound.get('body_sha256') != reference['body']['sha256']
                or not any(r['id'] == bound['id'] and r['path'] == reference['receipt']['path']
                           for r in sources.get(api, []))):
            fail('multiyear_limit_disposition', current + '专项核查引用的主原件指纹变化。')
    general = refs.get('underlying_general_rules', [])
    if not general or any(p.get('id') not in proofs or proofs[p['id']]['sha256'] != p.get('sha256') for p in general):
        fail('multiyear_limit_disposition', current + '限价专项处置所依据的一般交易规则未绑定。')
    if set(refs.get('primary', {})) != {'trade_cal', 'stk_limit', 'stock_st', 'dividend', 'daily', 'adj_factor', 'namechange', 'suspend_d'}:
        fail('multiyear_limit_disposition', current + '专项核查的必要事实来源不完整。')
    narrow_ref = refs.get('narrow', {})
    narrow_raw = _file(Path(root), narrow_ref['receipt']['path']).read_bytes()
    narrow = json.loads(narrow_raw)
    if (digest(narrow_raw) != narrow_ref['receipt']['sha256'] or narrow.get('id') != narrow_ref['receipt_id']
            or narrow.get('id') != digest(canonical({k: v for k, v in narrow.items() if k != 'id'}))
            or narrow.get('call') != narrow_ref['call']):
        fail('multiyear_limit_disposition', current + '专项窄查询指纹或请求不一致。')
    validate_tushare(narrow, _file(Path(root), narrow_ref['receipt']['path']).parent, narrow['call'])
    if (not narrow['result']['accepted'] or narrow['result']['at_limit']
            or narrow['result']['rows'] != [provider_row]):
        fail('multiyear_limit_disposition', current + '专项窄查询未完整核到原冲突。')
    up = (previous_close * (1 + price_rule['rate'])).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    down = (previous_close * (1 - price_rule['rate'])).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    if (up != decimal(proposal['adopted_limit_up']) or down != decimal(proposal['adopted_limit_down'])
            or not down <= decimal(daily_row['low']) <= decimal(daily_row['high']) <= up):
        fail('multiyear_limit_disposition', current + '推导规则、报告及实际价格不相符。')
    return up, down, {'value_kind': proposal['value_kind'], 'supplier_limits_verified': False,
        'provider_row_retained': provider_row, 'adopted_up': str(up), 'adopted_down': str(down),
        'audit_file': disposition['audit_file'], 'audit_sha256': disposition['audit_sha256'],
        'original_opening_publication_known_at': None, 'source_refs': disposition['source_refs']}


def compile_rights(source, sid, code, primary, active_days, calendar, securities, first, last, input_id, *, primary_identity=None):
    """Convert source issuance stages; the election remains the frozen account policy."""
    if source is None:
        return [], []
    lookup = code if primary_identity is None else primary_identity
    call = source.get('call', {})
    if call.get('function') != 'stock_allotment_cninfo' or call.get('params', {}).get('symbol') != code[:6]:
        fail('multiyear_rights_source', '配股来源接口或证券范围不一致。')
    params = call['params']
    if not params.get('start_date') or not params.get('end_date') or not day(params['start_date']) <= first <= last <= day(params['end_date']):
        fail('multiyear_rights_source', '配股补充接口的实际请求未覆盖评价区间。')
    records = unique(source['rows'], lambda r: day(r.get('除权基准日')), '实际配股')
    events, checks = [], []
    for ex, row in sorted(records.items(), key=lambda p: p[0] or ''):
        if ex is None:
            fail('multiyear_rights_missing', '配股原件缺除权日期，不能静默删除。')
        required = ('公告日期', '股权登记日', '配股缴款起始日', '配股缴款截止日', '配股上市日', '配股价格', '配股比例', '实际配股数量')
        if any(row.get(k) is None or row.get(k) == '' for k in required) or row.get('证券代码') != code[:6] or row.get('股票类别') != 'A股':
            fail('multiyear_rights_missing', ex + '配股关键条款或股种缺失。')
        announced, record, sub_start, sub_end, listing = (day(row[k]) for k in required[:5])
        if min(record, sub_start, ex, listing) > last or max(record, sub_start, ex, listing) < first:
            continue
        ratio, price = decimal(row['配股比例']) / 10, decimal(row['配股价格'])
        if (not announced < record < sub_start <= sub_end < ex <= listing
                or ratio <= 0 or price <= 0 or decimal(row['实际配股数量']) <= 0
                or any(d <= calendar[-1] and d not in active_days for d in (record, sub_start, sub_end, ex))
                or (listing <= calendar[-1] and listing not in calendar)):
            fail('multiyear_rights_conflict', ex + '实际配股时序、认购比例或实施结果不成立。')
        listing_announced = day(row.get('上市公告日期'))
        if listing_announced is not None and listing_announced > listing:
            fail('multiyear_rights_conflict', ex + '已记录股份上市公告晚于实际可交易日。')
        prior = [d for d in active_days if d < ex and (lookup, d) in primary['daily']]
        actual = primary['daily'].get((lookup, ex), {}).get('pre_close')
        if ex <= last and (not prior or actual is None):
            fail('multiyear_rights_reference', ex + '缺少配股前原价或除权日参考价。')
        previous_close = decimal(primary['daily'][lookup, prior[-1]]['close']) if ex <= last else None
        reference = ((previous_close + price * ratio) / (1 + ratio)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) if previous_close is not None else None
        if ex <= last and reference != decimal(actual):
            fail('multiyear_rights_reference', ex + '配股条款与实际除权参考不一致，需要独立核对，不改比例迁就价格。')
        stages = {}
        for phase, effective, terms in (
                ('registration', record, {}),
                ('subscription', sub_start, {'shares_per_old_share': str(ratio), 'subscription_price': str(price)}),
                ('entitlement', ex, {'reference_price': str(reference)} if reference is not None else {}),
                ('share_listing', listing, {})):
            stages[phase] = {'date': effective, 'known_at': None, 'publication_date_evidence': announced if phase != 'share_listing' else listing_announced,
                'model_available_at': effective + ('T15:00:00+08:00' if phase == 'registration' else 'T09:30:00+08:00'),
                'source_refs': [input_id, 'akshare/stock_allotment_cninfo'], 'terms': terms, 'terms_sha256': terms_hash(terms)}
        event = {'schema_version': RESEARCH_VERSION, 'id': sid + '/rights_issue/' + ex, 'security_id': sid, 'kind': 'rights_issue', 'stages': stages}
        validate_event(event, securities=securities, calendar=calendar, allow_research=True)
        events.append(event)
        checks.append({'security_id': sid, 'kind': 'rights_issue', 'ex_date': ex, 'source': row,
            'units': {'配股比例': 'shares_per_10_old_shares', '配股价格': 'CNY_per_new_share', '实际配股数量': 'ten_thousand_shares_not_personal_subscription_ratio'},
            'subscription_window': [sub_start, sub_end], 'model_election_date': sub_start,
            'reference_check': {'status': 'exact' if reference is not None else 'future_stage_not_applied',
                'previous_close_date': prior[-1] if reference is not None else None, 'previous_close': str(previous_close) if previous_close is not None else None,
                'calculated': str(reference) if reference is not None else None, 'actual': str(decimal(actual)) if reference is not None else None},
            'evidence_boundary': 'AKShare补充配股条款；实际发行总量与个人认购比例分开保存；原始盘中公开时刻未核实。'})
    return events, checks


def check_bundle(path):
    root = Path(path).resolve()
    manifest = json.loads(_file(root, "manifest.json").read_bytes())
    if manifest.get("schema_version") != VERSION or manifest.get("id") != digest(canonical({k: v for k, v in manifest.items() if k != "id"})):
        fail("multiyear_input_manifest", "多年输入清单内容与指纹不一致。")
    declared = {"manifest.json"}
    for item in manifest["files"]:
        file = _file(root, item["path"])
        if item["path"] in declared or file.stat().st_size != item["bytes"] or digest(file.read_bytes()) != item["sha256"]:
            fail("multiyear_input_file", "多年输入原件缺失、重复或被修改。")
        declared.add(item["path"])
    if {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} != declared:
        fail("multiyear_input_file", "多年输入目录与冻结清单不一致。")
    contract = make_contract(json.loads(_file(root, manifest["plan_file"]).read_bytes()))
    identities = json.loads(_file(root, manifest["identities_file"]).read_bytes())
    addresses = load_provider_addresses(root, manifest, contract['plan'], identities)
    partition_policy = contract['plan'].get('market_partition_policy')
    if partition_policy not in (None, MARKET_PARTITION_POLICY):
        fail('multiyear_market_partition', '未知全市场原件选择规则。')
    registered_codes = addresses.registered_codes if addresses else {sec['vendor_code'] for sec in identities}
    if partition_policy is not None:
        planned = contract['plan']['selection']
        for field in ('security_ids', 'vendor_codes'):
            values = planned.get(field)
            if (not isinstance(values, list) or not values or
                    any(not isinstance(value, str) or not value for value in values) or
                    len(set(values)) != len(values)):
                fail('multiyear_market_partition', '全市场分区的计划身份及渠道代码必须明确、非空且不得重复。')
        if ((addresses is None and len(registered_codes) != len(identities))
                or len({sec['security_id'] for sec in identities}) != len(identities)
                or {sec['security_id'] for sec in identities} != set(planned['security_ids'])
                or registered_codes != set(planned['vendor_codes'])):
            fail('multiyear_market_partition', '全市场分区所选身份及渠道代码必须等于预先登记的完整集合。')
    raw, sources = defaultdict(list), defaultdict(list)
    selected_market_partitions = 0
    for item in manifest["primary"]:
        receipt = json.loads(_file(root, item["path"]).read_bytes())
        if receipt.get("id") != digest(canonical({k: v for k, v in receipt.items() if k != "id"})):
            fail("multiyear_primary_hash", "主数据回执内容被修改。")
        validate_tushare(receipt, root / item["body_root"], receipt["call"])
        if receipt["result"]["at_limit"]:
            fail("multiyear_primary_truncated", "主接口达到返回上限，须分区补取后再使用。")
        api = receipt["call"]["api"]
        selected, selection_evidence = select_market_rows(receipt, item, partition_policy, registered_codes)
        if addresses:
            row_refs = addresses.bind_receipt(receipt, selected, market_selected=bool(selection_evidence))
            if row_refs is not None:
                selection_evidence['provider_address_row_refs'] = [
                    {**ref, 'receipt_path': item['path']} for ref in row_refs]
        selected_market_partitions += int('complete_market_interval' in selection_evidence)
        raw[api].extend(selected)
        sources[api].append({"path": item["path"], "captured_at": receipt["finished_at"],
                             "request": receipt["call"], "wire_bytes_retained": True, "id": receipt["id"], **selection_evidence})
    if partition_policy is not None and not selected_market_partitions:
        fail('multiyear_market_partition', '声明了全市场分区规则但没有使用任何已登记分区。')
    if addresses:
        addresses.finish_requests()
        if manifest.get('legacy_primary'):
            fail('provider_address_contract', '新地址合同必须保留可重放主回执，不接受旧版仅字段表。')
    for item in manifest.get("legacy_primary", []):
        collection = validate_collection(root / item["workspace"], item["collection_id"])
        import pyarrow.parquet as pq
        directory = root / item["workspace"] / "collections" / collection["id"]
        accepted = {r["receipt_id"] for r in collection["metadata"]["requests"] if r["status"] == "completed"}
        for file in collection["files"]:
            if file["table"] not in item["tables"]:
                continue
            for record in pq.ParquetFile(directory / file["path"]).read().to_pylist():
                if record["receipt_id"] in accepted:
                    raw[file["table"]].append(json.loads(record["record_json"]))
        for api in item["tables"]:
            sources[api].append({"collection_id": collection["id"], "wire_bytes_retained": False,
                                 "evidence_boundary": "旧采集保留字段表与HTTP响应指纹，未保留可重解码的完整HTTP正文。"})
    secondary = {}
    for item in manifest["secondary"]:
        value = json.loads(_file(root, item["path"]).read_bytes())
        if item["format"] == "legacy_akshare":
            validate_result(value, root / item["body_root"])
            replay_frozen_result(value, root / item["body_root"])
        else:
            validate_akshare(value, root / item["body_root"])
            replay_akshare(value, root / item["body_root"])
        if value["status"] != "success" or value["call"]["function"] != item["function"] or value["call"]["params"] != item["params"]:
            fail("multiyear_secondary_scope", "核对渠道接口、请求范围或返回状态不符合冻结用途。")
        if item["purpose"] in secondary:
            fail("multiyear_secondary_duplicate", "同一核对用途不能事后选择多个版本。")
        secondary[item["purpose"]] = value
    rules = json.loads(_file(root, manifest["rules_file"]).read_bytes())
    new_state_fields = {'price_provision', 'state_execution_contract', 'buy_admission',
                        'daily_buy_limit', 'daily_buy_limit_source_refs'}
    if (any(rule.get('price_limit_contract') == 'dated-state-price-limit-v1'
            or new_state_fields.intersection(rule) for rule in rules)
            and contract['plan'].get('market_rule_contract') != 'dated-state-price-limit-v1'):
        fail('multiyear_price_rule', '状态价格或准入规则不能脱离新版研究计划回退成旧普通股规则。')
    for proof in manifest.get("proofs", []):
        if digest(_file(root, proof["path"]).read_bytes()) != proof["sha256"] or not proof.get("url") or not proof.get("meaning"):
            fail("multiyear_rule_source", "制度原件、来源或适用说明不完整。")
    refs = {p["id"] for p in manifest.get("proofs", [])}
    if any(not set(rule.get("source_refs", [])) <= refs or not rule.get("source_refs") for rule in rules):
        fail("multiyear_rule_source", "每条制度须关联冻结的具体原件。")
    states = load_historical_states(root, manifest, contract['plan'], identities, rules, sources, raw, addresses)
    load_dated_state_prices(root, manifest, contract['plan'], identities, rules, states)
    return manifest, contract, raw, sources, secondary, identities, rules


def compile_inputs(path):
    return _compile_checked(path, check_bundle(path))


def _compile_checked(path, checked):
    manifest, contract, raw, sources, secondary, identities, rules = checked
    plan = contract["plan"]
    from .historical_data import require_bundle_admission
    data_admission = require_bundle_admission(path, manifest, plan, for_compilation=True)
    addresses = load_provider_addresses(Path(path).resolve(), manifest, plan, identities)
    if addresses:
        addresses.bind_checked_sources(sources)
    original_raw = raw
    states = load_historical_states(Path(path).resolve(), manifest, plan, identities, rules, sources, raw, addresses)
    state_prices = load_dated_state_prices(Path(path).resolve(), manifest, plan, identities, rules, states)
    start, end = plan["dates"]["raw_start"], plan["dates"]["raw_end"]
    evaluation_start, evaluation_end = plan["dates"]["evaluation_start"], plan["dates"]["evaluation_end"]
    securities = unique(identities, lambda r: r["security_id"], "证券身份")
    intervals = {sid: checked_intervals(sec) for sid, sec in securities.items()}
    dated_limits = plan.get('market_rule_contract') == 'dated-normal-price-limit-v1'
    if plan.get('market_rule_contract') not in (None, 'dated-normal-price-limit-v1', 'dated-state-price-limit-v1'):
        fail('multiyear_price_rule', '未知的价格限制合同。')
    from .intraday_halts import POLICY as PRECISE_HALT_POLICY, OPENING_POLICY, opening_state
    halt_policy = plan.get('intraday_halt_policy')
    timed_open_proxy = halt_policy in ('explicit_interval_after_open_with_complete_daily_prices', PRECISE_HALT_POLICY)
    if halt_policy not in (None, 'explicit_interval_after_open_with_complete_daily_prices', PRECISE_HALT_POLICY, OPENING_POLICY):
        fail('multiyear_intraday_suspension', '未知的日内停牌处理合同。')
    if set(securities) != set(plan["selection"]["security_ids"]):
        fail("multiyear_identity_scope", "实际输入身份与登记范围不一致，不能静默删减。")
    factor_dispositions = unique(manifest.get('reviewed_factor_dispositions', []), lambda p: (p['security_id'], day(p['date'])), '因子专项处置')
    if any(sid not in securities for sid, _ in factor_dispositions):
        fail('multiyear_adjustment_disposition', '因子专项处置包含范围外身份。')
    limit_dispositions = unique(manifest.get('reviewed_limit_dispositions', []),
                                lambda p: (p['security_id'], day(p['date'])), '限价专项处置')
    registered_dispositions = plan.get('reviewed_model_limit_policy', [])
    if (registered_dispositions != manifest.get('reviewed_limit_dispositions', [])
            or any(sid not in securities for sid, _ in limit_dispositions)
            or (limit_dispositions and not dated_limits)):
        fail('multiyear_limit_disposition', '限价专项处置未在本研究计划逐项登记。')
    used_limit_dispositions = set()
    calendars = {}
    for exchange in {r['exchange'] for rows in intervals.values() for r in rows} | {"SSE"}:
        all_rows = unique([r for r in raw["trade_cal"] if r["exchange"] == exchange], lambda r: day(r["cal_date"]), "交易日历")
        rows = {d: r for d, r in all_rows.items() if start <= d <= end}
        expected = {(date.fromisoformat(start) + timedelta(days=i)).isoformat() for i in range((date.fromisoformat(end) - date.fromisoformat(start)).days + 1)}
        if set(rows) != expected or any(type(r["is_open"]) is not int or r["is_open"] not in {0, 1} for r in rows.values()):
            fail("multiyear_calendar", "交易日历没有覆盖完整自然日或状态未知。")
        calendars[exchange] = sorted(d for d, r in rows.items() if r["is_open"])
    days = calendars["SSE"]
    if any(ds != days for ds in calendars.values()):
        fail("multiyear_exchange_calendar", "各所实际交易日存在差异，须先支持对应日期账户，不能取交集。")
    akdays = sorted(day(r["trade_date"]) for r in secondary.get("calendar", {}).get("rows", []) if start <= day(r["trade_date"]) <= end)
    if 'calendar' in secondary and akdays != days:
        fail("multiyear_calendar", "两个渠道的交易日历不一致。")
    if not days or days[-1] != evaluation_end:
        fail("multiyear_end", "登记终点不是主渠道实际返回的交易日。")
    if addresses:
        raw = addresses.logical_rows(raw, sources)
    identity_key = (lambda row: row.get('security_id', row['ts_code'])) if addresses else (lambda row: row['ts_code'])
    primary = {api: unique(raw[api], lambda r: (identity_key(r), day(r["trade_date"])), api)
               for api in ("daily", "adj_factor", "stk_limit", "index_daily", "stock_st")}
    suspensions = defaultdict(list)
    for r in raw["suspend_d"]:
        suspensions[identity_key(r), day(r["trade_date"])].append(r)
    if len({canonical(r) for r in raw["suspend_d"]}) != len(raw["suspend_d"]):
        fail("multiyear_suspend_duplicate", "停复牌原记录重复。")
    index_code = plan["benchmarks"][0]["code"]
    akindex = unique([r for r in secondary.get("benchmark", {}).get("rows", []) if start <= day(r["date"]) <= end], lambda r: day(r["date"]), "核对基准")
    benchmark, benchmark_checks = [], []
    for d in days:
        t, a = primary["index_daily"].get((index_code, d)), akindex.get(d)
        if t is None:
            fail("multiyear_benchmark", d + "基准缺日。")
        price, other = decimal(t["close"]), decimal(a["close"]) if a is not None else None
        if price <= 0 or (other is not None and (other <= 0 or abs(price - other) > decimal(plan["cross_source_precision"]["index_close_abs_points"]))):
            fail("multiyear_benchmark", d + "两渠道基准冲突。")
        benchmark.append({"date": d, "close": str(price), "known_at": None})
        benchmark_checks.append({"date": d, "primary": str(price), "secondary": str(other) if other is not None else None,
                                 "difference": str(price - other) if other is not None else None,
                                 "status": "compared" if a is not None else "primary_only_supplement_missing"})
    evaluation_days = [d for d in days if evaluation_start <= d <= evaluation_end]
    baseline_date = days[days.index(evaluation_days[0]) - 1]
    if plan["benchmarks"][0]["base_date"] != baseline_date:
        fail("multiyear_benchmark_base", "登记基准起算日与真实上一交易日不一致。")
    bars, checks, events, event_checks, aliases, yearly, warnings = [], [], [], [], [], [], list(WARNINGS)
    precision = plan["cross_source_precision"]
    for sid, sec in securities.items():
        code = sec["vendor_code"]
        lookup = sid if addresses else code
        if sec.get("interval_status") != "reviewed" or sec["exchange"] not in calendars:
            fail("multiyear_identity_unresolved", sid + "上市区间或交易所尚未核对。")
        master = [r for r in raw["stock_basic"] if identity_key(r) == lookup]
        if len(master) != 1 or day(master[0]["list_date"]) != sec["list_date"] or day(master[0].get("delist_date")) != sec.get("delist_date"):
            fail("multiyear_identity", sid + "主表与历史身份区间冲突。")
        names = [r for r in raw["namechange"] if identity_key(r) == lookup]
        if not names:
            fail("multiyear_name_history", sid + "历史名称资料缺失。")
        if sec["exchange"] == "SZSE" and all(k in secondary for k in ('identity/master', 'identity/names')):
            amaster = [r for r in secondary["identity/master"]["rows"] if r["A股代码"] == code[:6]]
            anames = [r for r in secondary["identity/names"]["rows"] if r["证券代码"] == code[:6]]
            changes = {(day(r["start_date"]), r["name"]) for r in names if start <= day(r["start_date"]) <= end}
            actual_changes = {(day(r["变更日期"]), r["变更后简称"]) for r in anames if start <= day(r["变更日期"]) <= end}
            if len(amaster) != 1 or day(amaster[0]["A股上市日期"]) != sec["list_date"] or changes != actual_changes:
                fail("multiyear_identity_crosscheck", sid + "两渠道上市日期或期间更名记录不一致。")
        second = secondary.get("prices/" + sid)
        if second is not None and second["call"]["params"].get("adjust") != "":
            fail("multiyear_adjusted_price", "核对渠道必须为未复权行情。")
        price_rows = unique(second["rows"] if second is not None else [], lambda r: day(r.get("date", r.get("日期"))), "核对渠道股票日线")
        active_days = [d for d in days if interval_at(intervals[sid], d) is not None]
        if states:
            states.validate_security(sid, active_days, names,
                                     [r for r in raw['stock_st'] if identity_key(r) == lookup])
        rights, rights_checks = compile_rights(secondary.get('rights/' + sid), sid, code, primary, active_days,
            days, securities, evaluation_start, evaluation_end, 'multiyear-input-' + manifest['id'], primary_identity=lookup)
        rights_dates = {e['stages']['entitlement']['date'] for e in rights if evaluation_start <= e['stages']['entitlement']['date'] <= evaluation_end}
        events.extend(rights)
        event_checks.extend(rights_checks)
        if addresses:
            addresses.require_sparse_days('stock_st', sid, [d for d in active_days if d >= evaluation_start])
            addresses.require_sparse_days('suspend_d', sid, active_days)
        else:
            require_requested_days(sources, 'stock_st', code, [d for d in active_days if d >= evaluation_start])
            require_requested_days(sources, 'suspend_d', code, active_days)
        distribution_dates = {day(r['ex_date']) for r in raw['dividend'] if identity_key(r) == lookup and r.get('div_proc') == '实施' and r.get('ex_date')} | rights_dates
        count_by_year = defaultdict(lambda: defaultdict(int))
        for ex in rights_dates:
            count_by_year[ex[:4]]['implemented_rights_issues'] += 1
        last_close = last_factor = None
        for d in active_days:
            current_interval = interval_at(intervals[sid], d)
            dated_security = {**sec, 'board': current_interval['board'], 'exchange': current_interval['exchange']}
            by = count_by_year[d[:4]]
            by["eligible_exchange_days"] += 1
            by["evaluation_days"] += int(d >= evaluation_start)
            matching_names = [r for r in names if day(r["start_date"]) <= d and (not r.get("end_date") or d <= day(r["end_date"]))]
            if len(matching_names) != 1:
                fail("multiyear_name_history", d + sid + "名称区间缺失或重叠。")
            historical_name = matching_names[0]["name"]
            risk_by_name = "ST" in historical_name.upper() or "退" in historical_name
            state_row = primary["stock_st"].get((lookup, d))
            if states:
                explicit_state = states.at(sid, d)
            elif risk_by_name or state_row is not None:
                fail("multiyear_state_rules", d + sid + "风险状态需要相应规则，本份规则不能按普通状态运行。")
            key = lookup, d
            t, a, limit, factor = primary["daily"].get(key), price_rows.get(d), primary["stk_limit"].get(key), primary["adj_factor"].get(key)
            suspension = suspensions.get(key, [])
            opening_details = opening_state(suspension, d) if halt_policy == OPENING_POLICY else None
            if opening_details is not None:
                suspended, timing_checks = opening_details['full_day_suspended'], opening_details['checks']
            else:
                suspended, timing_checks = opening_suspension(suspension, d, timed_open_proxy=timed_open_proxy,
                    policy=halt_policy if halt_policy == PRECISE_HALT_POLICY else None)
            if (t is None) != suspended or (suspended and (a is not None or any(r["suspend_type"] == "R" for r in suspension))):
                fail("multiyear_suspension_conflict", d + "行情缺口、两渠道及停牌记录不一致。")
            if factor is None or decimal(factor["adj_factor"]) <= 0:
                fail("multiyear_factor", d + "缺少正数复权因子核对原件。")
            up = down = previous = None
            reference_disposition = None
            model_limit_disposition = None
            if state_prices:
                price_rule = state_prices.at(sid, d, calendars[dated_security['exchange']])
            elif dated_limits and d < evaluation_start:
                price_rule = {'unrestricted': False, 'rate': None, 'rule_id': None,
                              'source_refs': [], 'execution_eligibility': 'warmup_only_no_execution'}
            else:
                price_rule = dated_price_limit_rule(rules, dated_security, d, calendars[dated_security['exchange']], enabled=dated_limits)
            if d >= evaluation_start or state_prices:
                if limit is None:
                    fail("multiyear_limits", d + "缺少执行期间限价。")
                up, down = decimal(limit["up_limit"]), decimal(limit["down_limit"])
                previous = decimal(limit["pre_close"]) if limit.get("pre_close") is not None else None
                if previous is None or previous <= 0:
                    if t is not None and t.get("pre_close") is not None and decimal(t["pre_close"]) > 0:
                        previous = decimal(t["pre_close"])
                        reference_disposition = {"raw_limit_pre_close": limit.get("pre_close"), "selected": str(previous),
                                                 "source": "same_day_tushare_daily_pre_close", "purpose": "validate_limits_only"}
                    elif suspended and last_close is not None and last_factor == decimal(factor["adj_factor"]):
                        previous = last_close
                        reference_disposition = {"raw_limit_pre_close": limit.get("pre_close"), "selected": str(previous),
                                                 "source": "last_actual_close_with_unchanged_factor_during_confirmed_suspension", "purpose": "validate_limits_only"}
                    else:
                        fail("multiyear_limit_reference", d + "缺少可核对的限价基数。")
                if price_rule['unrestricted']:
                    up = down = None
                elif state_prices:
                    if (up, down) != expected_limits(price_rule, previous):
                        fail('multiyear_limits', d + '供应商限价与当日状态、原始事件及独立基数的规则不一致。')
                elif (up != (previous * (1 + price_rule['rate'])).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
                        or down != (previous * (1 - price_rule['rate'])).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)):
                    disposition = limit_dispositions.get((sid, d))
                    if disposition is None:
                        fail("multiyear_limits", d + "限价与已登记当日板块规则不一致，须解决原件冲突。")
                    up, down, model_limit_disposition = reviewed_model_limits(path, manifest, sources,
                        disposition, sec, d, limit, t, last_close,
                        last_factor == decimal(factor['adj_factor']), d in distribution_dates,
                        suspension, price_rule)
                    used_limit_dispositions.add((sid, d))
                by["limit_rows"] += 1
            values = {f: None for f in ("open", "high", "low", "close", "volume", "amount")}
            comparison = {"date": d, "security_id": sid, "historical_name": historical_name, "suspended": suspended,
                          "suspension_records": suspension, "primary": t, "secondary": a, "differences": {}}
            comparison["limit_reference_disposition"] = reference_disposition
            if dated_limits:
                comparison['dated_price_limit_rule'] = {**price_rule,
                    'rate': str(price_rule['rate']) if price_rule['rate'] is not None else None, 'provider_row_retained': limit}
                comparison['limit_value_kind'] = ('warmup_price_only_not_execution_limits' if d < evaluation_start
                    else 'explicit_dated_ipo_unrestricted' if price_rule['unrestricted']
                    else 'rule_derived_model_limit_not_supplier_limit_verified' if model_limit_disposition
                    else 'provider_limit_matched_dated_rule')
            if state_prices:
                comparison['dated_price_limit_rule'] = {**report_rule(price_rule), 'provider_row_retained': limit}
                comparison['historical_state_interval_id'] = explicit_state['id']
                comparison['limit_value_kind'] = ('explicit_dated_state_event_unrestricted' if price_rule['unrestricted']
                    else 'provider_limit_matched_dated_state_rule')
            if model_limit_disposition:
                comparison['reviewed_model_limit_disposition'] = model_limit_disposition
            if timing_checks:
                comparison['intraday_halt_checks'] = timing_checks
            if opening_details is not None:
                comparison['opening_state'] = opening_details
            if not suspended:
                if last_close is not None and d not in distribution_dates and decimal(t['pre_close']) != last_close:
                    fail('multiyear_unexplained_reference', d + '未登记权益事件，昨收却未接前次实际收盘，可能遗漏事件或价格存在冲突。')
                sina = second is not None and second["call"]["function"] == "stock_zh_a_daily"
                for field, cn in (("open", "开盘"), ("high", "最高"), ("low", "最低"), ("close", "收盘")):
                    x, y = decimal(t[field]), decimal(a[field if sina else cn]) if a is not None else None
                    if x <= 0 or x % Decimal('.01') or (y is not None and (y <= 0 or y % Decimal('.01') or abs(x - y) > decimal(precision["ohlc_abs_cny"]))):
                        fail("multiyear_price_conflict", d + "原始价格缺失、单位错误或实质冲突。")
                    values[field] = str(x)
                    comparison["differences"][field] = str(x - y) if y is not None else None
                volume = decimal(t["vol"]) * 100
                other_volume = (decimal(a["volume"]) if sina else decimal(a["成交量"]) * 100) if a is not None else None
                if volume <= 0 or volume != volume.to_integral_value() or (other_volume is not None and (other_volume <= 0 or abs(volume - other_volume) > decimal(precision["shares_abs"]))):
                    fail("multiyear_volume_conflict", d + "前日成交量单位或两渠道数据冲突，无法冻结规模上限。")
                amount = decimal(t["amount"]) * 1000
                other_amount = decimal(a["amount" if sina else "成交额"]) if a is not None else None
                if amount <= 0 or (other_amount is not None and other_amount <= 0):
                    fail("multiyear_amount_missing", d + "成交额缺失或非正。")
                values["volume"] = str(volume)
                comparison["differences"].update(volume_shares=str(volume - other_volume) if other_volume is not None else None,
                                                  amount_cny=str(amount - other_amount) if other_amount is not None else None)
                comparison['supplement_status'] = 'compared' if a is not None else 'primary_only_supplement_missing'
                if other_amount is None:
                    values['amount'] = str(amount)
                    comparison['amount_status'] = 'primary_only_supplement_missing'
                elif abs(amount - other_amount) <= decimal(precision["amount_abs_cny"]):
                    values["amount"] = str(amount)
                    comparison["amount_status"] = "within_registered_absolute_tolerance"
                else:
                    # Do not widen a tolerance after observing differences. This
                    # field is withheld from strategy inputs; original values and
                    # failed checks remain in the report. Only price strategies
                    # whose sizing uses shares (not turnover value) are allowed.
                    comparison["amount_status"] = "conflict_retained_field_excluded_not_used_by_accepted_strategy"
                    by["amount_conflicts_not_qualified"] += 1
                if (d >= evaluation_start or state_prices) and limit is not None and (previous != decimal(t["pre_close"]) or (not price_rule['unrestricted'] and not down <= decimal(t["low"]) <= decimal(t["high"]) <= up)):
                    fail("multiyear_price_limit_conflict", d + "原始价格、昨收基数及限价冲突。")
                if state_prices:
                    check_opening_bounds(price_rule, t)
                by["primary_price_rows"] += 1
                by["secondary_price_rows"] += int(a is not None)
                by['primary_only_price_rows'] += int(a is None)
                last_close = decimal(t["close"])
            else:
                by["verified_missing_bar_with_full_day_suspension"] += 1
            bars.append({"date": d, "security_id": sid, **values, "limit_up": str(up) if up is not None else None,
                         "limit_down": str(down) if down is not None else None, "suspended": suspended, "state": "normal",
                         "state_basis": "dated_normal_name_plus_no_returned_ST_event_plus_normal_dated_limits",
                         "historical_name": historical_name, "known_at": None, "opening_state_known_at": None,
                         "price_limits_known_at": None, "model_available_at": d + "T15:00:00+08:00",
                         "source_refs": ["multiyear-input-" + manifest["id"]]})
            if sec.get('listing_intervals') is not None:
                bars[-1]['board'] = current_interval['board']
            if addresses:
                bars[-1]['market_code'] = addresses.market_code(sid, d)
            if dated_limits:
                bars[-1]['price_limit_status'] = ('warmup_only' if d < evaluation_start
                    else 'unrestricted' if price_rule['unrestricted'] else 'limited')
                bars[-1]['price_limit_rule_id'] = price_rule['rule_id']
                bars[-1]['limit_value_kind'] = comparison['limit_value_kind']
            if state_prices:
                bars[-1].update(state=explicit_state['state'],
                    state_basis='explicit_source_bound_state_interval_and_complete_supplier_observations',
                    historical_state_interval_id=explicit_state['id'],
                    price_limit_status='unrestricted' if price_rule['unrestricted'] else 'limited',
                    price_limit_rule_id=price_rule['rule_id'], limit_value_kind=comparison['limit_value_kind'],
                    opening_order_policy=price_rule['opening_order_policy'])
            if timing_checks:
                bars[-1]['intraday_halt_records'] = suspension
            if opening_details is not None:
                bars[-1].update(opening_blocked=opening_details['opening_blocked'], opening_state_records=suspension)
            checks.append(comparison)
            last_factor = decimal(factor["adj_factor"])
        unexpected = {d for (c, d) in primary["daily"] if c == lookup} - set(active_days)
        if unexpected or set(price_rows) - set(active_days):
            fail("multiyear_price_scope", sid + "行情包含非交易日或身份范围外记录，不能删除掩盖。")
        for r in raw["dividend"]:
            if identity_key(r) == lookup and r.get("div_proc") == "实施" and not r.get("ex_date"):
                if any(r.get(k) and evaluation_start <= day(r[k]) <= end for k in ("record_date", "pay_date", "imp_ann_date", "ann_date")):
                    fail("multiyear_event_missing", "范围相关的实施事件缺除权日期，不能先筛掉再当作不存在。")
        implemented = unique([r for r in raw["dividend"] if identity_key(r) == lookup and r.get("div_proc") == "实施"
                              and r.get("ex_date") and evaluation_start <= day(r["ex_date"])
                              and (day(r.get('record_date')) or day(r['ex_date'])) <= end], lambda r: day(r["ex_date"]), "实施分配")
        akdiv = unique([r for r in secondary.get("dividends/" + sid, {}).get("rows", []) if r.get("除权除息日")
                       and evaluation_start <= day(r["除权除息日"])
                       and (day(r.get('股权登记日')) or day(r['除权除息日'])) <= end], lambda r: day(r["除权除息日"]), "核对渠道实施分配")
        if "dividends/" + sid in secondary and set(implemented) != set(akdiv):
            fail("multiyear_event_coverage", sid + "两个渠道的实施事件日期不一致。")
        factor_jumps = []
        for before, after in zip(active_days, active_days[1:]):
            old, new = (decimal(primary["adj_factor"][lookup, d]["adj_factor"]) for d in (before, after))
            if after >= evaluation_start and new != old:
                factor_jumps.append(after)
        dispositions = {d: p for (identity, d), p in factor_dispositions.items() if identity == sid}
        if (set(factor_jumps) != {d for d in implemented if d <= evaluation_end} | rights_dates | set(dispositions)
                or set(implemented) & set(dispositions) or rights_dates & (set(implemented) | set(dispositions))):
            fail("multiyear_unexplained_adjustment", sid + "复权因子变化日与已登记实际权益事件不一致；未把未明除权当成无事件。")
        for d, disposition in dispositions.items():
            before = active_days[active_days.index(d) - 1]
            expected = {'factor_before': str(decimal(primary['adj_factor'][lookup, before]['adj_factor'])),
                        'factor_after': str(decimal(primary['adj_factor'][lookup, d]['adj_factor'])),
                        'prior_close': str(decimal(primary['daily'][lookup, before]['close'])),
                        'current_pre_close': str(decimal(primary['daily'][lookup, d]['pre_close']))}
            if (disposition.get('observed') != expected or expected['prior_close'] != expected['current_pre_close']
                    or disposition.get('capability') != 'raw_price_account_only_factor_not_qualified'
                    or not disposition.get('source_refs') or not set(disposition['source_refs']) <= {p['id'] for p in manifest['proofs']}
                    or not disposition.get('audit_file') or digest(_file(Path(path), disposition['audit_file']).read_bytes()) != disposition.get('audit_sha256')):
                fail('multiyear_adjustment_disposition', '因子异常专项核查与原件、日期或适用能力不一致。')
            audit = json.loads(_file(Path(path), disposition['audit_file']).read_bytes())
            proofs = {p['id']: p for p in manifest['proofs']}
            official = {p['id']: p for p in audit.get('official_document_sources', [])}
            audit_checks = audit.get('checks', {})
            if (audit.get('schema_version') != 'lqw-independent-factor-anomaly-audit-v1'
                    or audit.get('security_id') != sid or audit.get('vendor_code') != code or audit.get('anomaly_date') != d
                    or audit_checks.get('factor_previous') != expected['factor_before'] or audit_checks.get('factor_current') != expected['factor_after']
                    or audit_checks.get('previous_close_equals_daily_preclose') is not True
                    or audit_checks.get('same_day_ohlc_exact') is not True
                    or any(ref not in official or any(official[ref].get(k) != proofs[ref].get(k) for k in ('sha256', 'url')) for ref in disposition['source_refs'])
                    or not audit.get('issuer_report_facts')
                    or audit.get('disposition', {}).get('recommended_record_type') != 'reviewed_specific_unexplained_factor_change_with_independent_ordinary_share_event_evidence'):
                fail('multiyear_adjustment_audit_binding', '专项报告内容未核对到当前身份、日期、原因子与发行人原件，不能挪用别项审查。')
            observed_rows = audit.get('primary_window', {}).get('daily', [])
            if not any(day(r.get('trade_date')) == before and decimal(r.get('close')) == decimal(expected['prior_close']) for r in observed_rows) or not any(
                    day(r.get('trade_date')) == d and decimal(r.get('pre_close')) == decimal(expected['current_pre_close']) for r in observed_rows):
                fail('multiyear_adjustment_audit_binding', '专项报告的前收观测值与本次原件不一致。')
        for ex, row in sorted(implemented.items()):
            required = ("cash_div_tax", "stk_div", "record_date", "pay_date", "imp_ann_date")
            if any(row.get(k) is None or row.get(k) == '' for k in required):
                fail("multiyear_event_missing", ex + "实施分配缺少关键条款。")
            other = akdiv.get(ex)
            cash, bonus = decimal(row["cash_div_tax"]), decimal(row["stk_div"])
            acash = decimal(other["现金分红-现金分红比例"] or 0) / 10 if other is not None else None
            abonus = decimal(other["送转股份-送转总比例"] or 0) / 10 if other is not None else None
            record, payment, listing, announced = (day(row.get(k)) for k in ("record_date", "pay_date", "div_listdate", "imp_ann_date"))
            if ((other is not None and (abs(cash - acash) > decimal(precision["cash_dividend_per_share_abs"]) or bonus != abonus
                    or record != day(other["股权登记日"]) or other["方案进度"] != "实施分配"))
                    or cash < 0 or bonus < 0 or not announced < record < ex <= payment or (bonus and (not listing or listing < ex))
                    or record not in active_days or (payment <= end and payment not in days) or (bonus and listing <= end and listing not in days)):
                fail("multiyear_event_conflict", ex + "现金、送转数量或实施阶段日期不一致。")
            before = [d for d in active_days if d < ex and (lookup, d) in primary['daily']][-1] if ex <= end else None
            reference = ((decimal(primary['daily'][lookup, before]['close']) - cash) / (1 + bonus)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) if before is not None else None
            actual_reference = primary['daily'].get((lookup, ex), primary['stk_limit'].get((lookup, ex), {})).get('pre_close') if ex <= end else None
            if ex <= end and (actual_reference is None or reference != decimal(actual_reference)):
                fail('multiyear_ex_reference', ex + '实际权益与未复权除权参考价不一致，可能有单位错误或未处理事件。')
            stages = {}
            terms = {"retained_ratio": "1", "bonus_ratio": str(bonus), "cash_per_old_share": str(cash)}
            for phase, effective, phase_terms in (("registration", record, {}), ("entitlement", ex, terms),
                    *(([("cash_payment", payment, {})]) if cash else []),
                    *(([("share_listing", listing, {})]) if bonus else [])):
                stages[phase] = {"date": effective, "known_at": None, "publication_date_evidence": announced,
                    "model_available_at": effective + ("T15:00:00+08:00" if phase == "registration" else "T09:30:00+08:00"),
                    "source_refs": ["multiyear-input-" + manifest["id"], "tushare/dividend"] + (["akshare/stock_fhps_detail_em"] if other is not None else []),
                    "terms": phase_terms, "terms_sha256": terms_hash(phase_terms)}
            event = {"schema_version": RESEARCH_VERSION, "id": sid + "/distribution/" + ex, "security_id": sid,
                     "kind": "distribution", "stages": stages}
            validate_event(event, securities=securities, calendar=days, allow_research=True)
            events.append(event)
            event_checks.append({"security_id": sid, "ex_date": ex, "primary": row, "secondary": other,
                "matched": ["record_date", "ex_date", "cash_per_old_share", "bonus_ratio", "implemented_stage"] if other is not None else [],
                'ex_reference': {'previous_close_date': before, 'calculated': str(reference) if reference is not None else None, 'actual': str(actual_reference) if actual_reference is not None else None},
                "single_source_fields": ["payment_date", "share_listing_date"], "unknown_historical_timestamp": None})
            if ex <= end:
                count_by_year[ex[:4]]["implemented_distributions"] += 1
                count_by_year[ex[:4]]["bonus_distributions"] += int(bonus > 0)
        for year, counts in sorted(count_by_year.items()):
            yearly.append({"year": int(year), "security_id": sid, **dict(counts),
                           "purpose": "evaluation" if year >= evaluation_start[:4] else "warmup_only",
                           "identity": "dated_name_and_listing_checked", "vintage": "current_frozen_historical_data",
                           "risk_status": "corroborated_name_limits_primary_ST_query_not_original_publication_verified"})
        if not addresses:
            aliases.append({"security_id": sid, "code": code, "effective_from": sec["list_date"], "effective_to": sec.get("delist_date")})
    if addresses:
        aliases = addresses.aliases
    exchange_events, exchange_checks = compile_share_exchanges(path, manifest, plan, identities, days, bars)
    events.extend(exchange_events)
    event_checks.extend(exchange_checks)
    if exchange_events:
        from .conversion_claim import validate_plan_events
        validate_plan_events(plan, events, through_date=days[-1])
    allowed_codes = addresses.registered_codes if addresses else {s["vendor_code"] for s in securities.values()}
    if used_limit_dispositions != set(limit_dispositions):
        fail('multiyear_limit_disposition', '存在未实际使用的限价处置，不能让旧豁免静默遗留。')
    if any(r.get("ts_code") not in allowed_codes for api in ("daily", "adj_factor", "stk_limit", "stock_st", "suspend_d", "namechange", "dividend") for r in original_raw[api]):
        fail("multiyear_extra_identity", "主数据包含登记范围外证券，须明确用途后另建输入包。")
    report = {"status": "passed_for_declared_price_strategies", "data_quality": "automatically_checked",
        "historical_evidence": contract["historical_evidence"], "execution_assumptions": contract["assumptions"],
        "calendar_days": len(days), "evaluation_days": len(evaluation_days), "last_verified_closed_day": days[-1],
        "benchmark_base_date": baseline_date, "price_comparisons": checks, "benchmark_comparisons": benchmark_checks,
        "corporate_action_comparisons": event_checks, "year_security_coverage": yearly,
        "raw_counts_preserved": {k: len(v) for k, v in original_raw.items()}, "primary_sources": dict(sources),
        "identities": identities, "historical_names": original_raw["namechange"], "raw_event_dispositions": original_raw["dividend"],
        "field_capabilities": {"ohlc_and_share_volume": "qualified", "turnover_amount": "conflicting_rows_withheld_not_strategy_input",
            'adjustment_factor': 'not_strategy_input_unexplained_dispositions_retained',
            "individual_tax_account": "not_supported", "historical_original_vintage": "not_verified"},
        "source_independence": "Tushare与AKShare渠道交叉，不保证其上游完全独立。",
        'source_priority_policy': plan.get('source_priority_policy'),
        'supplements_present': sorted(secondary), 'reviewed_factor_dispositions': manifest.get('reviewed_factor_dispositions', []),
        "unresolved": ["部分早期成交额超过已登记绝对差，原数及失败检查保留；未向策略提供该字段，所有依赖该字段的计算仍不支持。",
                       "派息日及股份可交易日目前主要来自Tushare日期条款，未伪称两个渠道逐字段独立核实。"],
        "hard_errors": [], "limitations": warnings,
        "overall_historical_market_goal_complete": False}
    if addresses:
        report['provider_address_lineage'] = {'contract': plan['identity_address_contract'],
            'historical_market_aliases': aliases, 'query_addresses': sorted(addresses.registered_codes),
            'stable_identity_count': len(securities), 'logical_row_counts': {k: len(v) for k, v in raw.items()},
            'logical_observations': {api: rows for api, rows in raw.items()
                                     if rows and 'provider_address_lineage' in rows[0]},
            'original_rows_retained': True, 'qualification_granted_by_address_mapping': False}
    if states:
        report['historical_states'] = states.report()
        report['dated_state_price_rules'] = state_prices.report()
        report['field_capabilities']['historical_state'] = 'explicit_source_bound_intervals_unknown_original_publication_time'
        report['field_capabilities']['price_limits'] = 'dated_state_and_original_event_rules_with_raw_provider_values_retained'
        report['unresolved'].append('状态起点与发行价来自冻结原件的明确解释；本程序不自动认证 PDF 语义，且不证明原始公开时点或真实订单成交。')
    if exchange_events:
        report['share_exchange_sources'] = exchange_checks
        report['field_capabilities']['share_exchange'] = 'explicit_source_bound_stages_with_fractional_positions_blocked_unless_account_allocation_proved'
        warnings.append('换股按已登记原件条款分阶段处理；零碎股无实际分配证据时阻断，待换股请求权与可卖股份分别记账。')
    if dated_limits:
        report['reviewed_model_limit_dispositions'] = manifest.get('reviewed_limit_dispositions', [])
        report['field_capabilities']['price_limits'] = 'dated_rules_with_field_provenance_reviewed_model_derivations_retained'
        report['unresolved'] = ['当前取得的历史资料未证明原始发布版本；日线开盘价用于已声明代理成交，不证明真实订单可成交。',
            '股票价格、成交股数、状态及权益中的单源字段逐项保留，未宣称双渠道全部核实。']
        if any(r.get('amount_conflicts_not_qualified', 0) for r in yearly):
            report['unresolved'].append('成交额存在保留的来源冲突；未向策略提供这些字段。')
    if plan.get('market_partition_policy') is not None:
        report['market_partition_selection'] = {'policy': plan['market_partition_policy'],
            'identities_from_preregistered_plan': sorted(securities),
            'full_responses_preserved': True, 'other_identity_rows_not_strategy_inputs': True,
            'does_not_grant_full_market_qualification': True}
    if limit_dispositions:
        disclosure = '已登记日期的供应商限价仍有原始冲突；按冻结官方规则推导的模型值单列，不宣称供应商原数或原始开盘发布版本已验证。'
        report['unresolved'].append(disclosure)
        warnings.append(disclosure)
    if timed_open_proxy:
        warnings.append('明确在09:30之后开始、日线完整的盘中临停保留为开盘价代理输入；不证明历史订单成交或临停原始公开时点。')
    snapshot = {"evidence": EVIDENCE, "daily_research": contract, "price_basis": "raw", "volume_unit": "shares",
        "calendar": days, "securities": identities, "aliases": aliases, "bars": bars, "benchmark": benchmark,
        "benchmark_kind": "price_index", "corporate_actions": events, "rules": rules,
        "quality": {"complete": True, "validated_contracts": ["identity", "calendar", "raw_prices", "phased_corporate_actions", "dated_rules", "model_timing"],
                    "multiyear_report_sha256": digest(canonical(report))},
        "source": {"daily_input_id": "multiyear-input-" + manifest["id"], "input_manifest_sha256": manifest["id"], "input_kind": VERSION},
        "warnings": warnings, "coverage": {"start_date": start, "end_date": end, "securities": len(securities), "trading_days": len(days),
                                            "complete": True, "scope": plan["selection"]["scope_kind"]}}
    if data_admission is not None:
        report.update(status='input_compiled_pending_account_acceptance', data_input_ready=True,
            account_qualified=False, historical_data_version_id=data_admission['data_version_id'],
            historical_admission_sha256=plan['historical_data_contract']['qualification_sha256'])
        snapshot['quality'].update(complete=False, data_input_ready=True, account_qualified=False,
            multiyear_report_sha256=digest(canonical(report)))
        snapshot['source']['historical_data_version_id'] = data_admission['data_version_id']
    return _normalise(snapshot), report


def import_and_normalize(store, path):
    manifest, contract, *_ = check_bundle(path)
    from .historical_data import require_bundle_admission
    # Exact old accepted packages retain their contract; edited/new packages
    # cannot opt out of the new data-qualification boundary.
    require_bundle_admission(path, manifest, contract['plan'],
        for_account=contract['plan'].get('historical_data_contract') is None)
    identity = "multiyear-input-" + manifest["id"]
    directory = store.root / "daily-inputs" / manifest["id"]
    with store.freeze():
        directory.parent.mkdir(exist_ok=True)
        if not directory.exists():
            temporary = Path(tempfile.mkdtemp(prefix=".multiyear-", dir=directory.parent))
            try:
                shutil.copytree(path, temporary, dirs_exist_ok=True)
                check_bundle(temporary)
                temporary.rename(directory)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
        check_bundle(directory)
        payload = {"manifest_id": manifest["id"], "schema_version": VERSION}
        files = [(p.relative_to(store.root).as_posix(), identity, p.stat().st_size, digest(p.read_bytes()))
                 for p in sorted(directory.rglob("*")) if p.is_file()]
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
            if old and tuple(old) != ("daily_input", digest(canonical(payload))):
                raise StoreError("多年输入登记冲突。")
            db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)", (identity, "daily_input", utcnow(), canonical(payload).decode(), digest(canonical(payload))))
            for f in files:
                old = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (f[0],)).fetchone()
                if old and tuple(old) != f[1:]:
                    raise StoreError("多年输入原件登记冲突。")
                db.execute("INSERT OR IGNORE INTO files VALUES(?,?,?,?)", f)
        try:
            snapshot, report = compile_inputs(directory)
        except ResearchBlocked as exc:
            if contract['plan'].get('historical_data_contract') is None:
                raise
            failure = store.add_document('historical_compilation', {'daily_input_id':identity,
                'data_version_id':contract['plan']['historical_data_contract']['data_version_id'],
                'selection':contract['plan']['selection']['security_ids'],
                'requested_start':contract['plan']['dates']['raw_start'],
                'requested_end':contract['plan']['dates']['raw_end'],
                'status':'blocked','data_input_ready':False,'account_qualified':False,
                'blocker':{'code':exc.code,'message':str(exc)},'full_bundle_originals_checked':True})
            return {'status':'blocked','daily_input_id':identity,'compilation_id':failure['id'],
                    'data_input_ready':False,'account_qualified':False,'blocker':failure['blocker']}
        written = write_snapshot(store.root / "snapshots", snapshot)
        report_id = "daily-quality-" + digest(canonical(report))
        report_payload = {"snapshot_id": written["id"], "daily_input_id": identity, "report": report}
        published = store.publish_snapshot_files(written["id"], related_document=(report_id, "daily_quality", report_payload))
        return {"status": "data_ready_account_blocked" if report.get('account_qualified') is False else "completed",
                "snapshot_id": published["id"], "quality_id": report_id, "daily_input_id": identity,
                **({'data_input_ready':True,'account_qualified':False} if report.get('account_qualified') is False else {})}


def require_qualification(store, metadata, *, purpose):
    if purpose not in {"backtest", "replay"}:
        fail("multiyear_purpose", "当前资料只验收确定性日频回测及复算，未验收拟合、统计结论或自动交易。")
    source = metadata.get("source", {})
    doc = store.get_document(source.get("daily_input_id"))
    if doc.get("kind") != "daily_input" or doc.get("schema_version") != VERSION:
        fail("multiyear_input_document", "多年输入原件没有登记。")
    from .historical_data import require_bundle_admission
    directory = store.root / "daily-inputs" / doc["manifest_id"]
    checked = check_bundle(directory)
    manifest, contract, *_ = checked
    require_bundle_admission(directory, manifest, contract['plan'], for_account=True)
    expected, report = _compile_checked(directory, checked)
    actual_id = (metadata.get("snapshot_id") or metadata.get("id") or "").removeprefix("snapshot-")
    if digest(canonical(expected)) != actual_id:
        fail("multiyear_qualification", "快照无法由冻结原件与计划重新生成，未授予研究资格。")
