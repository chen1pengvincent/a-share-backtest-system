"""Point-in-time equity reconciliation for precision panels, including masked negative controls."""
import json
from bisect import bisect_right
from collections import defaultdict
from decimal import Decimal as D

import numpy as np
from lqw.data_integrity import sha256
from lqw.financial_valuation import EQUITY_DETAILS
from enrich_research_dataset import Archive


PAR = {'601899.SH': D('0.1'), '603993.SH': D('0.2')}


class ReportedBPS:
    def __init__(self, archive):
        self.rows = defaultdict(set)
        self.periods = set()
        summary = json.loads((archive/'summary.json').read_bytes())
        if summary['requests'] != summary['complete']:
            raise ValueError('每股净资产原件尚未采齐')
        for request, rows, _ in Archive(archive).observations('fina_indicator_vip',exact_decimal=True):
            self.periods.add(request['params']['period'])
            for row in rows:
                if row['end_date'] != request['params']['period']:
                    raise ValueError('每股净资产跨期返回')
                if row['bps'] is not None:
                    key = row['ts_code'], row['end_date'], row['ann_date']
                    self.rows[key].add(row['bps'])
        self.manifest = sha256(archive/'summary.json')

    def confirms(self, row):
        code = row['ts_code']
        key = code, row['end_date'], max(row['ann_date'],row['f_ann_date'])
        values = self.rows.get(key,())
        if len(values) != 1 or not row.get('total_share') or row['total_share'] <= 0:
            return False
        per_share = next(iter(values))
        implied = row['total_hldr_eqy_exc_min_int']*PAR.get(code,D(1))/row['total_share']
        return per_share > 0 and abs(per_share-implied) <= D('0.00005')


class ShareHistory:
    def __init__(self, base):
        meta = json.loads((base/'meta.json').read_bytes())
        signed = json.loads((base/'manifest.json').read_bytes())['files_sha256']
        for name in ('meta.json', 'bars.npz'):
            if sha256(base/name) != signed[name]:
                raise ValueError('股本旁证输入摘要不符 ' + name)
        self.manifest = sha256(base/'manifest.json')
        self.calendar = [d.replace('-', '') for d in meta['calendar']]
        self.streams = {}
        with np.load(base/'bars.npz') as z:
            sid, days, shares = z['sid'], z['date'], z['total_share']
            for i, sec in enumerate(meta['securities']):
                l, r = np.searchsorted(sid, [i, i+1])
                valid = np.isfinite(shares[l:r]) & (shares[l:r] > 0)
                ds, vs = days[l:r][valid], shares[l:r][valid]
                if len(ds):
                    self.streams[sec['code']] = ds, vs

    def at(self, code, day):
        if code not in self.streams:
            return None
        ds, vs = self.streams[code]
        pos = bisect_right(self.calendar, day)-1
        i = ds.searchsorted(pos, side='right')-1
        if i < 0 or pos-ds[i] > 10:
            return None
        return D(str(vs[i])).quantize(D('1'))


def evaluate(row, shares, *, masked=False, bps=None):
    total, other = row['total_hldr_eqy_exc_min_int'], row['oth_eqt_tools']
    if not masked and other is not None:
        return total, other, 'disclosed', None
    if total is None or not all(k in row for k in EQUITY_DETAILS):
        return total, None, 'unresolved', None
    if row['total_share'] is None or row['undistr_porfit'] is None:
        return total, None, 'insufficient_components', None
    cap = row['total_share']
    keys = ('cap_rese','surplus_rese','undistr_porfit','special_rese',
            'oth_comp_income' if row['oth_comp_income'] is not None else 'forex_differ',
            'ordin_risk_reser','treasury_share')
    reserve, surplus, profit, special, fx, general, treasury = [row[k] or 0 for k in keys]
    numbers = (total, cap, reserve, surplus, profit, special, fx, general, treasury)
    residual = total - (cap + reserve + surplus + profit + special + fx + general - treasury)
    v, code = abs(residual), row['ts_code']
    par = PAR.get(code, D(1))
    if v <= 1:
        rule = 'components_reconcile'
    elif v <= 5 and v % 1:
        rule = 'sub1_rounding'
    elif v <= 50000 and v % 100 == 0 and all(abs(n) % 100 == 0 for n in numbers):
        rule = 'unit_rounding'
    elif code in PAR and abs(residual - cap*(par-1)) <= 1000:
        rule = 'par_value'
    elif 1 < v <= cap/2 and v % 1 == 0 and any(abs(n) % 1 for n in (total,reserve,surplus,profit)):
        rule = 'share_lag'
    else:
        rule = None
    if row.get('oth_eqt_tools_p_shr') or row.get('oth_eq_ppbond'):
        return total, None, 'explicit_subinstrument', rule
    if row.get('invest_loss_unconf'):
        return total, None, 'unconfirmed_investment_loss', rule
    if not rule:
        return total, None, 'unreconciled_components', None
    # daily_basic measures ordinary shares separately from how the vendor mapped the balance sheet.
    end_shares = shares.at(code, row['end_date'])
    if rule == 'share_lag':
        visible = max(row['ann_date'], row['f_ann_date'])
        pub_shares = shares.at(code, visible)
        if (end_shares is None or pub_shares is None or end_shares == pub_shares
                or abs(pub_shares*par-cap) > 1 or abs(end_shares*par-cap-residual) > 1):
            if bps and bps.confirms(row):
                return total, D(0), 'share_lag_bps_reconciled', rule
            return total, None, 'unconfirmed_share_change', rule
    elif rule == 'components_reconcile' and end_shares is not None:
        # A material difference can conceal other instruments inside reported capital (e.g. a merger).
        if min(abs(cap-end_shares), abs(cap-end_shares*par)) > max(1000, abs(cap)*D('0.001')):
            pub_shares = shares.at(code, max(row['ann_date'], row['f_ann_date']))
            if pub_shares is not None and abs(pub_shares*par-cap) <= 1:
                if bps and bps.confirms(row):
                    return total, D(0), 'components_bps_reconciled', rule
                return total, None, 'period_share_capital_conflict', rule
    return total, D(0), rule, rule


def issuer_events(dataset):
    meta = json.loads((dataset/'meta.json').read_bytes())
    digest = sha256(dataset/'meta.json')
    if json.loads((dataset/'manifest.json').read_bytes())['files_sha256']['meta.json'] != digest:
        raise ValueError('发行人补丁索引摘要不符')
    blocks = meta['financial_valuation']['issuer_equity_supplements']
    rows, source_counts, seen = defaultdict(list), {}, set()
    for block in blocks:
        source_counts[block['facts_sha256']] = len(block['versions'])
        for v in block['versions']:
            code, end, pub = v['code'], v['period'], v['published']
            key = code, end, pub
            if key in seen or pub < end or not v['primary_rows_matched'] or len(v['source_sha256']) != 64:
                raise ValueError('无效发行人核定版本 '+str(key))
            seen.add(key)
            parent, other = D(v['parent_equity_yuan']), D(v['other_equity_instruments_yuan'])
            status = 'verified_zero_other_equity_supplement' if other == 0 else 'verified_other_equity_supplement'
            rows[code].append(dict(ts_code=code, end_date=end, ann_date=pub, f_ann_date=pub,
                                   report_type='1', update_flag='2', total_hldr_eqy_exc_min_int=parent,
                                   oth_eqt_tools=other, source_sha256=v['source_sha256'], issuer_status=status))
    return rows, dict(meta_sha256=digest, blocks=source_counts, versions=len(seen))
