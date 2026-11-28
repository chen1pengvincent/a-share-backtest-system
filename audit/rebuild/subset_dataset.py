"""Build a B3 subset dataset (the 300 codes used by the JoinQuant run)."""
from __future__ import annotations

import json
import pathlib
import sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
SRC = HERE / "data2"
DST = HERE / "data3"

sys.path.insert(0, str(HERE.parent / "joinquant"))


def load_codes() -> list[str]:
    import ast
    text = (HERE.parent / "joinquant" / "b_backtest_v2.py").read_text()
    start = text.index("B3_UNIVERSE = [")
    end = text.index("]", start) + 1
    return ast.literal_eval(text[start + len("B3_UNIVERSE = "):end])


def main() -> int:
    codes = load_codes()
    override = HERE / "data3" / "full_codes.json"
    if override.exists():
        codes = json.loads(override.read_text())
        print("using coverage-filtered code list:", len(codes))
    bars = np.load(SRC / "bars.npz")
    index = np.load(SRC / "day_index.npz")
    meta = json.loads((SRC / "meta.json").read_text())
    corporate = json.loads((SRC / "corporate.json").read_text())

    keep = [i for i, s in enumerate(meta["securities"]) if s["code"] in codes]
    keep_set = set(keep)
    remap = {old: new for new, old in enumerate(keep)}
    sid = bars["sid"]
    mask = np.isin(sid, keep)
    rows = np.nonzero(mask)[0]

    arrays = {}
    for name in bars.files:
        values = bars[name]
        if values.shape[0] == sid.shape[0]:
            arrays[name] = values[rows]
        else:
            arrays[name] = values
    arrays["sid"] = np.array([remap[int(x)] for x in arrays["sid"]], dtype=sid.dtype)

    dates = arrays["date"].astype(np.int64)
    n_days = int(dates.max()) + 1
    order = np.argsort(dates, kind="stable")
    day_rows = np.zeros(len(dates), dtype=index["day_rows"].dtype)
    day_rows[order] = np.arange(len(dates), dtype=day_rows.dtype)
    counts = np.bincount(dates, minlength=n_days)
    day_ptr = np.zeros(n_days + 1, dtype=index["day_ptr"].dtype)
    np.cumsum(counts, out=day_ptr[1:])

    securities = [meta["securities"][i] for i in keep]
    subset_meta = dict(meta)
    subset_meta["securities"] = securities
    subset_meta["row_count"] = int(len(dates))
    subset_meta["dataset_identity"] = meta.get("dataset_identity", "") + "+b3sub300"

    kept_ids = {s["security_id"] for s in securities}
    sub_corporate = {}
    for key, payload in corporate.items():
        if isinstance(payload, dict):
            sub_corporate[key] = {k: v for k, v in payload.items() if k in kept_ids}
        elif isinstance(payload, list):
            sub_corporate[key] = [row for row in payload if row.get("security_id") in kept_ids]
        else:
            sub_corporate[key] = payload

    DST.mkdir(exist_ok=True)
    np.savez(DST / "bars.npz", **arrays)
    np.savez(DST / "day_index.npz", day_ptr=day_ptr, day_rows=day_rows)
    (DST / "meta.json").write_text(json.dumps(subset_meta, ensure_ascii=False))
    (DST / "corporate.json").write_text(json.dumps(sub_corporate, ensure_ascii=False))
    print("codes", len(codes), "kept", len(keep), "rows", len(dates), "calendar", len(meta["calendar"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
