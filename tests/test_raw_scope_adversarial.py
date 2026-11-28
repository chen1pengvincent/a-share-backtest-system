"""Independent synthetic attacks on source-scoped exclusions and limit evidence.

No live vendor requests or Keychain access. These receipts are deliberately
synthetic and do not approve any real market sample or packaged application.
"""
import copy
import hashlib
import json
from unittest.mock import patch

import pytest

from lqw.data import canonical, open_snapshot
from lqw.evidence import EvidenceError, checked_pack, import_pack, publish_normalization, review_pack
from lqw.ingestion import collect_raw
from lqw.migration import MigrationError, export_workspace, import_workspace
from lqw.normalization import CONTRACTS, NormalizationError, normalize_collections, publication_value_hash
from lqw.store import Store
from test_ingestion import CODES, CONFIG, Vendor, response, vendor_rows
from test_normalization import evidence_pack, raw_collection, register_test_review
from tests.test_migration import fake_build


B_CODE = "200001.SZ"
SID = "TEST-BSE"
DAY = "2024-01-02"


def hashes(store):
    return {p.relative_to(store.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (store.root / "collections").rglob("*") if p.is_file()}


def extra_collection(store, job_letter="a", *, extra_api="stk_limit", extra_in_master=False):
    def override(payload, _):
        api, params = payload["api_name"], payload["params"]
        if api == "index_daily":
            return response(api, [vendor_rows(api, {"ts_code": "000300.SH", "trade_date": d})[0]
                                  for d in ("20240102", "20240103")])
        rows = vendor_rows(api, params)
        if api == extra_api:
            day = params.get("trade_date", params.get("start_date"))
            rows += vendor_rows(api, {"ts_code": B_CODE, "trade_date": day})
            return response(api, rows)
        if extra_in_master and api == "stock_basic" and params.get("exchange") == "SZSE" and params.get("list_status") == "L":
            rows.append({**rows[0], "ts_code": B_CODE, "symbol": B_CODE[:6]})
            return response(api, rows)
    with Vendor(override).client() as client:
        result = collect_raw(store, CONFIG, client=client, job_id="collect-" + job_letter * 32)
    assert result["status"] == "completed"
    return store.publish_collection(result["manifest_id"])["id"]


def scope_fixture(tmp_path, **kwargs):
    store = Store(tmp_path / "source")
    collection = extra_collection(store, **kwargs)
    pack = evidence_pack(store)
    pack["raw_scope_exclusions"] = [{
        "provider": "tushare", "api": "stk_limit", "code": B_CODE, "instrument_type": "b_share",
        "start_date": DAY, "end_date": "2024-01-03", "collection_ids": [collection],
        "source_refs": [pack["sources"][0]["id"]],
    }]
    return store, collection, pack


def normalized(store, collections, pack):
    identity = register_test_review(store, pack)
    return normalize_collections(store, collections, evidence_pack_id=identity)


def blocked(result, code=None):
    assert result["status"] == "blocked" and result["snapshot_id"] is None
    assert result["report"]["issues"]
    if code:
        assert code in {item["code"] for item in result["report"]["issues"]}


def exempt_fixture(tmp_path):
    store, collection = raw_collection(tmp_path / "source")
    pack = evidence_pack(store)
    add_exemption(pack)
    return store, collection, pack


def add_exemption(pack):
    assertion = next(row for row in pack["publications"]
                     if row["security_id"] == SID and row["date"] == DAY and row["field"] == "price_limits")
    exemption = {"date": DAY, "security_id": SID, "status": "unrestricted",
                 "source_refs": list(assertion["source_refs"])}
    pack["price_limit_exemptions"] = [exemption]
    assertion["value_sha256"] = publication_value_hash(DAY, SID, "price_limits", exemption)


def import_fixture(store, pack):
    path = store.root / "independent-scope-fixture.json"
    path.write_bytes(canonical(pack))
    return import_pack(store, path)["id"]


def approve_fixture(store, identity):
    return review_pack(store, identity, {"contracts": dict.fromkeys(CONTRACTS, True),
        "source_review_confirmed": True,
        "review_note": "独立合成反例专用审查；不证明真实 B 股排除、上市首日豁免或安装包已经验证。"})


def test_exact_exemption_overrides_vendor_limits_and_keeps_original_input(tmp_path):
    store, collection, pack = exempt_fixture(tmp_path)
    before = hashes(store)
    result = normalized(store, [collection], pack)
    assert result["status"] == "completed", result["report"]["issues"]
    bars = list(open_snapshot(store.root / "snapshots", result["snapshot_id"]).iter_rows("bars"))
    row = next(r for r in bars if r["security_id"] == SID and r["date"] == DAY)
    assert row["price_limit_status"] == "unrestricted"
    assert row["limit_up"] is None and row["limit_down"] is None
    origin = json.loads(row["row_provenance"])["market_inputs"]["stk_limit"][0]
    raw = vendor_rows("stk_limit", {"ts_code": CODES["BSE"], "trade_date": "20240102"})[0]
    assert origin["raw_row_sha256"] == hashlib.sha256(canonical(raw)).hexdigest()
    assert origin["raw_code"] == CODES["BSE"]
    other = next(r for r in bars if r["security_id"] == SID and r["date"] != DAY)
    assert other["price_limit_status"] == "limited"
    assert hashes(store) == before
    decisions = result["report"]["price_limit_decisions"]
    assert decisions["count"] == 1 and len(decisions["rows"]) == 1
    decision = decisions["rows"][0]
    assert decision["adopted_status"] == "unrestricted"
    assert decision["vendor_limits_overridden"] is True
    assert decision["exemption_sha256"] == hashlib.sha256(canonical(pack["price_limit_exemptions"][0])).hexdigest()
    assert decision["vendor_limits"][0]["value"] == raw
    assert decision["vendor_limits"][0]["provenance"] == origin


@pytest.mark.parametrize("mode", ["vendor_hash", "stripped_fact_hash", "missing_source", "duplicate"])
def test_exemption_needs_exact_fact_publication_and_unambiguous_source(tmp_path, mode):
    store, collection, pack = exempt_fixture(tmp_path)
    assertion = next(r for r in pack["publications"] if r["security_id"] == SID and r["date"] == DAY and r["field"] == "price_limits")
    fact = pack["price_limit_exemptions"][0]
    if mode == "vendor_hash":
        value = vendor_rows("stk_limit", {"ts_code": CODES["BSE"], "trade_date": "20240102"})[0]
        assertion["value_sha256"] = publication_value_hash(DAY, SID, "price_limits", value)
    elif mode == "stripped_fact_hash":
        assertion["value_sha256"] = publication_value_hash(DAY, SID, "price_limits", {k: v for k, v in fact.items() if k != "source_refs"})
    elif mode == "missing_source":
        fact["source_refs"] = ["nonexistent-evidence"]
    else:
        pack["price_limit_exemptions"].append(copy.deepcopy(fact))
    blocked(normalized(store, [collection], pack))


def test_exact_scope_exclusion_retains_raw_rows_and_reports_both_dates(tmp_path):
    store, collection, pack = scope_fixture(tmp_path)
    before = hashes(store)
    result = normalized(store, [collection], pack)
    assert result["status"] == "completed", result["report"]["issues"]
    audit = result["report"]["raw_scope_exclusions"]
    assert audit["count"] == 2 and len(audit["rows"]) == 2
    for item in audit["rows"]:
        raw = vendor_rows("stk_limit", {"ts_code": B_CODE, "trade_date": item["date"].replace("-", "")})[0]
        assert item["api"] == "stk_limit" and item["raw_code"] == B_CODE
        assert item["instrument_type"] == "b_share"
        assert item["raw_row_sha256"] == hashlib.sha256(canonical(raw)).hexdigest()
        assert item["provenance"]["collection_id"] == collection
        assert item["provenance"]["raw_row_sha256"] == item["raw_row_sha256"]
        assert item["exclusion_facts"][0]["collection_id"] == collection
        assert item["exclusion_facts"][0]["exclusion_sha256"] == hashlib.sha256(canonical(pack["raw_scope_exclusions"][0])).hexdigest()
    assert hashes(store) == before
    reader = open_snapshot(store.root / "snapshots", result["snapshot_id"])
    assert len(list(reader.iter_rows("bars"))) == 6
    assert {s["security_id"] for s in reader.metadata["securities"]} == {"TEST-SSE", "TEST-SZSE", "TEST-BSE"}
    assert normalized(store, [collection], pack)["snapshot_id"] == result["snapshot_id"]


@pytest.mark.parametrize("mode", ["wrong_api", "wrong_code", "one_date_only", "other_capture"])
def test_scope_does_not_spread_to_other_endpoint_code_date_or_capture(tmp_path, mode):
    store, collection, pack = scope_fixture(tmp_path)
    fact = pack["raw_scope_exclusions"][0]
    if mode == "wrong_api":
        fact["api"] = "daily"
    elif mode == "wrong_code":
        fact["code"] = "200002.SZ"
    elif mode == "one_date_only":
        fact["end_date"] = DAY
    else:
        collection = extra_collection(store, "b")
    blocked(normalized(store, [collection], pack))


def test_identical_rows_need_exclusion_for_every_capture_in_either_order(tmp_path):
    store, collection, pack = scope_fixture(tmp_path)
    other = extra_collection(store, "b")
    for order in ([collection, other], [other, collection]):
        blocked(normalized(store, order, pack), "RAW_SCOPE_EXCLUSION_SOURCE_MISSING")
    pack["raw_scope_exclusions"][0]["collection_ids"].append(other)
    before = hashes(store)
    result = normalized(store, [collection, other], pack)
    reverse = normalized(store, [other, collection], pack)
    assert result["status"] == reverse["status"] == "completed"
    assert result["report"]["raw_scope_exclusions"] == reverse["report"]["raw_scope_exclusions"]
    for row in result["report"]["raw_scope_exclusions"]["rows"]:
        assert {f["collection_id"] for f in row["exclusion_facts"]} == {collection, other}
        assert {row["provenance"]["collection_id"], row["provenance"]["identical_row_sources"][0]["collection_id"]} == {collection, other}
    assert hashes(store) == before


@pytest.mark.parametrize("mode", ["selected_master", "historical_alias", "vendor_mapping", "extra_master"])
def test_exclusion_cannot_hide_input_a_master_target_alias_or_mapping(tmp_path, mode):
    store, collection, pack = scope_fixture(tmp_path, extra_in_master=mode == "extra_master")
    fact = pack["raw_scope_exclusions"][0]
    if mode == "selected_master":
        fact["code"] = CODES["SSE"]
    elif mode == "historical_alias":
        pack["aliases"].append({"code": B_CODE, "security_id": "TEST-SSE", "effective_from": "1999-01-01",
                                "effective_to": "1999-12-31", "source_refs": list(fact["source_refs"])})
    elif mode == "vendor_mapping":
        pack["vendor_code_mappings"] = [{k: v for k, v in fact.items() if k != "instrument_type"} | {"security_id": "TEST-SSE"}]
    blocked(normalized(store, [collection], pack), "RAW_SCOPE_EXCLUSION_CONFLICT")


@pytest.mark.parametrize("mode", ["other_type", "free_reason", "overlap"])
def test_scope_has_no_generic_ignore_rule_or_order_dependent_overlap(tmp_path, mode):
    store, collection, pack = scope_fixture(tmp_path)
    fact = pack["raw_scope_exclusions"][0]
    if mode == "other_type":
        fact["instrument_type"] = "other"
    elif mode == "free_reason":
        fact["reason"] = "synthetic convenience exclusion"
    else:
        pack["raw_scope_exclusions"].append(copy.deepcopy(fact))
    with pytest.raises((NormalizationError, EvidenceError)):
        normalized(store, [collection], pack)


def test_exclusion_collection_reference_requires_collection_kind_before_import(tmp_path):
    store, _, pack = scope_fixture(tmp_path)
    wrong = "collection-" + "f" * 64
    store.add_document("strategy", {"name": "synthetic wrong kind"}, wrong)
    pack["raw_scope_exclusions"][0]["collection_ids"] = [wrong]
    with pytest.raises(EvidenceError):
        import_fixture(store, pack)
    assert not store.documents("evidence_pack") and not store.documents("evidence_source")


def test_dangling_exclusion_collection_blocks_checked_pack_and_export(tmp_path):
    store, collection, pack = scope_fixture(tmp_path)
    other = extra_collection(store, "b")
    pack["raw_scope_exclusions"][0]["collection_ids"].append(other)
    identity = import_fixture(store, pack)
    checked_pack(store, identity)
    with store.connect() as db:
        db.execute("DELETE FROM files WHERE owner_id=?", (other,))
        db.execute("DELETE FROM documents WHERE id=?", (other,))
    with pytest.raises(EvidenceError):
        checked_pack(store, identity)
    with patch("lqw.migration.build_identity", return_value=fake_build("scope-audit")):
        with pytest.raises(MigrationError):
            export_workspace(store)


def test_migration_preserves_exclusions_limits_and_raw_but_requires_local_review(tmp_path):
    store, collection, pack = scope_fixture(tmp_path)
    add_exemption(pack)
    identity = import_fixture(store, pack)
    approve_fixture(store, identity)
    result = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert result["status"] == "completed", result["report"]["issues"]
    publish_normalization(store, result)
    before = hashes(store)
    with patch("lqw.migration.build_identity", return_value=fake_build("scope-audit")):
        archive = export_workspace(store)
        imported = import_workspace(archive["path"], tmp_path / "imports")
    restored = Store(imported["path"])
    assert checked_pack(restored, identity)["pack"]["raw_scope_exclusions"] == pack["raw_scope_exclusions"]
    assert checked_pack(restored, identity)["pack"]["price_limit_exemptions"] == pack["price_limit_exemptions"]
    assert hashes(restored) == before
    assert restored.meta("evidence_reviews") is None
    blocked(normalize_collections(restored, [collection], evidence_pack_id=identity))
    approve_fixture(restored, identity)
    rebuilt = normalize_collections(restored, [collection], evidence_pack_id=identity)
    assert rebuilt["status"] == "completed", rebuilt["report"]["issues"]
    assert rebuilt["snapshot_id"] == result["snapshot_id"]


def test_extreme_vendor_limits_without_exemption_are_never_guessed_unrestricted(tmp_path):
    store = Store(tmp_path / "source")
    def extreme(day):
        return {**vendor_rows("stk_limit", {"ts_code": CODES["BSE"], "trade_date": day})[0],
                "up_limit": 99999, "down_limit": 0.001}
    def override(payload, _):
        api, params = payload["api_name"], payload["params"]
        if api == "index_daily":
            return response(api, [vendor_rows(api, {"ts_code": "000300.SH", "trade_date": d})[0]
                                  for d in ("20240102", "20240103")])
        if api == "stk_limit":
            rows = vendor_rows(api, params)
            return response(api, [extreme(row["trade_date"]) if row["ts_code"] == CODES["BSE"] else row for row in rows])
    with Vendor(override).client() as client:
        raw = collect_raw(store, CONFIG, client=client, job_id="collect-" + "c" * 32)
    collection = store.publish_collection(raw["manifest_id"])["id"]
    pack = evidence_pack(store)
    for row in pack["publications"]:
        if row["security_id"] == SID and row["field"] == "price_limits":
            row["value_sha256"] = publication_value_hash(row["date"], SID, "price_limits", extreme(row["date"].replace("-", "")))
    result = normalized(store, [collection], pack)
    assert result["status"] == "completed", result["report"]["issues"]
    rows = [r for r in open_snapshot(store.root / "snapshots", result["snapshot_id"]).iter_rows("bars") if r["security_id"] == SID]
    assert all(r["price_limit_status"] == "limited" for r in rows)
    assert all(r["limit_up"] == "99999" and r["limit_down"] == "0.001" for r in rows)
    assert result["report"]["price_limit_decisions"]["count"] == 0


def test_exclusion_source_reference_cannot_be_missing_at_import(tmp_path):
    store, _, pack = scope_fixture(tmp_path)
    pack["raw_scope_exclusions"][0]["source_refs"] = ["missing-source"]
    with pytest.raises(EvidenceError):
        import_fixture(store, pack)
    assert not store.documents("evidence_pack") and not store.documents("evidence_source")
