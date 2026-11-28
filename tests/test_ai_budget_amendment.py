from copy import deepcopy
import json
import pytest

from lqw.ai_budget import (AIError, Budget, ANCHOR_SERVICE, ANCHOR_ACCOUNT, LIMIT,
                           REQUEST_LIMIT_AUTHORIZATION, RESERVE)
from lqw.store import canonical, digest
from test_ai import FakeVault


@pytest.fixture
def budget(tmp_path):
    b=Budget(FakeVault());b.initialize(tmp_path/'budget');return b


def add(budget):
    with budget.session() as session:
        attempt=budget.reserve(session,purpose='synthetic_test',payload_sha256='x',price_evidence={})
        budget.settle(session,attempt,usage={'prompt_tokens':1,'completion_tokens':1,'total_tokens':2},status='validated')


def test_explicit_amendment_preserves_attempts_charges_anchor_and_key_reference(budget):
    for _ in range(4):add(budget)
    before=budget.summary()
    with budget.session() as (_,_,value): policy=deepcopy(value['policy'])
    amended=budget.amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)
    assert amended['request_limit']==50 and amended['request_count']==4
    assert amended['attempts']==before['attempts']
    assert amended['charged_upper_bound_cny']==before['charged_upper_bound_cny']
    with budget.session() as (_,_,value):
        assert value['policy']['credential_account']==policy['credential_account']
        assert value['policy']['created_at']==policy['created_at']
        assert value['policy']['limit_nanos']==LIMIT
        assert value['policy']['request_limit_amendment']['attempts_sha256_before']==digest(before['attempts'])
    anchor=budget.vault.get(ANCHOR_SERVICE,ANCHOR_ACCOUNT)
    assert budget.amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)==amended
    assert budget.vault.get(ANCHOR_SERVICE,ANCHOR_ACCOUNT)==anchor
    assert Budget(budget.vault).summary()['request_limit']==50


def test_legacy_grant_stays_twenty_until_explicit_amendment(budget):
    assert Budget(budget.vault).summary()['request_limit']==20
    for _ in range(20):add(budget)
    with pytest.raises(AIError,match='20'):add(budget)
    budget.amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)
    for _ in range(30):add(budget)
    with pytest.raises(AIError,match='50'):add(budget)
    assert budget.summary()['request_count']==50


def test_amendment_never_relaxes_money_or_reopens_closed_round(budget):
    budget.amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)
    for _ in range(4):
        with budget.session() as s:budget.reserve(s,purpose='failed',payload_sha256='x',price_evidence={})
    with pytest.raises(AIError) as e:add(budget)
    assert e.value.code=='AI_BUDGET_LIMIT'
    assert budget.summary()['charged_upper_bound_cny']==f'{RESERVE*4/1e9:.9f}'
    budget.close()
    with pytest.raises(AIError) as e:budget.amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)
    assert e.value.code=='AI_ROUND_CLOSED'


@pytest.mark.parametrize('authorization',[None,'',True,'680253235','other'])
def test_unrecorded_authorization_cannot_change_grant(budget,authorization):
    before=budget.summary()
    with pytest.raises(AIError):budget.amend_request_limit(authorization)
    assert budget.summary()==before


def test_concurrent_amendment_obeys_existing_lock(budget):
    with budget.session():
        with pytest.raises(AIError) as e:Budget(budget.vault).amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)
        assert e.value.code=='AI_BUSY'
    assert budget.summary()['request_limit']==20


def test_anchor_write_failure_retains_ledger_and_blocks_without_reset(budget):
    add(budget)
    original=budget.vault.put
    budget.vault.put=lambda *a,**kw: (_ for _ in ()).throw(AIError('AI_KEYCHAIN_WRITE','failed'))
    with pytest.raises(AIError):budget.amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)
    budget.vault.put=original
    with pytest.raises(AIError) as e:budget.summary()
    assert e.value.code=='AI_BUDGET_ROLLBACK'
    with pytest.raises(AIError):budget.amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)


@pytest.mark.parametrize('change',[
    {'max_requests':51}, {'max_requests':True}, {'limit_nanos':LIMIT+1},
    {'max_requests':50}, {'request_limit_amendment':{}},
])
def test_policy_tampering_is_rejected_even_when_test_anchor_is_recomputed(budget,change):
    with budget.session() as s:
        s[2]['policy'].update(change);budget._save(*s)
    with pytest.raises(AIError):budget.summary()


def test_amendment_cannot_hide_or_rewrite_prior_charge(budget):
    add(budget);budget.amend_request_limit(REQUEST_LIMIT_AUTHORIZATION)
    with budget.session() as s:
        s[2]['attempts'][0]['charged_nanos']=0;budget._save(*s)
    with pytest.raises(AIError):budget.summary()
