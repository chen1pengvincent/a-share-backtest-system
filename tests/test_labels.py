from copy import deepcopy
from decimal import Decimal
import pytest

from lqw.labels import LabelError, build_label_report

DAYS = [f"2024-01-{day:02d}" for day in (2, 3, 4, 5, 8, 9, 10, 11, 12, 15, 16, 17)]

def snapshot():
    return {"id": "fixture", "evidence": "synthetic", "price_basis": "raw", "calendar": DAYS,
            "quality": {"complete": True}, "securities": [{"security_id": "A", "list_date": DAYS[0]}],
            "corporate_actions": [], "bars": [{"date": day, "security_id": "A", "open": "10", "close": str(10 + index), "suspended": False}
                                                for index, day in enumerate(DAYS)]}

def report(data=None, **kwargs):
    return build_label_report(data or snapshot(), as_of=kwargs.pop("as_of", DAYS[-1]),
        anchor_start=kwargs.pop("anchor_start", DAYS[0]), anchor_end=kwargs.pop("anchor_end", DAYS[0]), **kwargs)

def test_horizons_are_exact_trading_sessions_and_independent_of_account_costs():
    result = report()
    assert [row["horizon"] for row in result["rows"]] == [1, 3, 5, 7, 10]
    for row in result["rows"]:
        assert row["entry_date"] == DAYS[1]
        assert row["label_end_date"] == DAYS[row["horizon"]]
        assert Decimal(row["return"]) == Decimal(row["horizon"]) / 10
    assert not result["executable_account_return"]

def test_future_values_cannot_mature_labels_early():
    first = report(as_of=DAYS[3])
    changed = snapshot()
    for bar in changed["bars"][4:]:
        bar["close"] = "100000"
    second = report(changed, as_of=DAYS[3])
    assert first == second
    assert [r["status"] for r in first["rows"]] == ["valid", "valid", "immature", "immature", "immature"]

def test_missing_rows_suspension_and_unknown_state_are_not_zero_return():
    for change, expected in [(lambda d: d["bars"].pop(1), "entry_or_exit_price_row_missing"),
                             (lambda d: d["bars"][1].update(suspended=True), "entry_or_exit_suspended"),
                             (lambda d: d["bars"][1].pop("suspended"), "suspension_state_unknown")]:
        data = snapshot()
        change(data)
        result = report(data)
        assert all(r["status"] == "invalid" and r["reason"] == expected and r["return"] is None for r in result["rows"])

def test_corporate_actions_block_only_intervening_windows():
    data = snapshot()
    data["corporate_actions"] = [{"security_id": "A", "ex_date": DAYS[3], "kind": "cash_dividend"}]
    rows = report(data)["rows"]
    assert rows[0]["status"] == "valid"
    assert all(row["reason"] == "corporate_action_requires_total_return_contract" for row in rows[1:])
    data["corporate_actions"][0]["ex_date"] = DAYS[1]
    assert all(row["status"] == "valid" for row in report(data)["rows"])


def test_phased_v2_entitlement_blocks_only_crossing_price_labels():
    from lqw.corporate_actions import VERSION, terms_hash
    def stage(day, terms):
        return {"date": day, "known_at": day + "T08:00:00+08:00", "source_refs": ["synthetic-fixture"],
                "terms": terms, "terms_sha256": terms_hash(terms)}
    data = snapshot()
    data["corporate_actions"] = [{"schema_version": VERSION, "id": "fixture-v2", "security_id": "A", "kind": "distribution",
        "stages": {"registration": stage(DAYS[1], {}),
                   "entitlement": stage(DAYS[2], {"retained_ratio": "1", "bonus_ratio": "0.1", "cash_per_old_share": "0"}),
                   "share_listing": stage(DAYS[3], {})}}]
    result = report(data)
    assert result["rows"][0]["status"] == "valid"
    assert all(row["reason"] == "corporate_action_requires_total_return_contract" for row in result["rows"][1:])
    data["corporate_actions"][0]["stages"]["entitlement"]["terms_sha256"] = "0" * 64
    with pytest.raises(LabelError, match="分阶段合同"):
        report(data)

def test_historical_pool_and_delisting_are_explicit():
    data = snapshot()
    data["securities"][0]["list_date"] = DAYS[1]
    assert report(data)["inactive_security_anchor_pairs"] == 1
    data["securities"][0]["list_date"] = DAYS[0]
    data["securities"][0]["delist_date"] = DAYS[4]
    assert report(data)["rows"][2]["reason"] == "delisted_before_label_end"

def test_summary_hash_covers_full_stream_and_limit_never_truncates():
    all_rows = report(anchor_end=DAYS[-1])
    summary = report(anchor_end=DAYS[-1], include_rows=False, max_rows=1)
    assert summary["rows_count"] == len(all_rows["rows"])
    assert summary["rows_sha256"] == all_rows["rows_sha256"]
    assert summary["summary"] == all_rows["summary"]
    with pytest.raises(LabelError, match="不能截断"):
        report(max_rows=1)


def test_detail_files_preserve_all_rows_and_exact_label_hash(tmp_path):
    from lqw.detail_store import DetailSink, DetailReader
    expected = report(anchor_end=DAYS[-1])
    sink = DetailSink(tmp_path.resolve() / "details", rows_per_file=2)
    actual = report(anchor_end=DAYS[-1], detail_sink=sink, max_rows=1)
    assert "rows" not in actual and actual["rows_included"] is False
    assert actual["rows_sha256"] == expected["rows_sha256"]
    assert actual["summary"] == expected["summary"]
    reader = DetailReader(tmp_path.resolve() / "details", actual["detail_refs"]["detail_id"])
    assert list(reader.iter_rows("labels")) == expected["rows"]

def test_duplicate_identity_bar_unknown_or_unverified_data_fails_closed():
    for modify in [lambda d: d["bars"].append(deepcopy(d["bars"][0])),
                   lambda d: d.update(evidence="real_unverified"),
                   lambda d: d.update(evidence="verified"),
                   lambda d: d["securities"].append(deepcopy(d["securities"][0]))]:
        data = snapshot()
        modify(data)
        with pytest.raises(LabelError):
            report(data)


def test_real_labels_need_publication_times_and_late_data_stays_pending():
    data = snapshot()
    data["evidence"] = "verified"
    data["quality"]["validated_contracts"] = ["identity", "calendar", "raw_prices", "corporate_actions", "point_in_time"]
    assert all(row["reason"] == "price_publication_time_unknown" for row in report(data)["rows"])
    for bar in data["bars"]:
        bar["known_at"] = bar["date"] + "T15:00:00+08:00"
    data["bars"][1]["known_at"] = DAYS[3] + "T15:01:00+08:00"
    result = report(data, as_of=DAYS[3], decision_time="15:00")
    assert result["rows"][0]["status"] == "immature"
    assert result["rows"][0]["reason"] == "price_not_public_at_cutoff"
    assert report(data, as_of=DAYS[4])["rows"][0]["status"] == "valid"
    data["bars"][1]["known_at"] = DAYS[1] + "T15:00:00"
    assert report(data)["rows"][0]["reason"] == "price_publication_time_unknown"

def test_stream_and_legacy_labels_are_exact_and_keep_at_most_ten_dates(tmp_path):
    from lqw.data import write_snapshot, read_snapshot, open_snapshot
    data = snapshot()
    data.update(benchmark=[], schema_version="lqw-snapshot-v1")
    # Use the actual writer's public schema version instead of assuming a format.
    from lqw.data import SCHEMA_VERSION
    data["schema_version"] = SCHEMA_VERSION
    root = tmp_path/"snapshots"
    info = write_snapshot(root,data)
    loaded = read_snapshot(root,info["id"])
    reader = open_snapshot(root,info["id"])
    args = {"as_of":DAYS[-1],"anchor_start":DAYS[0],"anchor_end":DAYS[-1],"include_rows":False}
    expected = build_label_report(loaded,**args)
    actual = build_label_report(reader,**args)
    assert actual == expected
    assert actual["peak_buffered_bar_rows"] <= 10
    assert actual["rows_count"] == len(DAYS)*5


def test_evening_publication_and_explicit_cutoff():
    data=snapshot()
    for bar in data["bars"]:
        bar["known_at"] = bar["date"]+"T16:00:00+08:00"
    assert report(data,as_of=DAYS[1])["rows"][0]["status"] == "valid"
    assert report(data,as_of=DAYS[1],decision_time="15:00")["rows"][0]["status"] == "immature"
    data["bars"][1]["known_at"] = DAYS[1]+"T21:31:00+08:00"
    assert report(data,as_of=DAYS[1])["rows"][0]["status"] == "immature"
    for bad in ("14:59","24:00","21:30Z",True):
        with pytest.raises(LabelError):
            report(data,decision_time=bad)


def test_validation_does_not_ignore_bad_rows_outside_requested_window(tmp_path):
    data=snapshot()
    data["bars"][-1]["security_id"]="UNKNOWN"
    with pytest.raises(LabelError):
        report(data,as_of=DAYS[1])
