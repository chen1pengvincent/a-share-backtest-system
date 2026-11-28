import json
from pathlib import Path
import sys

import numpy as np
import pytest

from lqw.data_integrity import sha256
from test_data_integrity import make_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prepare_adj_factor_repairs import prepare


def observation(folder, values):
    folder.mkdir();(folder / "raw").mkdir()
    rows = [{"ts_code": "000001.SZ", "trade_date": day, "adj_factor": value}
            for day, value in values]
    fields = ["ts_code", "trade_date", "adj_factor"]
    body = folder / "raw" / "new.json"
    body.write_text(json.dumps({"code": 0, "data": {"fields": fields,
        "items": [[r[k] for k in fields] for r in rows], "has_more": False}}))
    digest = sha256(body);body.rename(folder / "raw" / (digest + ".json"))
    (folder / "receipt.json").write_text(json.dumps({"case": {"api": "adj_factor", "limit": 6000,
        "params": {"ts_code": "000001.SZ", "start_date": "20200101", "end_date": "20200108"}},
        "result": {"accepted": True, "at_limit": False, "response_sha256": digest,
            "row_count": len(rows), "rows": rows}, "retrieved_at": "2026-11-12T01:00:00Z"}))


@pytest.mark.parametrize("rows, count, reason", [
    ([("20200102", 1), ("20200103", 2), ("20200106", 2)], 1, None),
    ([("20200102", 1.1), ("20200103", 2), ("20200106", 2)], 0, "fresh_series_disagrees_with_frozen_anchors"),
    ([("20200102", 1), ("20200103", 2), ("20200106", 2.1)], 0, "fresh_series_disagrees_with_frozen_anchors"),
    ([("20200102", 1), ("20200106", 2)], 0, "observation_does_not_cover_gap_and_anchors"),
])
def test_gap_uses_observed_values_not_interpolation(tmp_path, rows, count, reason):
    base = tmp_path / "base";panel = make_fixture(base)
    panel.arrays["adj_factor"][2] = np.nan
    panel.arrays["adj_factor"][3:] = 2
    np.savez_compressed(base / "bars.npz", **panel.arrays)
    before = sha256(base / "bars.npz")
    source = tmp_path / "source";observation(source, rows)
    out = tmp_path / "plan.json";prepare(base, source, out)
    plan = json.loads(out.read_text())
    assert len(plan["changes"]) == count
    assert sha256(base / "bars.npz") == before
    if count:
        assert plan["changes"][0]["after"] == 2  # actual event jump, never 1.5
        assert plan["unresolved"] == []
    else:
        assert plan["unresolved"][0]["reason"] == reason


def test_tampered_adjustment_original_stops_preparation(tmp_path):
    base = tmp_path / "base";make_fixture(base)
    source = tmp_path / "source";observation(source, [("20200102", 1)])
    next((source / "raw").glob("*.json")).write_text("{}")
    with pytest.raises(ValueError, match="原件摘要"):
        prepare(base, source, tmp_path / "plan.json")
