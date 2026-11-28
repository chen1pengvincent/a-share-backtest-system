from pathlib import Path
from decimal import Decimal
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from extend_release_runtime import factor_anchor_state, verified_factor_ratio, verified_halt_overlap


@pytest.mark.parametrize('previous,vendor,first_listing,expected', [
    ({'date': 12, 'adj_factor': float('nan')}, 1.6, False, 'prior_factor_unknown'),
    ({'date': 12, 'adj_factor': 0}, 1.6, False, 'prior_factor_unknown'),
    ({'date': 11, 'adj_factor': 1.6}, 1.6, False, 'prior_session_missing'),
    ({}, 1.6, False, 'prior_session_missing'),
    ({'date': 12, 'adj_factor': 1.5}, None, False, 'vendor_anchor_unknown'),
    ({'date': 12, 'adj_factor': 1.5}, 0, False, 'vendor_anchor_unknown'),
    ({'date': 12, 'adj_factor': 1.5}, 1.5, False, 'aligned'),
    ({'date': 12, 'adj_factor': 1.5}, 1.6, False, 'compare_overlap'),
    ({'date': 1, 'adj_factor': float('nan')}, None, True, 'new_listing'),
])
def test_factor_basis_at_increment_boundary(previous, vendor, first_listing, expected):
    assert factor_anchor_state(previous, 12, vendor, first_listing=first_listing) == expected


def test_reuses_certified_ratio_after_stored_factor_has_been_rounded_to_float64():
    # Sun Paper's observed factors on November 23–25, 2026.
    overlap=[(9.4945,9.4942),(9.4945,9.4942),(9.563902192917782,9.5636)]
    assert verified_factor_ratio(overlap) is None
    assert verified_factor_ratio(overlap,['9.4945','9.4942'])==(Decimal('9.4945'),Decimal('9.4942'))
    overlap[1]=(9.4945,9.4943)
    assert verified_factor_ratio(overlap,['9.4945','9.4942']) is None


def test_new_relative_basis_requires_three_matching_sessions():
    overlap=[(2.,1.),(3.,1.5),(4.,2.)]
    assert verified_factor_ratio(overlap[:2]) is None
    assert verified_factor_ratio(overlap)==(Decimal('4'),Decimal('2'))


@pytest.mark.parametrize('prior,status,volume,prices,records,valid', [
    (['7.304','7.3041'], 1, 0, [0]*4, [{'suspend_type':'S','suspend_timing':None}], True),
    (None, 1, 0, [0]*4, [{'suspend_type':'S','suspend_timing':None}], False),
    (['1','1'], 1, 0, [0]*4, [], False),
    (['1','1'], 1, 0, [0]*4, [{'suspend_type':'R','suspend_timing':None}], False),
    (['1','1'], 1, 0, [0]*4, [{'suspend_type':'S','suspend_timing':'09:30-10:00'}], False),
    (['1','1'], -1, 0, [0]*4, [{'suspend_type':'S','suspend_timing':None}], False),
    (['1','1'], 1, 1, [0]*4, [{'suspend_type':'S','suspend_timing':None}], False),
    (['1','1'], 1, 0, [0,0,0,1], [{'suspend_type':'S','suspend_timing':None}], False),
])
def test_halt_can_only_carry_an_existing_certified_ratio(prior,status,volume,prices,records,valid):
    assert verified_halt_overlap(prior,status,volume,prices,records) is valid
