"""Vectorised, mode-switchable indicator layer for the rebuilt engine.

Reference semantics (lqw.v04_strategy.bbi_indicators) reproduced here:

* rows are filtered to `suspended is not True` **before** truncation, so the
  window is 80 *effective* bars, not 80 calendar dates;
* BBI = (MA3+MA6+MA12+MA24)/4 and MA60 on the same effective window, i.e. a
  plain arithmetic mean of the adjusted close series;
* KDJ uses a 9-bar RSV window, K=D=50 at the start, RSV undefined when the
  9-bar high equals the 9-bar low (that bar does not advance the recursion),
  J = 3K - 2D and is never clipped;
* prices are dynamically adjusted, but within one window the anchor is a
  common factor and cancels in RSV/MA comparisons, so the globally adjusted
  series gives the identical signal (ADR-04).

Two KDJ modes are kept:

``full``               one recursion over the whole effective history (default,
                       matches the industry convention and removes the
                       window-restart artefact).
``window_restart_50``  the legacy engine: restart at 50 on the first bar of the
                       trailing 80-effective-bar window, recomputed every day.
                       Kept only for equivalence regression with the old engine.
"""
from __future__ import annotations

import hashlib
import json
import math
import pathlib
import tempfile
from dataclasses import dataclass

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT / "data2"
CACHE = ROOT / "cache"
SCALE = 10_000
EPS = 1e-12

STATUS_WARMUP, STATUS_KNOWN, STATUS_MISSING, STATUS_UNDEFINED = 0, 1, 2, 3


@dataclass
class Panel:
    meta: dict
    calendar: list
    securities: list
    arrays: dict
    day_ptr: np.ndarray
    day_rows: np.ndarray
    root: str = ""

    @property
    def rows(self):
        return len(self.arrays["sid"])

    def sec_rows(self, sid_ordinal):
        return np.nonzero(self.arrays["sid"] == sid_ordinal)[0]

    def day_slice(self, day_ordinal):
        return self.day_rows[self.day_ptr[day_ordinal]:self.day_ptr[day_ordinal + 1]]


def load(root=DATA):
    bars = np.load(pathlib.Path(root) / "bars.npz")
    index = np.load(pathlib.Path(root) / "day_index.npz")
    meta = json.loads((pathlib.Path(root) / "meta.json").read_text())
    return Panel(meta=meta, calendar=meta["calendar"], securities=meta["securities"],
                 arrays={name: bars[name] for name in bars.files},
                 day_ptr=index["day_ptr"], day_rows=index["day_rows"], root=str(root))


def adjusted(frame, name):
    """raw fixed-point price -> float adjusted price (raw * adj_factor)."""
    raw = frame[name].astype(np.float64) / SCALE
    return raw * frame["adj_factor"]


def effective(frame):
    # Reference filters `suspended is not True`: unknown stays in.
    return frame["suspended"] != 1


def _rolling_extreme(values, window, kind):
    """Trailing-window minimum/maximum that never looks past index 0."""
    pad = np.inf if kind == "min" else -np.inf
    padded = np.concatenate([np.full(window - 1, pad), values])
    view = np.lib.stride_tricks.sliding_window_view(padded, window)
    return view.min(axis=1) if kind == "min" else view.max(axis=1)


def continuous_rsv(high, low, close, window=9):
    """A complete flat price window reuses the last valid RSV, initially 50."""
    top = _rolling_extreme(high, window, "max")
    bottom = _rolling_extreme(low, window, "min")
    span = top - bottom
    complete = (np.arange(len(close)) >= window - 1) & np.isfinite(span) & np.isfinite(close)
    result = np.full(len(close), np.nan)
    defined = complete & (span > 0)
    result[defined] = (close[defined] - bottom[defined]) / span[defined] * 100.0
    last = 50.0
    for i in range(window - 1, len(result)):
        if defined[i]:
            last = result[i]
        elif complete[i] and span[i] == 0:
            result[i] = last
    return result


def rsv(frame, window=9):
    values = [adjusted(frame, name) for name in ("high", "low", "close")]
    return continuous_rsv(*values, window=window)


def _recurrence(values):
    """K,D,J with the reference's skip semantics (NaN skips the update)."""
    k = d = 50.0
    j = math.nan
    out_k = np.empty(len(values))
    out_d = np.empty(len(values))
    out_j = np.empty(len(values))
    for index, value in enumerate(values):
        if not math.isnan(value):
            k = (value + 2.0 * k) / 3.0
            d = (k + 2.0 * d) / 3.0
            j = 3.0 * k - 2.0 * d
        out_k[index] = k
        out_d[index] = d
        out_j[index] = j
    return out_k, out_d, out_j


def kdj_full(series):
    """Exact full-history recursion. `series` holds effective bars only."""
    return _recurrence(series)


def _window_weights(window=80):
    """J as a fixed linear functional of the window's RSV when no bar skips.

    K_i = 50*(2/3)^(i+1) + (1/3) * sum_{m<=i} (2/3)^(i-m) rsv_m
    D_i = 50*(2/3)^(i+1) + (1/3) * sum_{m<=i} (2/3)^(i-m) K_m
    J_(W-1) = 3K - 2D collapses to a constant plus one W-tap dot product:
        kernel[n] = (2/3)^(W-1-n) * (1 - (2/9)*(W-n))
        constant  = 50*(2/3)^W * (1 - 2W/3)
    """
    positions = np.arange(window)
    kernel = (2.0 / 3.0) ** (window - 1 - positions) * (1.0 - (2.0 / 9.0) * (window - positions))
    constant = 50.0 * (2.0 / 3.0) ** window * (1.0 - 2.0 * window / 3.0)
    return kernel, constant


def kdj_window80(series, window=80, *, minimum=60):
    """Legacy semantics: restart at 50 on the last `window` effective bars.

    Falls back to the literal per-day loop when any bar in `series` has an
    undefined RSV, because a skip changes the weights of every earlier bar.
    """
    kernel, constant = _window_weights(window)
    valid = ~np.isnan(series)
    n = len(series)
    out_j = np.full(n, np.nan)
    for end in range(minimum - 1, min(window - 1, n)):
        out_j[end] = _recurrence(series[:end + 1])[2][-1]
    if n < window:
        return out_j
    if valid.all():
        values = np.convolve(np.nan_to_num(series), kernel[::-1], mode="valid")
        out_j[window - 1:] = values + constant
        return out_j
    for end in range(window - 1, n):
        segment = series[end - window + 1:end + 1]
        _, _, j = _recurrence(segment)
        out_j[end] = j[-1]
    return out_j


def kdj_restarted(high, low, close, window=80, minimum=60):
    """Rebuild RSV inside each truncated window, including its first 8 bars.

    A full-history RSV slice still contains highs/lows preceding the restart.
    Vectorising across all endpoints preserves the stated prefix semantics.
    """
    n = len(close)
    result = np.full(n, np.nan)
    for length in range(minimum, min(window, n + 1)):
        frame = {"high": high[:length], "low": low[:length], "close": close[:length]}
        top = _rolling_extreme(frame["high"], 9, "max")
        bottom = _rolling_extreme(frame["low"], 9, "min")
        span = top - bottom
        values = np.divide((frame["close"] - bottom) * 100, span,
                           out=np.full(length, np.nan), where=span > 0)
        result[length - 1] = _recurrence(values)[2][-1]
    if n < window:
        return result
    count = n - window + 1
    k, d, j = np.full(count, 50.0), np.full(count, 50.0), np.full(count, np.nan)
    for offset in range(window):
        start = max(0, offset - 8)
        top = np.maximum.reduce([high[index:index + count] for index in range(start, offset + 1)])
        bottom = np.minimum.reduce([low[index:index + count] for index in range(start, offset + 1)])
        span = top - bottom
        rsv = np.divide((close[offset:offset + count] - bottom) * 100, span,
                        out=np.full(count, np.nan), where=span > 0)
        defined = np.isfinite(rsv)
        k[defined] = (rsv[defined] + 2 * k[defined]) / 3
        d[defined] = (k[defined] + 2 * d[defined]) / 3
        j[defined] = 3 * k[defined] - 2 * d[defined]
    result[window - 1:] = j
    return result


def _rolling_mean_sums(values):
    """Cumulative sums used to build MA3/6/12/24/60 in O(n)."""
    return np.concatenate([[0.0], np.cumsum(values)])


def bbi_ma60(values, bad=None):
    """BBI and MA60 on the trailing effective window, NaN before 60 bars.

    `values` must be NaN-free (callers substitute zero for missing bars); the
    `bad` mask is only used by the caller to invalidate affected windows.
    """
    n = len(values)
    sums = _rolling_mean_sums(values)
    bbi = np.full(n, np.nan)
    ma60 = np.full(n, np.nan)
    for index in range(59, n):
        window_start = max(0, index - 79)
        length = index + 1 - window_start
        parts = []
        for count in (3, 6, 12, 24):
            if length < count:
                parts = None
                break
            parts.append((sums[index + 1] - sums[index + 1 - count]) / count)
        if parts is None:
            continue
        bbi[index] = sum(parts) / 4.0
        ma60[index] = (sums[index + 1] - sums[index + 1 - 60]) / 60.0
    return bbi, ma60


def compute(panel, mode="full", *, cache=True):
    """Per-row indicator table aligned with panel row order.

    A row is `missing` when any price or adjustment factor inside its trailing
    80-effective-bar window is absent, exactly as the reference raises
    `adjustment_missing` for the same window.  Rows outside any such window are
    scored normally, so a data hole 10 years ago does not poison later dates.
    """
    if mode not in {"full", "window_restart_50"}:
        raise ValueError(mode)
    if cache:
        CACHE.mkdir(exist_ok=True)
    # Cache must be keyed by the dataset as well as the KDJ mode: two panels with
    # different row counts (e.g. the full 14.1M-row dataset and a 314k-row parity
    # subset) must never share a table, otherwise row indices from one panel are
    # silently resolved against indicators computed on the other.
    # A dataset can be corrected without changing its identity or number of rows.
    # Hash the actual inputs and this implementation, so a corrected bar cannot
    # silently reuse yesterday's indicators.
    fingerprint = hashlib.sha256(pathlib.Path(__file__).read_bytes())
    for name in ("sid", "date", "high", "low", "close", "adj_factor", "suspended"):
        values = np.ascontiguousarray(panel.arrays[name])
        fingerprint.update(name.encode())
        fingerprint.update(str((values.shape, values.dtype.str)).encode())
        fingerprint.update(memoryview(values).cast("B"))
    digest = fingerprint.hexdigest()[:24]
    path = CACHE / f"indicators-{mode}-{digest}.npz"
    if cache and path.exists():
        with np.load(path) as stored:
            return {name: stored[name] for name in stored.files}

    rows = panel.rows
    out = {name: np.full(rows, np.nan) for name in ("bbi", "ma60", "k", "d", "j")}
    valid_bars = np.zeros(rows, dtype=np.int16)
    status = np.full(rows, STATUS_MISSING, dtype=np.int8)
    sid_array = panel.arrays["sid"]

    for ordinal in range(len(panel.securities)):
        ids = np.nonzero(sid_array == ordinal)[0]
        if not len(ids):
            continue
        frame = {name: panel.arrays[name][ids] for name in panel.arrays}
        keep = effective(frame)
        ids, frame = ids[keep], {name: value[keep] for name, value in frame.items()}
        if not len(ids):
            continue
        high, low, close = adjusted(frame, "high"), adjusted(frame, "low"), adjusted(frame, "close")
        bad = np.isnan(high) | np.isnan(low) | np.isnan(close)
        prefix = np.concatenate([[0], np.cumsum(bad)])
        count = np.arange(1, len(ids) + 1)
        low_index = np.maximum(count - 80, 0)
        bad_in_window = prefix[count] - prefix[low_index]

        clean_high = np.where(bad, np.nan, high)
        clean_low = np.where(bad, np.nan, low)
        clean_close = np.where(bad, np.nan, close)
        if mode == "full":
            series = continuous_rsv(clean_high, clean_low, clean_close)
            k, d, j = kdj_full(series)
        else:
            k = d = np.full(len(ids), np.nan)
            j = kdj_restarted(clean_high, clean_low, clean_close)
            j[bad_in_window > 0] = np.nan

        bbi, ma60 = bbi_ma60(np.where(np.isnan(close), 0.0, close), bad)
        bbi[bad_in_window > 0] = np.nan
        ma60[bad_in_window > 0] = np.nan
        out["k"][ids], out["d"][ids], out["j"][ids] = k, d, j
        out["bbi"][ids], out["ma60"][ids] = bbi, ma60
        valid_bars[ids] = np.minimum(count, 80)
        warm = count < 60
        missing = bad_in_window > 0
        status[ids] = np.where(missing, STATUS_MISSING, np.where(warm, STATUS_WARMUP, STATUS_KNOWN))
        defined = (status[ids] == STATUS_KNOWN) & np.isnan(j)
        status[ids[defined]] = STATUS_UNDEFINED

    result = {**out, "valid_bars": valid_bars, "status": status}
    if cache:
        # Readers must see either no cache or a complete archive. Concurrent
        # writers use separate files and publish only after the archive closes.
        with tempfile.NamedTemporaryFile(dir=CACHE, suffix=".npz", delete=False) as stream:
            pending = pathlib.Path(stream.name)
            try:
                np.savez_compressed(stream, **result)
            except BaseException:
                pending.unlink(missing_ok=True)
                raise
        try:
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
    return result


def kdj_series_for(panel, security_id, mode="full"):
    """One security's effective series plus indicators, for tests and reports."""
    ordinal = next(i for i, row in enumerate(panel.securities) if row["security_id"] == security_id)
    ids = np.nonzero(panel.arrays["sid"] == ordinal)[0]
    frame = {name: panel.arrays[name][ids] for name in panel.arrays}
    keep = effective(frame)
    return {name: value[keep] for name, value in frame.items()}

def technical_observations(panel, security_ids, rows):
    """Build in chronological order. Each observation refers only to bars at or before its index."""
    from lqw.technical_bars import TechnicalStream, week_key
    cal=panel.calendar; result={}; arr=panel.arrays
    weeks=[week_key(d) for d in cal]
    for sid in security_ids:
        stream=TechnicalStream()
        for pos in rows[sid]:
            i=int(pos);t=int(arr['date'][i]);f=float(arr['adj_factor'][i])
            if arr['suspended'][i]!=0 or not np.isfinite(f) or f<=0 or any(arr[k][i]<=0 for k in ('open','high','low','close')):
                continue
            bar={k:int(arr[k][i])/10000 for k in ('open','high','low','close','volume','amount')}
            bar.update(date=cal[t],adj_factor=f)
            daily=stream.add(bar)
            weekly=stream.completed_week() if t+1<len(cal) and weeks[t]!=weeks[t+1] else stream.last_week
            result[i]=dict(daily_j=daily['j'],week_j=weekly['j'] if weekly else None,
                           weekly_bull=bool(weekly and weekly['bars']>=26 and weekly['dif']>weekly['dea']))
    return result
