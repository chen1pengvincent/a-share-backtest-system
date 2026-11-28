"""Explicit pending conversion rights; unknown registration is never invented."""
from copy import deepcopy
from datetime import datetime

from .contracts import ResearchBlocked, decimal, iso_date
from .data import canonical

VERSION = 'nontradable-conversion-claim-v1'
ROLE = 'nontradable_conversion_claim_recognition'
VALUATION = 'last_known_target_close_then_observed_target_close_research'


def fail(message):
    raise ResearchBlocked('conversion_claim_contract', message)


def checked_metadata(value, event=None):
    fields = {'schema_version', 'date_role', 'recognition_date', 'actual_registration_date',
              'registration_completed_by', 'completion_date_role', 'completion_publication_date', 'valuation'}
    if (type(value) is not dict or set(value) != fields or value['schema_version'] != VERSION
            or value['date_role'] != ROLE or value['actual_registration_date'] is not None
            or value['completion_date_role'] != 'confirmation_received_upper_bound'):
        fail('待换股权益须明确为不可交易请求权，实际登记日未知；收证日期只作完成上界。')
    recognition = iso_date(value['recognition_date'])
    completed = iso_date(value['registration_completed_by'])
    publication = iso_date(value['completion_publication_date'])
    valuation = value['valuation']
    if (type(valuation) is not dict or set(valuation) != {'method', 'initial_price_date', 'initial_price'}
            or valuation['method'] != VALUATION or decimal(valuation['initial_price']) <= 0
            or iso_date(valuation['initial_price_date']) >= recognition
            or not recognition <= completed <= publication):
        fail('待换股权益估值须单独登记历史已知目标收盘价，不能把换股定价当作市场价格。')
    if event is not None:
        if (event['kind'] != 'share_exchange'
                or event['stages']['entitlement']['date'] != recognition
                or event['stages']['share_listing']['date'] < publication
                or decimal(event['stages']['entitlement']['terms']['reference_price']) != decimal(valuation['initial_price'])):
            fail('待换股研究节点、可交易日期或参考价与分阶段条款不一致。')
    return deepcopy(value)


def checked_plan(plan):
    version = plan.get('share_exchange_claim_contract')
    claims = plan.get('share_exchange_transition_claims')
    if version is None and claims is None:
        return None
    if (version != VERSION or plan.get('share_exchange_contract') != 'source-bound-share-exchange-v1'
            or type(claims) is not dict or not claims
            or any(type(key) is not str or not key for key in claims)):
        fail('待换股请求权必须逐事件登记在研究计划内，不能改名为已到股份。')
    return {key: checked_metadata(value) for key, value in claims.items()}


def validate_plan_events(plan, events, *, through_date=None):
    declared = checked_plan(plan)
    actual = {event['id']: checked_metadata(event['transition_claim'], event)
              for event in events if 'transition_claim' in event}
    if canonical(declared or {}) != canonical(actual):
        fail('分阶段换股与计划登记的请求权角色不一致，缺少角色不能降级为普通换股。')
    for conversion in events:
        if 'transition_claim' not in conversion:
            continue
        target = conversion['stages']['entitlement']['terms']['target_security_id']
        first = conversion['transition_claim']['recognition_date']
        last = conversion['stages']['share_listing']['date']
        for action in events:
            if action.get('security_id') != target:
                continue
            dates = [stage['date'] for stage in action.get('stages', {}).values()]
            dates += [action[field] for field in ('record_date', 'ex_date', 'pay_date', 'tradable_date') if action.get(field) is not None]
            if any(first <= iso_date(day) < last and (through_date is None or day <= through_date) for day in dates):
                fail('待换股期间承接证券另有权益事件；本版未核定请求权如何参加该权益，不能按零持仓跳过。')
    return declared


def check_initial_market_reference(metadata, target, bars):
    if bars is None:
        fail('待换股估值没有目标证券完整历史行情，不能以公告换股价代替。')
    before = [row for row in bars if row.get('security_id') == target
              and row['date'] < metadata['recognition_date'] and row.get('close') is not None]
    if not before:
        fail('待换股估值缺少确认日前已知的目标证券收盘价。')
    row = max(before, key=lambda item: item['date'])
    valuation = metadata['valuation']
    if (row['date'] != valuation['initial_price_date']
            or decimal(row['close']) != decimal(valuation['initial_price'])):
        fail('待换股参考价不是确认日前最近一次已核对的目标收盘价。')
    cutoff = datetime.fromisoformat(metadata['recognition_date'] + 'T09:30:00+08:00')
    for field in ('known_at', 'model_available_at'):
        if row.get(field) is not None:
            try:
                timestamp = datetime.fromisoformat(row[field].replace('Z', '+00:00'))
                if timestamp.tzinfo is None or timestamp > cutoff:
                    fail('待换股参考价在权益确认时尚不可用，不能借用未来发布的价格。')
            except (TypeError, ValueError, AttributeError):
                fail('待换股参考价的可用时点无效。')
    return deepcopy(row)


class MarketReferenceAudit:
    """Retains at most one historical price per conversion, including streaming."""
    def __init__(self, events, end_date):
        self.targets = {}
        for event in events:
            if 'transition_claim' in event:
                metadata = checked_metadata(event['transition_claim'], event)
                if metadata['recognition_date'] > end_date:
                    continue
                target = event['stages']['entitlement']['terms']['target_security_id']
                self.targets.setdefault(target, []).append([metadata, None])

    def observe(self, row):
        for candidate in self.targets.get(row['security_id'], []):
            metadata, previous = candidate
            if (row['date'] < metadata['recognition_date'] and row.get('close') is not None
                    and (previous is None or row['date'] > previous['date'])):
                candidate[1] = row

    def finish(self):
        for target, candidates in self.targets.items():
            for metadata, row in candidates:
                check_initial_market_reference(metadata, target, [] if row is None else [row])
