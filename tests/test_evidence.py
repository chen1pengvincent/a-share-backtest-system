"""Synthetic fixtures only: test integrity, review boundaries and offline transport."""
import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from lqw.data import open_snapshot
from lqw.evidence import (CONTRACTS, EvidenceError, import_pack, checked_pack, checked_source, review_pack,
                          review_status, publish_normalization, require_snapshot_review, source_preview)
from lqw.migration import export_workspace, import_workspace, MigrationError
from lqw.normalization import normalize_collections
from lqw.store import Store, canonical
from tests.test_migration import fake_build
from test_normalization import raw_collection, evidence_pack


def fixture(tmp_path):
    store, collection = raw_collection(tmp_path / "source")
    pack = evidence_pack(store)
    path = store.root / "fixture-evidence.json"
    path.write_text(canonical(pack))
    imported = import_pack(store, path)
    return store, collection, imported["id"]


def approve(store, identity):
    return review_pack(store, identity, {"contracts": dict.fromkeys(CONTRACTS, True),
        "source_review_confirmed": True, "review_note": "这是独立合成反例测试专用审查，不表示任何真实市场资料已经核验。"})


def test_import_deduplicates_sources_but_does_not_certify_historical_facts(tmp_path):
    store, collection, identity = fixture(tmp_path)
    doc = checked_pack(store, identity)
    assert review_status(store, doc)["status"] == "unreviewed"
    assert all(row["path"] == "evidence-sources/" + row["sha256"] + ".bin" for row in doc["pack"]["sources"])
    result = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert result["status"] == "blocked" and result["snapshot_id"] is None
    assert source_preview(store, identity, doc["pack"]["sources"][0]["id"])["text"].startswith("{")


def test_review_normalize_publish_and_portable_copy_cannot_grant_itself_authority(tmp_path):
    store, collection, identity = fixture(tmp_path)
    audit = approve(store, identity)
    output = normalize_collections(store, [collection], evidence_pack_id=identity)
    assert output["status"] == "completed", output["report"]["issues"]
    report = publish_normalization(store, output)
    require_snapshot_review(store, open_snapshot(store.root / "snapshots", output["snapshot_id"]))
    with patch("lqw.migration.build_identity", return_value=fake_build("evidence")):
        exported = export_workspace(store)
        imported = import_workspace(exported["path"], tmp_path / "imports")
    restored = Store(imported["path"])
    assert restored.get_document(audit["id"])["review_record_id"] == audit["id"]
    assert restored.get_document(report["id"])["snapshot_id"] == output["snapshot_id"]
    assert restored.meta("evidence_reviews") is None and restored.meta("normalized_snapshots") is None
    with pytest.raises(EvidenceError, match="本机审查"):
        require_snapshot_review(restored, open_snapshot(restored.root / "snapshots", output["snapshot_id"]))
    approve(restored, identity)
    # Even an approved pack does not establish a forged/imported snapshot's values.
    with pytest.raises(EvidenceError, match="重新整理"):
        require_snapshot_review(restored, open_snapshot(restored.root / "snapshots", output["snapshot_id"]))
    rebuilt = normalize_collections(restored, [collection], evidence_pack_id=identity)
    assert rebuilt["snapshot_id"] == output["snapshot_id"]
    assert rebuilt["report"]["source_review_id"] != output["report"]["source_review_id"]
    publish_normalization(restored, rebuilt)
    require_snapshot_review(restored, open_snapshot(restored.root / "snapshots", rebuilt["snapshot_id"]))
    original_reader = open_snapshot(store.root / "snapshots", output["snapshot_id"])
    restored_reader = open_snapshot(restored.root / "snapshots", output["snapshot_id"])
    assert original_reader.input_hash == restored_reader.input_hash


def test_incomplete_review_and_source_change_never_grant_authority(tmp_path):
    store, _, identity = fixture(tmp_path)
    with pytest.raises(EvidenceError):
        review_pack(store, identity, {"contracts": dict.fromkeys(CONTRACTS, True), "source_review_confirmed": "true", "review_note": "not confirmation"})
    doc = checked_pack(store, identity)
    source = doc["pack"]["sources"][0]
    path = store.root / source["path"]
    path.chmod(0o600)
    path.write_bytes(b"x" * path.stat().st_size)
    with pytest.raises(EvidenceError):
        approve(store, identity)
    assert store.meta("evidence_reviews") is None


def test_streamed_fact_import_checks_actual_line_count_and_encoding(tmp_path):
    store = Store(tmp_path / "source")
    folder = store.root / "evidence-sources"
    folder.mkdir()
    raw = (canonical({"date": "2024-01-02", "security_id": "SYN", "field": "raw_prices"}) + "\n").encode()
    path = folder / "facts.jsonl"
    path.write_bytes(raw)
    pack = {"schema_version": "lqw-evidence-pack-v1", "sources": [{"id": "facts", "path": "evidence-sources/facts.jsonl",
        "sha256": hashlib.sha256(raw).hexdigest(), "url": "https://example.org/synthetic-fixture", "retrieved_at": "2024-01-03T12:00:00+08:00"}],
        "fact_files": [{"table": "publications", "source_id": "facts", "rows": 2, "encoding": "canonical-jsonl"}]}
    manifest = store.root / "fixture.json"
    manifest.write_text(canonical(pack))
    with pytest.raises(EvidenceError, match="实际行数"):
        import_pack(store, manifest)
    assert not store.documents("evidence_pack")
    pack["fact_files"][0]["rows"] = 1
    manifest.write_text(canonical(pack))
    result = import_pack(store, manifest)
    assert checked_pack(store, result["id"])["pack"]["fact_files"][0]["rows"] == 1


def test_path_escape_symlink_and_duplicate_json_fields_are_rejected(tmp_path):
    store, _, _ = fixture(tmp_path)
    manifest = store.root / "fixture-evidence.json"
    pack = json.loads(manifest.read_text())
    for relative in ["../outside", "evidence-sources/../outside", "/private/tmp/outside"]:
        changed = copy.deepcopy(pack)
        changed["sources"][0]["path"] = relative
        manifest.write_text(canonical(changed))
        with pytest.raises(EvidenceError):
            import_pack(store, manifest)
    manifest.write_text('{"schema_version":"lqw-evidence-pack-v1","sources":[],"sources":[]}')
    with pytest.raises(EvidenceError, match="重复字段"):
        import_pack(store, manifest)


def test_missing_source_ownership_rejects_export(tmp_path):
    store, _, identity = fixture(tmp_path)
    source_id = checked_pack(store, identity)["source_ids"][0]
    with store.connect() as db:
        db.execute("DELETE FROM files WHERE owner_id=?", (source_id,))
    with patch("lqw.migration.build_identity", return_value=fake_build("evidence")):
        with pytest.raises(MigrationError):
            export_workspace(store)
