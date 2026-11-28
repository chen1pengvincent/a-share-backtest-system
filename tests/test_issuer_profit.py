from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import json
import random
import pytest

from lqw.issuer_profit import profit_snapshot, pe_from_snapshot


DATA = json.loads((Path(__file__).parent / 'fixtures/issuer-profit.json').read_text())


def sample(): return deepcopy(DATA['facts']), deepcopy(DATA['disclosures'])
def run(facts, disclosures, day='20210104', code='000800.SZ'):
    return profit_snapshot(facts, disclosures, code=code, as_of=day)


@pytest.mark.parametrize('code,day,profit', [
    ('000800.SZ', '20200401', '52770005.84'),
    ('000800.SZ', '20200830', '2341705884.56'),
    ('000800.SZ', '20210104', '2853587343.32'),
    ('600811.SH', '20170502', '617021467.18'),
    ('600811.SH', '20171009', '733945036.93'),
])
def test_independently_audited_real_amounts(code, day, profit):
    out = run(*sample(), day, code)
    assert out['observed'] and out['profit_ttm'] == profit
    assert all(i['published'] < day for i in out['inputs'])


@pytest.mark.parametrize('code,before,after,old_period,new_period', [
    ('000800.SZ', '20201031', '20201101', '20200630', '20200930'),
    ('600811.SH', '20170831', '20170901', '20170331', '20170630'),
])
def test_date_only_disclosure_not_used_on_announcement_day(code, before, after, old_period, new_period):
    facts, releases = sample()
    assert run(facts, releases, before, code)['report_period'] == old_period
    assert run(facts, releases, after, code)['report_period'] == new_period


@pytest.mark.parametrize('code,day', [('000800.SZ', '20210401'), ('600811.SH', '20171101')])
def test_newer_known_report_stops_stale_profit(code, day):
    out = run(*sample(), day, code)
    assert not out['observed'] and out['reason'] == 'current_missing'


def test_mixed_old_annual_scope_cannot_make_reference_pe():
    facts, releases = sample()
    facts = [r for r in facts if not (r['code'] == '000800.SZ' and r['period'] == '20191231'
        and r['basis_id'] == 'faw_2020_common_control_reported_basis')]
    out = run(facts, releases)
    assert not out['observed'] and out['reason'] == 'annual_basis_mismatch'
    assert pe_from_snapshot(out, '53472128059') is None


def test_prior_ytd_must_come_from_same_report():
    facts, releases = sample()
    prior = next(r for r in facts if r['code'] == '000800.SZ' and r['period'] == '20190930')
    prior['source_id'] = '000800-1207416685'
    prior['published'] = '20200328'
    out = run(facts, releases)
    assert not out['observed'] and out['reason'] == 'comparative_missing'


def test_mismatched_comparative_basis_is_unknown():
    facts, releases = sample()
    next(r for r in facts if r['code'] == '000800.SZ' and r['period'] == '20190930')['basis_id'] = 'pre_reorganization'
    out = run(facts, releases)
    assert not out['observed'] and out['reason'] == 'comparative_basis_mismatch'


def test_conflicting_same_day_annual_not_selected_by_order():
    facts, releases = sample()
    row = deepcopy(next(r for r in facts if r['code'] == '000800.SZ' and r['period'] == '20191231'
        and r['basis_id'] == 'faw_2020_common_control_reported_basis'))
    row['value'] = '1987097844.43'
    facts.append(row)
    assert run(facts, releases)['reason'] == 'annual_conflicting'
    assert run(list(reversed(facts)), releases)['reason'] == 'annual_conflicting'


def test_future_revision_does_not_change_earlier_result():
    facts, releases = sample()
    original = run(facts, releases)
    row = deepcopy(next(r for r in facts if r['code'] == '000800.SZ' and r['period'] == '20191231'
        and r['basis_id'] == 'faw_2020_common_control_reported_basis'))
    row.update(published='20210110', value='2000000000', source_id='synthetic_later_amendment')
    releases.append(dict(code=row['code'], period=row['period'], published=row['published'], source_id=row['source_id']))
    facts.append(row)
    assert run(facts, releases) == original
    assert run(facts, releases, '20210111')['profit_ttm'] == '2866489499.89'


@pytest.mark.parametrize('value', [None, 'NaN', 'Infinity'])
def test_missing_or_nonfinite_is_not_zero(value):
    facts, releases = sample()
    next(r for r in facts if r['code'] == '000800.SZ' and r['period'] == '20200930')['value'] = value
    if value is None:
        out = run(facts, releases)
        assert not out['observed'] and out['profit_ttm'] is None
    else:
        with pytest.raises(ValueError): run(facts, releases)


@pytest.mark.parametrize('field,value', [('unit', 'CNY_10000'), ('metric', 'standalone_profit'),
    ('source_id', 'unregistered_source'), ('evidence_id', '')])
def test_wrong_measurement_or_untraceable_fact_rejected(field, value):
    facts, releases = sample()
    facts[0][field] = value
    with pytest.raises(ValueError): run(facts, releases)


def test_known_loss_remains_known_and_pe_stays_unavailable():
    facts, releases = sample()
    next(r for r in facts if r['code'] == '000800.SZ' and r['period'] == '20200930')['value'] = '-1000000000'
    out = run(facts, releases)
    assert out['observed'] and Decimal(out['profit_ttm']) < 0
    assert pe_from_snapshot(out, '53472128059') is None


def test_duplicate_or_reordered_input_does_not_change_result():
    facts, releases = sample()
    expected = run(facts, releases)
    facts += deepcopy(facts)
    random.Random(2).shuffle(facts)
    assert run(facts, list(reversed(releases))) == expected


def test_no_cross_security_profit_join():
    facts, releases = sample()
    out = run(facts, releases, '20210104', '000001.SZ')
    assert not out['observed'] and out['reason'] == 'no_visible_report'


def test_real_pe_reconciliations():
    facts, releases = sample()
    one = Decimal(pe_from_snapshot(run(facts, releases), '53472128059'))
    two = Decimal(pe_from_snapshot(run(facts, releases, '20171009', '600811.SH'), '19278650084'))
    assert one.quantize(Decimal('.0001')) == Decimal('18.7386')
    assert two.quantize(Decimal('.0001')) == Decimal('26.2672')


def test_announced_but_unreviewed_annual_revision_stops_current_ttm():
    facts, releases = sample()
    releases.append(dict(code='000800.SZ', period='20191231', published='20210106',
                         source_id='new_annual_correction'))
    assert run(facts, releases, '20210106')['observed']
    assert run(facts, releases, '20210107')['reason'] == 'annual_unreviewed_revision'


def test_new_annual_basis_cannot_be_ignored_to_keep_an_older_matching_basis():
    facts, releases = sample()
    row = deepcopy(next(r for r in facts if r['code'] == '000800.SZ' and r['period'] == '20191231'))
    row.update(published='20210106', source_id='new_annual_basis', value='2500000000', basis_id='new_scope')
    facts.append(row)
    releases.append(dict(code=row['code'], period=row['period'], published=row['published'], source_id=row['source_id']))
    assert run(facts, releases, '20210107')['reason'] == 'annual_basis_mismatch'


def test_future_amount_cannot_be_attached_to_an_older_report():
    facts, releases = sample()
    next(r for r in facts if r['code'] == '000800.SZ' and r['period'] == '20200930')['period'] = '20201231'
    with pytest.raises(ValueError): run(facts, releases)
