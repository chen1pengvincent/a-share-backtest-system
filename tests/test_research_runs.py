"""The normal versioned entry must retain economic controls and actual evidence."""
import json
import time

import pytest

from lqw.contracts import ResearchBlocked
from lqw.daily_backtests import DailyBacktests
from lqw.daily_comparison import compare
from lqw.research_assets import save_version
from lqw.research_runs import Runs
from lqw.research_runs_market import factor_coverage, observe
from lqw.store import Store
from test_data_integrity import make_fixture, spec_fixture


def test_macro_observation_allows_index_only_and_preserves_missing_endpoints(tmp_path):
    data = tmp_path / "panel"
    make_fixture(data)
    original = json.loads((data / "meta.json").read_text())
    original["benchmarks"] = {"CSI300": {"ts_code": "000300.SH", "rows": [
        {"date": "2020-01-02", "close": "3000"}, {"date": "2020-01-06", "close": "3300"}]}}
    (data / "meta.json").write_text(json.dumps(original))
    period = {"start": "2020-01-02", "end": "2020-01-06"}
    result = observe(data, period, [], ["CSI300"])
    curve = result["series"][0]
    assert (curve["unit"], curve["change"], curve["excess"]) == ("点", .1, 0)
    assert curve["points"][1] == {"date": "2020-01-03", "raw": None, "change": None}
    assert curve["missing_days"] == 1
    partial = observe(data, {**period, "start": "2020-01-03"}, ["000001.SZ"], ["CSI300"])
    assert partial["series"][0]["unit"] == "元"
    assert partial["series"][1]["missing_days"] == 1
    assert partial["series"][1]["change"] is None
    assert all(s["excess"] is None for s in partial["series"])
    bars = factor_coverage(data, {"kind":"momentum", "window":2}, "2020-01-01", "2020-01-06",
                           ["000001.SZ"], "subset", 2)
    assert (bars["needed"], bars["first_bar_coverage"], bars["securities"]) == (3, 0, 1)
    assert bars["observed"] == bars["sessions"] and bars["label_calendar_sessions"] <= bars["sessions"]
    with pytest.raises(ResearchBlocked):
        observe(data, period, [], ["unavailable"])


def test_combo_uses_three_original_accounts_and_only_gates_new_risk(tmp_path):
    data = tmp_path / "panel"
    make_fixture(data)
    store = Store(tmp_path / "workspace", allow_standard_sqlite=True)
    manager = DailyBacktests(store.root, data=data)
    runs = Runs(store, manager)

    def asset(kind, definition):
        return save_version(store, {"asset_type": kind, "name": definition["name"], "definition": definition,
                                    "family_id": "test-" + kind})
    spec = spec_fixture()
    spec["entry"]["threshold"] = "-1"
    period = asset("macro-period", {"name":"单日观察", "start":"2020-01-02", "end":"2020-01-02", "rationale":"历史比较"})
    factor = asset("factor", {"name":"两日动量","kind":"momentum","window":2,"price_basis":"raw"})
    strategy = asset("strategy", spec)
    combo = asset("combo", {"name":"三组记录", "macro_id":period["id"], "strategy_id":strategy["id"],
                            "factor_id":factor["id"], "layer":{"uses":["rank"],"direction":"descending"}})
    request = {"type":"combo", "asset_id":combo["id"], "scope":"subset","codes":["000001.SZ"],
                          "dataset_id":manager.info()["dataset_identity"],"question":"哪个信号首次改变",
                          "start":"2020-01-01","end":"2020-01-07","cash":"1000000","profile":"historical",
                          "submission_key":"draft-d144aadbd2a2410a9f7f88360c44663e"}
    record = runs.create(request)
    try:
        assert runs.create(request)["id"] == record["id"]
        stop = time.monotonic() + 40
        while time.monotonic() < stop and record["status"] in {"running","queued"}:
            time.sleep(.15)
            record = runs.detail(record["id"])
        assert record["status"] == "completed", record
        results = []
        for arm in record["children"]:
            result = manager.directory(arm["id"]) / "result"
            assert json.loads((result / "verification.json").read_text())["passed"]
            decisions = [json.loads(line) for line in (result / "decisions-run.jsonl").read_text().splitlines()]
            results.append(next(row for row in decisions if row["date"] == "2020-01-03"))
        assert results[0]["candidates"] and results[1]["candidates"]
        assert results[2]["evaluation"]["status"] == "macro_disallow"
        assert results[2]["evaluation"]["macro"]["rule_version"] == period["id"]
        assert results[2]["candidates"] == []
        assert not results[2]["plan"]["orders"]
        dirs = [manager.directory(a["id"])/"result" for a in record["children"]]
        delta = compare(dirs[1], dirs[2])
        assert delta["first_decision_difference"]["left_date"] == "2020-01-03"
        assert delta["same_control_conditions"] and delta["macro_window_changed"]
        assert runs.create(request)["id"] == record["id"]
        assert len(store.documents("research_run")) == 1
        store.set_meta("research-run-status/" + record["id"], "running")
        reopened = Runs(store, manager)
        assert reopened.detail(record["id"])["status"] == "completed"
        assert not store.documents("v04_schedule") and not store.documents("v04_account_binding")
    finally:
        manager.close()
