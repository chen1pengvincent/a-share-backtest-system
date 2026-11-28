"""检验以日度供应商 PB 推断其他权益为零的假设，包括已披露非零的负对照。"""
import json
import argparse,hashlib
from decimal import Decimal
from pathlib import Path

import numpy as np

p = Path(__file__).resolve().parent
parser=argparse.ArgumentParser()
parser.add_argument('--release-root',type=Path,default=p)
p=parser.parse_args().release_root
base = p / '底座/发布窗5562'
meta = json.loads((base / 'meta.json').read_bytes())
report = json.loads((base / 'precision-report.json').read_bytes())
minimum = meta['calendar'].index('2012-01-04')
with np.load(base / 'bars.npz') as bars:
    active = (bars['date'] >= minimum) & (bars['volume'] > 0) & (bars['close'] > 0)
    parent, other, total = (bars[k] for k in ('parent_equity', 'other_equity_instruments', 'total_mv'))
    raw = bars['pb_ratio']
    direct = bars['pb_financial']
    dates, codes = bars['equity_report_period'], bars['sid']

eligible = active & (parent > 0) & (total > 0)
observed = np.isfinite(raw) & (raw > 0)
ratio = np.full_like(total, np.nan)
np.divide(total, parent, out=ratio, where=eligible)
equal_display = observed & (np.abs(ratio - raw) <= 0.000050000001)


def stat(mask):
    eq = mask & equal_display
    return dict(rows=int(mask.sum()), with_vendor_pb=int((mask & observed).sum()),
                within_half_unit_4dp=int(eq.sum()), securities_matching=int(len(np.unique(codes[eq]))))


unknown = eligible & ~np.isfinite(other)
known_nonzero = eligible & np.isfinite(other) & (other > 0)
coverage = report['coverage']['backtest_traded']
assert int(active.sum()) == coverage['denominator']
assert int(((direct > 0) & active).sum()) == coverage['pb_after']
needed = int(Decimal(coverage['denominator']) * Decimal('.98')) + 1 - coverage['pb_after']
result = dict(scope='发布窗5562，2012-01-04 起至 2026-10-09，正成交量与正收盘',
              vendor_field='Tushare daily_basic.pb 对应运行列 pb_ratio',
              tolerance='abs(total_mv / parent_equity - pb_ratio) <= 0.000050000001',
              base_manifest_sha256=hashlib.sha256((base/'manifest.json').read_bytes()).hexdigest(),
              needed_for_strict_98pct=max(needed,0), unknown=stat(unknown),
              unknown_before_201404=stat(unknown & (dates > 0) & (dates <= 20140331)),
              positive_other_equity_negative_control=stat(known_nonzero),
              zero_other_equity_control=stat(eligible & (other == 0)),
              source_limits='单日显示值一致是数值旁证，若已知工具非零的行也能匹配，则该条件不能独立判定会计上的零。')
(p / '供应商PB旁证检验.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
print(result, flush=True)
