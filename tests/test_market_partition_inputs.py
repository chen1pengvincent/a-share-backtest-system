"""Whole-market responses cannot change the preregistered identity universe."""
from copy import deepcopy
import pytest
from lqw.contracts import ResearchBlocked
from lqw.data import API_FIELDS
from lqw.multiyear_provider import PROGRAMME
from lqw.multiyear_inputs import MARKET_PARTITION_POLICY, select_market_rows, require_requested_days
from tests.component_compile import compile_component_inputs as compile_inputs
from tests.market_bundle_fixture import build, change_doc, SID, CODE, OTHER, DAYS


def receipt():
    return {'call': {'api': 'suspend_d', 'provider': 'tushare', 'programme_sha256': PROGRAMME,
        'fields': API_FIELDS['suspend_d'], 'limit': 5000,
        'params': {'start_date': '20170103', 'end_date': '20170105'}},
        'result': {'accepted': True, 'at_limit': False, 'row_count': 2, 'rows': [
            {'ts_code': '000001.SZ', 'trade_date': '20170103', 'suspend_type': 'S', 'suspend_timing': None},
            {'ts_code': '600000.SH', 'trade_date': '20170104', 'suspend_type': 'S', 'suspend_timing': None}]}}


def selected(value, codes=None, policy=MARKET_PARTITION_POLICY):
    return select_market_rows(value, {'row_selection': 'registered_provider_codes'}, policy,
                              {'000001.SZ'} if codes is None else codes)


def test_explicit_market_selection_preserves_other_identity_rows_in_original():
    original = receipt()
    before = deepcopy(original)
    rows, evidence = selected(original)
    assert [row['ts_code'] for row in rows] == ['000001.SZ']
    assert original == before
    assert evidence['original_row_count'] == 2
    assert evidence['selected_row_count'] == evidence['other_identity_rows_preserved_in_wire'] == 1
    source = {'request': original['call'], **evidence}
    # Query coverage includes an empty event day; it is not inferred from rows.
    require_requested_days({'suspend_d': [source]}, 'suspend_d', '000001.SZ', ['2017-01-03', '2017-01-04', '2017-01-05'])
    with pytest.raises(ResearchBlocked):
        require_requested_days({'suspend_d': [source]}, 'suspend_d', '000001.SZ', ['2017-01-06'])


def test_empty_market_partition_retains_request_denominator():
    original = receipt()
    original['result'].update(rows=[], row_count=0)
    rows, evidence = selected(original)
    assert rows == [] and evidence['selected_row_count'] == 0
    require_requested_days({'suspend_d': [{'request': original['call'], **evidence}]},
                           'suspend_d', '000001.SZ', ['2017-01-03', '2017-01-05'])
    with pytest.raises(ResearchBlocked):
        require_requested_days({'suspend_d': [{'request': original['call']}]},
                               'suspend_d', '000001.SZ', ['2017-01-03'])


@pytest.mark.parametrize('target,key,value', [
    ('result','at_limit',True), ('result','accepted',False), ('call','limit',6000),
    ('call','fields','ts_code,trade_date'), ('call','provider','unknown'),
    ('call','programme_sha256','wrong'), ('call','params',{'ts_code':'000001.SZ','start_date':'20170103','end_date':'20170105'}),
    ('call','params',{'start_date':'20170105','end_date':'20170103'}),
    ('call','params',{'start_date':'20170103'}),
    ('call','params',{'start_date':'20170103','end_date':'20170105','offset':100}),
])
def test_partial_or_differently_scoped_market_request_cannot_authorize_coverage(target,key,value):
    original = receipt()
    original[target][key] = value
    with pytest.raises(ResearchBlocked):
        selected(original)


@pytest.mark.parametrize('row_change', [{'trade_date':'20170106'}, {'trade_date':None}, {'ts_code':None}])
def test_malformed_outside_date_rows_are_not_silently_filtered_away(row_change):
    original = receipt()
    original['result']['rows'][1].update(row_change)
    with pytest.raises(ResearchBlocked):
        selected(original)


def test_no_policy_no_identity_and_unknown_selector_block():
    with pytest.raises(ResearchBlocked):
        selected(receipt(), policy=None)
    with pytest.raises(ResearchBlocked):
        selected(receipt(), codes=set())
    with pytest.raises(ResearchBlocked):
        select_market_rows(receipt(), {'row_selection': 'today_survivors'}, MARKET_PARTITION_POLICY, {'000001.SZ'})


@pytest.mark.parametrize('field,value', [
    ('vendor_codes', [OTHER]), ('vendor_codes', []), ('vendor_codes', None),
    ('vendor_codes', [CODE, CODE]), ('vendor_codes', CODE),
    ('security_ids', [SID, SID]), ('security_ids', ['OTHER_SID']),
])
def test_complete_bundle_rejects_changed_or_duplicated_plan_identity(tmp_path, field, value):
    root = build(tmp_path / 'input')
    change_doc(root, 'plan.json', lambda plan: plan['selection'].update({field: value}))
    with pytest.raises(ResearchBlocked):
        compile_inputs(root)


def test_complete_market_bundle_keeps_registered_rows_and_explicit_gap(tmp_path):
    root = build(tmp_path / 'input', transfer=True)
    snapshot, report = compile_inputs(root)
    assert [row['date'] for row in snapshot['bars']] == [DAYS[i] for i in (0, 1, 3, 4)]
    assert [row['board'] for row in snapshot['bars']] == ['SZ_MAIN', 'SZ_MAIN', 'SH_MAIN', 'SH_MAIN']
    assert all(row['security_id'] == SID for row in snapshot['bars'])
    assert report['primary_sources']['suspend_d'][0]['complete_market_interval'] == MARKET_PARTITION_POLICY


def test_complete_transfer_bundle_rejects_ambiguous_initial_unrestricted_anchor(tmp_path):
    root = build(tmp_path / 'input', transfer=True, new_initial=2)
    with pytest.raises(ResearchBlocked, match='多段上市'):
        compile_inputs(root)
