"""Reviewed benchmark identities, preserved precision, and fail-closed inputs."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_reports import _benchmark_comparisons
from scripts.v04_readiness_benchmarks import load_reviewed_benchmarks


ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location("benchmark_test_builder", ROOT / "scripts/v04_readiness_build_dataset.py")
BUILDER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILDER)
REQUIRED = ["2011-12-30", "2012-01-04", "2012-01-05"]
IDENTITIES = [
    ("CSI300", "price_index", "000300.SH", "沪深300", "沪深300指数", "SSE", "20050408", "中证指数有限公司、上海证券交易所"),
    ("CSI300", "total_return", "H00300.CSI", "300收益", "沪深300全收益指数", "CSI", "20050408", "中证指数有限公司"),
    ("CSI_ALL", "price_index", "000985.CSI", "中证全指", "中证全指指数", "CSI", "20110802", "中证指数有限公司"),
    ("CSI_ALL", "total_return", "H00985.CSI", "中证全指全收益", "中证全指全收益指数", "CSI", "20110802", "中证指数有限公司"),
]


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def sha(value):
    return hashlib.sha256(value).hexdigest()


class Fixture:
    def __init__(self, root):
        self.root, self.sources = root, []
        self.review = {"schema": "v04-reviewed-benchmarks-1", "entries": []}
        for series, kind, code, name, fullname, market, listed, publisher in IDENTITIES:
            identity = self.retain("index_basic", {"ts_code": code, "market": market}, [{
                "ts_code": code, "name": name, "fullname": fullname, "market": market,
                "publisher": publisher, "category": "规模指数", "base_date": "20041231", "list_date": listed}])
            prices = ["100", "105", "110"] if kind == "price_index" else ["100", "106", "112"]
            source = self.retain("index_daily", {"ts_code": code, "start_date": "20111230", "end_date": "20120105"}, [
                {"ts_code": code, "trade_date": day.replace("-", ""), "close": close}
                for day, close in zip(REQUIRED, prices, strict=True)])
            self.review["entries"].append({"series_id": series, "kind": kind, "ts_code": code,
                "identity_body_sha256": identity["body_sha256"], "series_body_sha256": source["body_sha256"]})

    def retain(self, api, params, rows):
        fields = list(rows[0]); n = len(self.sources)
        body = self.root / f"body-{n}.json"; receipt = self.root / f"receipt-{n}.json"
        raw = encoded({"code": 0, "data": {"fields": fields, "items": [[r[k] for k in fields] for r in rows], "has_more": False}})
        body.write_bytes(raw)
        result = {"accepted": True, "at_limit": False, "business_code": 0, "http_status": 200,
            "response_sha256": sha(raw), "row_count": len(rows)}
        receipt.write_bytes(encoded({"body_sha256": sha(raw), "call": {"api": api, "params": params, "limit": 6000},
            "result": result}))
        source = {"api": api, "params": params, "body_path": str(body), "body_sha256": sha(raw),
            "receipt_path": str(receipt), "receipt_sha256": sha(receipt.read_bytes()), "id": sha(receipt.read_bytes()),
            "accepted": True, "at_limit": False, "wire_has_more": False, "row_count": len(rows),
            "captured_at": "2026-10-24T09:00:00+00:00", "availability_disposition": "selected_complete_request"}
        self.sources.append(source)
        return source

    def source(self, code="H00300.CSI", api="index_daily"):
        return next(x for x in self.sources if x["api"] == api and x["params"]["ts_code"] == code)

    def edit_body(self, mutate, *, code="H00300.CSI", api="index_daily", raw_transform=None):
        source = self.source(code, api); body = Path(source["body_path"]); receipt = Path(source["receipt_path"])
        old_sha = source["body_sha256"]; wire = json.loads(body.read_bytes()); mutate(wire)
        raw = encoded(wire)
        if raw_transform: raw = raw_transform(raw)
        body.write_bytes(raw); new_sha = sha(raw)
        source.update(body_sha256=new_sha, row_count=len(wire["data"]["items"]))
        proof = json.loads(receipt.read_bytes()); proof["body_sha256"] = new_sha
        proof["result"].update(response_sha256=new_sha, row_count=source["row_count"])
        receipt.write_bytes(encoded(proof)); source["receipt_sha256"] = sha(receipt.read_bytes())
        for entry in self.review["entries"]:
            for key in ("identity_body_sha256", "series_body_sha256"):
                if entry[key] == old_sha: entry[key] = new_sha

    def edit_receipt(self, mutate):
        source = self.source(); path = Path(source["receipt_path"])
        value = json.loads(path.read_bytes()); mutate(value); path.write_bytes(encoded(value))
        source["receipt_sha256"] = sha(path.read_bytes())

    def originals(self):
        p = self.root / "index.json"; p.write_bytes(encoded(self.sources))
        return BUILDER.Originals([p])

    def run(self, *, dates=REQUIRED, review=None):
        return load_reviewed_benchmarks(self.originals(), self.review if review is None else review, required_dates=dates)


@pytest.fixture
def data(tmp_path):
    return Fixture(tmp_path)


def test_four_real_categories_reach_report_without_inventing_total_returns(data):
    original = deepcopy(data.review); result = data.run()
    assert data.review == original
    assert set(result) == {"CSI300", "CSI_ALL"}
    for versions in result.values():
        assert [v["kind"] for v in versions] == ["price_index", "total_return"]
        assert [v["rows"][-1]["close"] for v in versions] == ["110", "112"]
        assert all(v["historical_signal_visibility_granted"] is False for v in versions)
        assert all(v["source_refs"] == sorted({v["identity_body_sha256"], v["series_body_sha256"]}) for v in versions)
    summaries, comparisons = _benchmark_comparisons(result, [
        {"date": REQUIRED[1], "equity": "1080"}, {"date": REQUIRED[2], "equity": "1150"}],
        "1000", True, REQUIRED[0])
    assert all(value["status"] == "known" and not value["missing_kinds"] for value in summaries.values())
    assert {x["net_return"] for x in comparisons} == {"0.1", "0.12"}


def test_no_review_is_explicitly_empty_without_reading_sources():
    class NoReads:
        @property
        def sources(self): raise AssertionError("unreviewed data must not be read")
    assert load_reviewed_benchmarks(NoReads(), None, required_dates=[]) == {}


@pytest.mark.parametrize("change", ["schema", "missing_kind", "duplicate_kind", "wrong_code", "price_for_total", "bad_hash", "extra_field", "unhashable_kind"])
def test_review_must_bind_exactly_four_independent_categories(data, change):
    r = data.review
    if change == "schema": r["schema"] = "old"
    elif change == "missing_kind": r["entries"].pop()
    elif change == "duplicate_kind": r["entries"][-1] = deepcopy(r["entries"][0])
    elif change == "wrong_code": r["entries"][1]["ts_code"] = "H00300.SH"
    elif change == "price_for_total": r["entries"][1]["series_body_sha256"] = r["entries"][0]["series_body_sha256"]
    elif change == "bad_hash": r["entries"][1]["series_body_sha256"] = "not-a-sha"
    elif change == "extra_field": r["entries"][1]["fallback"] = "price_index"
    else: r["entries"][1]["kind"] = []
    with pytest.raises(ResearchBlocked): data.run()


@pytest.mark.parametrize("change", ["fullname", "market", "publisher", "duplicate_identity"])
def test_identity_bytes_are_checked_even_when_reviewed_hash_is_valid(data, change):
    def mutate(w):
        fields = w["data"]["fields"]; values = w["data"]["items"][0]
        if change == "duplicate_identity": w["data"]["items"].append(deepcopy(values))
        else: values[fields.index(change)] = {"fullname": "沪深300净收益指数", "market": "SSE", "publisher": "未核机构"}[change]
    data.edit_body(mutate, api="index_basic")
    with pytest.raises(ResearchBlocked): data.run()


@pytest.mark.parametrize("change", ["body_changed", "receipt_changed", "request_mismatch", "receipt_body_mismatch", "wire_has_more", "wire_top_has_more", "at_limit", "row_cap"])
def test_hash_receipt_and_actual_wire_completeness_all_fail_closed(data, change):
    source = data.source()
    if change == "body_changed": Path(source["body_path"]).write_bytes(b"changed")
    elif change == "receipt_changed": Path(source["receipt_path"]).write_bytes(b"changed")
    elif change == "request_mismatch": data.edit_receipt(lambda r:r["call"]["params"].update(ts_code="000300.SH"))
    elif change == "receipt_body_mismatch": data.edit_receipt(lambda r:r.update(body_sha256="0" * 64))
    elif change == "wire_has_more": data.edit_body(lambda w:w["data"].update(has_more=True))
    elif change == "wire_top_has_more": data.edit_body(lambda w:w.update(hasMore=True))
    elif change == "at_limit": source["at_limit"] = True
    else: data.edit_receipt(lambda r:r["call"].update(limit=3))
    with pytest.raises(ResearchBlocked): data.run()


@pytest.mark.parametrize("change", ["duplicate_date", "wrong_code", "invalid_date", "missing_baseline", "missing_tail"])
def test_no_row_selection_deduplication_or_scope_shrinkage(data, change):
    def mutate(w):
        rows = w["data"]["items"]
        if change == "duplicate_date": rows.append(deepcopy(rows[0]))
        elif change == "wrong_code": rows[0][0] = "000300.SH"
        elif change == "invalid_date": rows[0][1] = "20120230"
        elif change == "missing_baseline": rows.pop(0)
        else: rows.pop()
    data.edit_body(mutate)
    with pytest.raises(ResearchBlocked): data.run()


@pytest.mark.parametrize("close", [None, True, "0", "-1", "NaN", "Infinity", "not-a-price"])
def test_all_retained_close_values_are_finite_positive_numbers(data, close):
    data.edit_body(lambda w:w["data"]["items"][0].__setitem__(2, close))
    with pytest.raises(ResearchBlocked): data.run()


@pytest.mark.parametrize("dates", [[], [REQUIRED[0], REQUIRED[0]], "20120104", None])
def test_required_scope_is_explicit_nonempty_and_unique(data, dates):
    with pytest.raises(ResearchBlocked): data.run(dates=dates)


def test_missing_prebaseline_warmup_is_not_fabricated_or_misclassified(data):
    result = data.run()
    assert all("2011-08-02" not in {row["date"] for row in v["rows"]}
        for versions in result.values() for v in versions)
    with pytest.raises(ResearchBlocked): data.run(dates=["2011-08-02", *REQUIRED])


def test_raw_numeric_json_precision_survives_shared_reader_float_decode(data):
    token = b"1234567890.1234567890123456789"
    data.edit_body(lambda w:w["data"]["items"][0].__setitem__(2, "PRECISE_CLOSE"),
        raw_transform=lambda b:b.replace(b'"PRECISE_CLOSE"', token))
    value = data.run()["CSI300"][1]["rows"][0]["close"]
    assert value == token.decode()


def test_explicit_review_does_not_switch_to_an_unreviewed_complete_version(data):
    good = deepcopy(data.source()); data.edit_body(lambda w:w["data"]["items"].pop())
    # Retain a separately named complete version, while the review still names
    # the incomplete one. Finding another complete response is not permission
    # to change the reviewed binding.
    data.retain("index_daily", deepcopy(good["params"]), [
        {"ts_code": "H00300.CSI", "trade_date": d.replace("-", ""), "close": "999"} for d in REQUIRED])
    with pytest.raises(ResearchBlocked): data.run()
