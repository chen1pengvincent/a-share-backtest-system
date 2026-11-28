import pytest
from lqw.financial_valuation import equity_timeline


def row(period, published, equity, other=None, **extra):
    return dict(end_date=period, ann_date=published, f_ann_date=published, report_type='1',
                total_hldr_eqy_exc_min_int=equity, oth_eqt_tools=other, source_sha256=published, **extra)


def test_equity_revision_never_backdates_or_displaces_newer_period():
    data = [row('20131231', '20140320', 100), row('20140331', '20140425', 120),
            row('20131231', '20140501', 90), row('20140331', '20140601', 130, 10)]
    timeline, _ = equity_timeline(data)
    assert [v['effective_date'] for v in timeline] == ['20140320', '20140425', '20140601']
    assert timeline[-1]['parent_equity'] == '130'
    assert timeline[-1]['other_equity_instruments'] == '10'


def test_blank_other_equity_is_explicit_and_can_be_unavailable():
    data = [row('20140331', '20140425', 120)]
    timeline, _ = equity_timeline(data)
    assert timeline[0]['blank_other_equity'] is True
    assert timeline[0]['other_equity_instruments'] is None
    with pytest.raises(ValueError, match='不能假定为零'):
        equity_timeline(data, blank_other_equity='zero_with_flag')
    strict, _ = equity_timeline(data, blank_other_equity='unavailable')
    assert strict[0]['other_equity_instruments'] is None
    assert strict[0]['observed']  # The source row exists; the formula is undefined.


def test_same_publication_prefers_updated_version_and_detects_tied_conflict():
    data = [row('20140331', '20140425', 120, update_flag='0'),
            row('20140331', '20140425', 121, update_flag='1')]
    timeline, diagnostics = equity_timeline(data)
    assert timeline[0]['parent_equity'] == '121' and diagnostics['conflicts'] == 0
    data.append(row('20140331', '20140425', 122, update_flag='1'))
    timeline, diagnostics = equity_timeline(data)
    assert not timeline[0]['observed'] and timeline[0]['parent_equity'] is None
    assert diagnostics['conflicts'] == 1


def test_explicit_zero_remains_zero_and_is_not_a_missing_value():
    timeline, _ = equity_timeline([row('20140331', '20140425', 120, 0)])
    assert timeline[0]['other_equity_instruments'] == '0'
    assert timeline[0]['blank_other_equity'] is False


def test_missing_and_explicit_zero_same_version_keep_observed_zero():
    timeline, detail = equity_timeline([row('20140331', '20140425', 120), row('20140331', '20140425', 120, 0)])
    assert timeline[0]['observed'] and timeline[0]['other_equity_instruments'] == '0'
    assert detail['conflicts'] == 0


def test_known_component_conflicts_even_when_another_row_is_missing():
    data = [row('20140331', '20140425', 120, 0),
            row('20140331', '20140425', 120, 10), row('20140331', '20140425', 120)]
    for ordering in [data, list(reversed(data))]:
        timeline, detail = equity_timeline(ordering)
        assert not timeline[0]['observed'] and timeline[0]['other_equity_instruments'] is None
        assert detail['conflicts'] == 1


def test_missing_later_publication_does_not_reuse_previous_value():
    data = [row('20140331', '20140425', 120, 10), row('20140331', '20140426', 120)]
    timeline, _ = equity_timeline(data)
    assert timeline[0]['other_equity_instruments'] == '10'
    assert timeline[1]['other_equity_instruments'] is None


def test_missing_newer_report_does_not_reuse_older_report_component():
    data = [row('20131231', '20140425', 120, 10), row('20140331', '20140425', 130)]
    timeline, _ = equity_timeline(data)
    assert timeline[0]['report_period'] == '20140331'
    assert timeline[0]['other_equity_instruments'] is None


def test_compatible_nonzero_observation_and_reversed_order():
    data = [row('20140331', '20140425', 120), row('20140331', '20140425', 120, 10)]
    a, _ = equity_timeline(data)
    b, _ = equity_timeline(list(reversed(data)))
    assert a == b and a[0]['other_equity_instruments'] == '10'


def test_two_incomplete_rows_cannot_manufacture_a_complete_pair():
    data = [row('20140331', '20140425', 120), row('20140331', '20140425', None, 10)]
    timeline, details = equity_timeline(data)
    assert not timeline[0]['observed']
    assert timeline[0]['parent_equity'] is None and timeline[0]['other_equity_instruments'] is None
    assert details['conflicts'] == 1
