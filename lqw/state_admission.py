"""Explicit research admission assumptions and executed daily buy accounting."""
from copy import deepcopy

from .contracts import ResearchBlocked, integer

STATE_CONTRACT = 'explicit-state-intervals-v1'
POLICY_VERSION = 'lqw-state-admission-research-policy-v1'
RULE_CONTRACT = 'dated-state-admission-v1'
STATES = {'normal', 'risk_warning', 'delisting'}


def fail(message):
    raise ResearchBlocked('state_admission_contract', message)


def checked_policy(plan):
    state_contract = plan.get('historical_state_contract')
    policy = plan.get('state_admission_policy')
    if state_contract is None and policy is None and plan.get('market_rule_contract') != 'dated-state-price-limit-v1':
        return None
    if (state_contract != STATE_CONTRACT
            or plan.get('market_rule_contract') != 'dated-state-price-limit-v1'
            or type(policy) is not dict
            or set(policy) != {'schema_version', 'scope', 'evidence_kind', 'risk_warning', 'delisting'}
            or policy['schema_version'] != POLICY_VERSION
            or policy['scope'] != 'single_simulated_investor_all_accounts_no_external_trades'
            or policy['evidence_kind'] != 'explicit_research_assumption_not_verified_personal_eligibility'):
        fail('历史状态计划必须分别登记买入准入假设，以及同一模拟投资者无账户外交易的边界。')
    for state in ('risk_warning', 'delisting'):
        value = policy[state]
        keys = {'buy', 'risk_disclosure'} | ({'experience_and_assets'} if state == 'delisting' else set())
        if (type(value) is not dict or set(value) != keys
                or value['buy'] not in ('allow', 'reject')
                or value['risk_disclosure'] not in ('assumed_signed', 'not_assumed')):
            fail('风险警示与退市整理必须分别明确买入和风险揭示书假设。')
        if state == 'delisting' and value['experience_and_assets'] not in ('assumed_eligible', 'not_assumed'):
            fail('退市整理的交易经验和资产条件必须明确为研究假设，不能由模拟现金推断。')
        if value['buy'] == 'allow' and (value['risk_disclosure'] != 'assumed_signed'
                or (state == 'delisting' and value['experience_and_assets'] != 'assumed_eligible')):
            fail('未明确假设满足相应准入条件的研究计划不能允许该状态买入。')
    return deepcopy(policy)


def checked_rule_fields(row):
    """Rule values are dated and source-bound by the input compiler."""
    fields = {'state_execution_contract', 'buy_admission', 'daily_buy_limit', 'daily_buy_limit_source_refs'}
    if not fields.intersection(row):
        return None, None, ()
    if (not fields <= row.keys() or row['state_execution_contract'] != RULE_CONTRACT
            or row.get('state') not in ('risk_warning', 'delisting')
            or row['buy_admission'] != row['state']):
        fail('状态交易规则必须明确版本、对应状态、准入类别和每日买入上限。')
    cap = row['daily_buy_limit']
    refs = row['daily_buy_limit_source_refs']
    if cap is not None and (type(cap) is not int or cap <= 0):
        fail('每日累计买入上限必须为正整股数或明确无此上限。')
    if (type(refs) is not list or any(type(ref) is not str or not ref for ref in refs)
            or len(refs) != len(set(refs))
            or any(ref not in row.get('source_refs', []) for ref in refs)
            or (cap is not None and not refs) or (cap is None and refs)):
        fail('每日买入上限必须关联本条已登记规则来源，不能自动套用其他状态的限制。')
    if row['state'] == 'risk_warning' and cap is None:
        fail('本版风险警示股票交易规则必须明确每日累计买入上限。')
    return row['buy_admission'], cap, tuple(refs)


def require_state_rule(state, rule):
    if type(state) is not str or state not in STATES:
        fail('历史证券状态不在已实现范围内。')
    if state != 'normal' and rule.buy_admission != state:
        fail('风险警示或退市整理缺少对应状态的显式交易准入规则。')
    if state == 'normal' and rule.buy_admission is not None:
        fail('普通状态不能套用风险警示或退市整理的交易准入规则。')


class StateBuyGuard:
    """Counts successful buys; sell executions and rejected orders do not offset it."""
    def __init__(self, policy):
        self.policy = policy
        self.day = None
        self.bought = {}

    def _day(self, day):
        if self.day is not None and day < self.day:
            fail('每日买入累计不能倒退到过去日期。')
        if day != self.day:
            self.day, self.bought = day, {}

    def reason(self, day, sid, side, quantity, state, rule):
        self._day(day)
        require_state_rule(state, rule)
        if side != 'buy':
            return None
        if state != 'normal' and self.policy[state]['buy'] != 'allow':
            return state + '_buy_not_assumed_eligible'
        if rule.daily_buy_limit is not None and self.bought.get(sid, 0) + quantity > rule.daily_buy_limit:
            return 'investor_daily_buy_limit'
        return None

    def record_fill(self, day, sid, side, quantity):
        self._day(day)
        if side == 'buy':
            self.bought[sid] = self.bought.get(sid, 0) + integer(quantity, 'filled_quantity', 1)
