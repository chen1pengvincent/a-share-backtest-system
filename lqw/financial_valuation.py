"""Published consolidated equity, kept separate from provider-reported PB."""
from collections import defaultdict
from decimal import Decimal
from .research_fields import _day


EQUITY_DETAILS = ('oth_eqt_tools_p_shr', 'oth_eq_ppbond', 'total_share', 'cap_rese',
                 'surplus_rese', 'undistr_porfit', 'oth_comp_income', 'special_rese',
                 'ordin_risk_reser', 'forex_differ', 'treasury_share', 'invest_loss_unconf')


def ordinary_equity_components(row):
    """Reconcile a single dated statement before combining any report versions."""
    def amount(name):
        value = row.get(name)
        if value is None:
            return None
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError('财报出现非有限数值')
        return number

    parent, other = amount('total_hldr_eqy_exc_min_int'), amount('oth_eqt_tools')
    if other is not None:
        return parent, other, 'disclosed'
    if parent is None or not all(key in row for key in EQUITY_DETAILS):
        return parent, None, 'unresolved'
    if any((amount(key) or 0) != 0 for key in ('oth_eqt_tools_p_shr', 'oth_eq_ppbond')):
        return parent, None, 'explicit_subinstrument'
    if any(amount(key) is None for key in ('total_share', 'undistr_porfit')):
        return parent, None, 'insufficient_components'
    # Foreign currency translation is a component of comprehensive income on
    # modern statements. In an older statement it can appear on its own.
    keys = ['total_share','cap_rese','surplus_rese','undistr_porfit',
            'special_rese','ordin_risk_reser']
    keys.append('oth_comp_income' if amount('oth_comp_income') is not None else 'forex_differ')
    ordinary = sum((amount(key) or 0) for key in keys) - (amount('treasury_share') or 0)
    unconfirmed = amount('invest_loss_unconf')
    if unconfirmed not in (None, 0):
        return parent, None, 'unconfirmed_investment_loss'
    if abs(parent - ordinary) <= Decimal('0.01'):
        return parent, Decimal(0), 'components_reconcile'
    return parent, None, 'unreconciled_components'


def equity_timeline(rows, *, blank_other_equity='unavailable', component_resolver=ordinary_equity_components,
                    keep_verified=False):
    if blank_other_equity != 'unavailable':
        raise ValueError('其他权益工具缺失须保留为空，不能假定为零')
    events = defaultdict(list)
    diagnostics = dict(ignored_report_types=0, invalid_dates=0, conflicts=0, blank_other_equity_rows=0)
    for row in rows:
        if str(row.get('report_type')) != '1':
            diagnostics['ignored_report_types'] += 1
            continue
        try:
            period = _day(row.get('end_date'))
            visible = max(_day(row.get('ann_date')), _day(row.get('f_ann_date')))
            if min(row['ann_date'], row['f_ann_date']) < period:
                raise ValueError('披露时间早于报表期末')
        except ValueError:
            diagnostics['invalid_dates'] += 1
            continue
        parent, other, proof = component_resolver(row)
        blank = row.get('oth_eqt_tools') is None
        diagnostics['blank_other_equity_rows'] += blank
        events[visible].append((period, (parent, other), blank, row.get('source_sha256'),
                                str(row.get('update_flag') or '0'), proof))
    periods, timeline = {}, []
    for visible, revisions in sorted(events.items()):
        by_period = defaultdict(list)
        for period, values, blank, source, flag, proof in revisions:
            by_period[period].append((values, blank, source, flag, proof))
        for period, group in by_period.items():
            supplements = [item for item in group if item[4].endswith('_supplement')]
            if any(item[3] == '1' for item in group):
                group = [item for item in group if item[3] == '1' or item in supplements]
            zero_supplement_conflict = (
                any(item[0][1] == 0 for item in supplements)
                and any(item[4] == 'explicit_subinstrument' for item in group)
            )
            if supplements:
                # Compare issuer facts with direct disclosures. An inference cannot override either.
                group = [item for item in group if item in supplements or not item[1]
                         or item[0][0] not in {v[0][0] for v in supplements}]
            unique = {item[0] for item in group}
            compatible = [candidate for candidate in unique if all(
                all(value is None or value == proposed for value, proposed in zip(observation, candidate))
                for observation in unique)]
            # The selected pair must occur together in a source row. Do not
            # construct a new pair by joining two incomplete observations.
            conflict = len(compatible) != 1 or zero_supplement_conflict
            combined = compatible[0] if not conflict else None
            diagnostics['conflicts'] += conflict
            evidence=sorted({item[4] for item in group if item[0] == combined})
            sources=sorted({item[2] for item in group if item[2]})
            prior=periods.get(period)
            if (keep_verified and prior and prior['values'] and combined and combined[1] is None
                    and prior['values'][0] == combined[0] and prior['values'][1] is not None
                    and all(item[4] not in ('explicit_subinstrument','unconfirmed_investment_loss')
                            for item in group)):
                combined=prior['values']
                sources=sorted(set(sources+prior['source_sha256']))
                evidence=sorted(set(prior['ordinary_equity_evidence']+['same_period_verified_carry']))
            periods[period] = dict(published_date=visible, observed=not conflict,
                values=combined,
                blank_other_equity=all(item[1] for item in group),
                ordinary_equity_evidence=evidence, source_sha256=sources)
        period = max(periods)
        selected = periods[period]
        values = selected['values']
        row = dict(effective_date=visible, report_period=period,
            **{k: v for k, v in selected.items() if k != 'values'},
            parent_equity=None if values is None or values[0] is None else str(values[0]),
            other_equity_instruments=None if values is None or values[1] is None else str(values[1]))
        if not timeline or {k: v for k, v in row.items() if k != 'effective_date'} != {k: v for k, v in timeline[-1].items() if k != 'effective_date'}:
            timeline.append(row)
    return timeline, diagnostics
