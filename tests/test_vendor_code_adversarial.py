"""Independent synthetic counterexamples for provider symbols versus trading codes.

All HTTP traffic uses the existing MockTransport. Synthetic review receipts in
these tests do not certify the real 2025 BSE sample or any shipped application.
"""
import hashlib
import json
from unittest.mock import patch

import pytest

from lqw.data import canonical, open_snapshot
from lqw.evidence import EvidenceError, import_pack, checked_pack, review_pack, publish_normalization
from lqw.ingestion import collect_raw
from lqw.migration import MigrationError, export_workspace, import_workspace
from lqw.normalization import CONTRACTS, NormalizationError, normalize_collections, publication_value_hash
from lqw.store import Store
from test_ingestion import CODES, CONFIG, Vendor, response, vendor_rows
from test_normalization import raw_collection, evidence_pack, register_test_review
from tests.test_migration import fake_build


SID = "TEST-BSE"
VENDOR_CODE = CODES["BSE"]
TRADING_CODE = "830047.BJ"
APIS = ("daily", "adj_factor", "stk_limit", "suspend_d", "stock_st")


def mapped_fixture(tmp_path):
    store, collection = raw_collection(tmp_path / "source")
    pack = evidence_pack(store)
    alias = next(row for row in pack["aliases"] if row["security_id"] == SID)
    alias["effective_from"] = "2024-01-04"
    pack["aliases"].append({**alias, "code": TRADING_CODE, "effective_from": "2000-01-01",
                            "effective_to": "2024-01-03"})
    pack["vendor_code_mappings"] = [
        {"provider": "tushare", "api": api, "code": VENDOR_CODE, "security_id": SID,
         "start_date": "2024-01-02", "end_date": "2024-01-03", "collection_ids": [collection],
         "source_refs": list(alias["source_refs"])} for api in APIS]
    return store, collection, pack


def second_collection(store):
    def override(payload, _):
        if payload["api_name"] == "index_daily":
            return response("index_daily", [vendor_rows("index_daily", {"ts_code": "000300.SH", "trade_date": day})[0]
                                             for day in ("20240102", "20240103")])
    with Vendor(override).client() as client:
        result = collect_raw(store, CONFIG, client=client, job_id="collect-" + "b" * 32)
    return store.publish_collection(result["manifest_id"])["id"]


def normalize(store, collections, pack):
    identity = register_test_review(store, pack)
    return normalize_collections(store, collections, evidence_pack_id=identity)


def assert_blocked(result):
    assert result["status"] == "blocked"
    assert result["snapshot_id"] is None
    assert result["report"]["issues"]


def approve_synthetic(store, identity):
    return review_pack(store, identity, {"contracts": dict.fromkeys(CONTRACTS, True),
        "source_review_confirmed": True,
        "review_note": "仅为供应商代码映射的独立合成反例审查，不代表任何真实市场事实获准或任何已发布应用通过。"})


def import_synthetic_pack(store, pack):
    path = store.root / "synthetic-vendor-mapping.json"
    path.write_bytes(canonical(pack))
    return import_pack(store, path)["id"]


def raw_file_hashes(store):
    return {path.relative_to(store.root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (store.root / "collections").rglob("*") if path.is_file()}


def test_original_vendor_rows_and_hashes_survive_mapping_and_repeat_normalization(tmp_path):
    store, collection, pack = mapped_fixture(tmp_path)
    before = raw_file_hashes(store)
    result = normalize(store, [collection], pack)
    assert result["status"] == "completed", result["report"]["issues"]
    reader = open_snapshot(store.root / "snapshots", result["snapshot_id"])
    rows = [row for row in reader.iter_rows("bars") if row["security_id"] == SID]
    assert len(rows) == 2
    assert {row["trading_code"] for row in rows} == {TRADING_CODE}
    receipts = {row["id"]: row["response_sha256"] for row in store.get_document(collection)["receipts"]}
    for row in rows:
        provenance = json.loads(row["row_provenance"])
        assert provenance["api"] == "daily" and provenance["raw_code"] == VENDOR_CODE
        for api in ("daily", "adj_factor", "stk_limit"):
            original = vendor_rows(api, {"ts_code": VENDOR_CODE, "trade_date": row["date"].replace("-", "")})[0]
            recorded = provenance["market_inputs"][api][0]
            assert recorded["raw_code"] == VENDOR_CODE
            assert recorded["raw_row_sha256"] == hashlib.sha256(canonical(original)).hexdigest()
            assert recorded["response_sha256"] == receipts[recorded["receipt_id"]]
            resolved = recorded["identity_resolutions"]
            assert len(resolved) == 1
            assert resolved[0]["collection_id"] == collection
            assert resolved[0]["api"] == api and resolved[0]["raw_code"] == VENDOR_CODE
            assert resolved[0]["security_id"] == SID and resolved[0]["date"] == row["date"]
            mapping = next(item for item in pack["vendor_code_mappings"] if item["api"] == api)
            assert resolved[0]["mapping_sha256"] == hashlib.sha256(canonical(mapping)).hexdigest()
    assert reader.metadata["aliases"] == pack["aliases"]
    again = normalize(store, [collection], pack)
    assert again["snapshot_id"] == result["snapshot_id"]
    assert raw_file_hashes(store) == before


def test_mapping_does_not_authorize_same_rows_from_another_capture(tmp_path):
    store, collection, pack = mapped_fixture(tmp_path)
    other = second_collection(store)
    assert other != collection
    assert_blocked(normalize(store, [other], pack))


def test_endpoint_binding_cannot_be_reused_for_factor_or_limit_rows(tmp_path):
    store, collection, pack = mapped_fixture(tmp_path)
    pack["vendor_code_mappings"] = [row for row in pack["vendor_code_mappings"] if row["api"] == "daily"]
    assert_blocked(normalize(store, [collection], pack))


def test_overlapping_vendor_bindings_cannot_choose_a_security_by_list_order(tmp_path):
    store, collection, pack = mapped_fixture(tmp_path)
    same_slot = dict(pack["vendor_code_mappings"][0], security_id="TEST-SSE")
    pack["vendor_code_mappings"].append(same_slot)
    for mappings in (pack["vendor_code_mappings"], list(reversed(pack["vendor_code_mappings"]))):
        changed = {**pack, "vendor_code_mappings": mappings}
        with pytest.raises(NormalizationError, match="VENDOR_CODE_MAPPING_OVERLAP"):
            normalize(store, [collection], changed)


def test_mapping_collection_id_cannot_reference_another_document_kind(tmp_path):
    store, _, pack = mapped_fixture(tmp_path)
    wrong_kind = "collection-" + "f" * 64
    store.add_document("strategy", {"name": "synthetic wrong-kind reference"}, wrong_kind)
    pack["vendor_code_mappings"][0]["collection_ids"] = [wrong_kind]
    with pytest.raises(EvidenceError):
        import_synthetic_pack(store, pack)
    assert not store.documents("evidence_pack")
    assert not store.documents("evidence_source")


@pytest.mark.parametrize("mode", ["absent", "two_codes", "mapping_conflicts_with_real_alias"])
def test_vendor_mapping_never_invents_or_selects_ambiguous_actual_trading_code(tmp_path, mode):
    store, collection, pack = mapped_fixture(tmp_path)
    historical = next(row for row in pack["aliases"] if row["code"] == TRADING_CODE)
    if mode == "absent":
        historical["effective_to"] = "2024-01-01"
    elif mode == "two_codes":
        pack["aliases"].append({**historical, "code": "830048.BJ"})
    else:
        pack["aliases"].append({**historical, "code": VENDOR_CODE, "security_id": "TEST-SSE"})
    assert_blocked(normalize(store, [collection], pack))


def test_publication_hash_must_bind_unmodified_vendor_code_in_original_price_row(tmp_path):
    store, collection, pack = mapped_fixture(tmp_path)
    assertion = next(row for row in pack["publications"] if row["security_id"] == SID and row["field"] == "raw_prices")
    rewritten = vendor_rows("daily", {"ts_code": VENDOR_CODE, "trade_date": assertion["date"].replace("-", "")})[0]
    rewritten["ts_code"] = TRADING_CODE
    assertion["value_sha256"] = publication_value_hash(assertion["date"], SID, "raw_prices", rewritten)
    result = normalize(store, [collection], pack)
    assert_blocked(result)
    assert result["report"]["contracts"]["point_in_time"]["status"] == "blocked"


def test_identical_rows_do_not_gain_first_collection_mapping_authority_by_input_order(tmp_path):
    store, collection, pack = mapped_fixture(tmp_path)
    other = second_collection(store)
    for order in ([collection, other], [other, collection]):
        assert_blocked(normalize(store, order, pack))
    for mapping in pack["vendor_code_mappings"]:
        mapping["collection_ids"] = [collection, other]
    allowed = normalize(store, [collection, other], pack)
    assert allowed["status"] == "completed", allowed["report"]["issues"]
    rows = list(open_snapshot(store.root / "snapshots", allowed["snapshot_id"]).iter_rows("bars"))
    for row in rows:
        origins = json.loads(row["row_provenance"])["identity_resolutions"]
        assert {item["collection_id"] for item in origins} == {collection, other}
    reversed_input = normalize(store, [other, collection], pack)
    assert reversed_input["status"] == "completed", reversed_input["report"]["issues"]
    assert list(open_snapshot(store.root / "snapshots", reversed_input["snapshot_id"]).iter_rows("bars")) == rows


def test_mapping_collection_reference_is_checked_even_without_published_snapshot(tmp_path):
    store, collection, pack = mapped_fixture(tmp_path)
    other = second_collection(store)
    for mapping in pack["vendor_code_mappings"]:
        mapping["collection_ids"] = [collection, other]
    identity = import_synthetic_pack(store, pack)
    checked_pack(store, identity)
    # Remove only a synthetic, otherwise unreferenced collection from this
    # temporary workspace: the evidence-pack mapping is now its sole dangling edge.
    with store.connect() as db:
        db.execute("DELETE FROM files WHERE owner_id=?", (other,))
        db.execute("DELETE FROM documents WHERE id=?", (other,))
    with pytest.raises(EvidenceError):
        checked_pack(store, identity)
    with patch("lqw.migration.build_identity", return_value=fake_build("vendor-audit")):
        with pytest.raises(MigrationError):
            export_workspace(store)


def test_migration_preserves_mapping_and_raw_bytes_but_does_not_transfer_review_authority(tmp_path):
    store, collection, pack = mapped_fixture(tmp_path)
    identity = import_synthetic_pack(store, pack)
    approve_synthetic(store, identity)
    result = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert result["status"] == "completed", result["report"]["issues"]
    publish_normalization(store, result)
    before = raw_file_hashes(store)
    with patch("lqw.migration.build_identity", return_value=fake_build("vendor-audit")):
        archive = export_workspace(store)
        imported = import_workspace(archive["path"], tmp_path / "imports")
    restored = Store(imported["path"])
    assert checked_pack(restored, identity)["pack"]["vendor_code_mappings"] == pack["vendor_code_mappings"]
    assert raw_file_hashes(restored) == before
    assert restored.meta("evidence_reviews") is None
    assert_blocked(normalize_collections(restored, [collection], evidence_pack_id=identity))
    approve_synthetic(restored, identity)
    rebuilt = normalize_collections(restored, [collection], evidence_pack_id=identity)
    assert rebuilt["status"] == "completed", rebuilt["report"]["issues"]
    assert rebuilt["snapshot_id"] == result["snapshot_id"]
