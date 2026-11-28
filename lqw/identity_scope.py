"""Keep strategy candidates separate from identities needed for inherited equity."""
from .contracts import ResearchBlocked
from .data import canonical
import hashlib

VERSION = 'strategy-and-supporting-identities-v1'
ELECTIONS = {'decline_cash_option_share_conversion_only', 'mandatory_conversion_without_cash_option'}


def fail(message):
    raise ResearchBlocked('supporting_identity_scope', message)


def _identities(value, *, allow_empty=False):
    if (type(value) is not list or (not value and not allow_empty)
            or any(type(item) is not str or not item for item in value)
            or len(value) != len(set(value))):
        fail('证券范围必须是明确、无重复的稳定身份列表。')
    return set(value)


def strategy_identities(plan):
    selection = plan.get('selection', {})
    if type(selection) is not dict:
        fail('证券选择范围必须为明确登记的对象。')
    version = plan.get('identity_scope_contract')
    scope_fields = {'strategy_security_ids', 'supporting_security_ids', 'supporting_holdings_policy'}
    extra = scope_fields & selection.keys()
    if version is None and not extra:
        return set(selection.get('security_ids', []))
    if (version != VERSION or extra != scope_fields
            or plan.get('share_exchange_contract') != 'source-bound-share-exchange-v1'
            or selection.get('supporting_holdings_policy') != 'existing_strategy_rebalance_may_liquidate_no_new_buy'):
        fail('承接股份的附属身份必须显式登记换股合同、策略范围和已有持仓处置规则。')
    all_ids = _identities(selection.get('security_ids'))
    selected = _identities(selection.get('strategy_security_ids'))
    supporting = _identities(selection.get('supporting_security_ids'), allow_empty=True)
    if selected & supporting or selected | supporting != all_ids:
        fail('策略身份和附属身份必须互不重叠，合计等于完整资料范围。')
    return selected


def validate_supporting_events(plan, events):
    selected = strategy_identities(plan)
    conversions = [event for event in events if event.get('kind') == 'share_exchange']
    version = plan.get('share_exchange_contract')
    hashes = plan.get('share_exchange_event_sha256')
    elections = plan.get('share_exchange_cash_elections')
    if version is not None or hashes is not None or elections is not None:
        if (version != 'source-bound-share-exchange-v1' or type(hashes) is not dict or not hashes
                or type(elections) is not dict or set(elections) != set(hashes)
                or set(hashes) != {event['id'] for event in conversions}):
            fail('换股必须在计划中逐事件绑定完整条款指纹和现金选择政策，不能删掉角色后降级。')
        for event in conversions:
            election = elections[event['id']]
            if (type(election) is not str or election not in ELECTIONS
                    or event.get('conversion_election') != election
                    or hashes[event['id']] != hashlib.sha256(canonical(event)).hexdigest()):
                fail('换股事件、过渡权益角色或现金选择与预先冻结的计划不一致。')
    elif any('conversion_election' in event for event in conversions):
        fail('新的换股现金选择字段不能脱离来源换股合同。')
    if plan.get('identity_scope_contract') is None:
        return
    all_ids = set(plan['selection']['security_ids'])
    edges = {}
    for event in events:
        if event.get('kind') != 'share_exchange':
            continue
        source = event.get('security_id')
        target = event.get('stages', {}).get('entitlement', {}).get('terms', {}).get('target_security_id')
        if (type(source) is not str or type(target) is not str or source not in all_ids
                or target not in all_ids or source == target or source in edges):
            fail('换股必须连接两个已登记的不同身份，同一原身份不能重复灭失。')
        edges[source] = target
    for source in edges:
        seen = set()
        current = source
        while current in edges:
            if current in seen:
                fail('换股身份不能形成循环，或把原证券改名后重复产生股份。')
            seen.add(current)
            current = edges[current]
    reached = set(selected)
    while True:
        expanded = reached | {target for source, target in edges.items() if source in reached}
        if expanded == reached:
            break
        reached = expanded
    if reached != all_ids:
        fail('附属身份必须能沿已登记的真实换股条款从策略身份到达，不能静默加入无关证券。')
