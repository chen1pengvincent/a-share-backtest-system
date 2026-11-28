from pathlib import Path
import pytest

from lqw.ingestion import collect_raw, validate_collection
from lqw.migration import export_workspace, import_workspace, MigrationError
from lqw.store import Store, StoreError


class OneCalendarReply:
    _attempts = 1

    def request(self, api, params, *, limit):
        assert api == "trade_cal"
        rows = [{"exchange": params["exchange"], "cal_date": "20240102", "is_open": 1, "pretrade_date": "20231229"}]
        return {"api": api, "status": "accepted", "accepted": True, "attempts": 1,
                "business_code": 0, "http_status": 200, "rows": rows, "row_count": 1,
                "at_limit": False, "response_sha256": "a" * 64}


def collected(store):
    return collect_raw(store, {"start_date": "2024-01-02", "end_date": "2024-01-02"},
                       client=OneCalendarReply(), max_requests=1)


def test_raw_collection_files_and_receipts_survive_migration(tmp_path):
    source = Store(tmp_path / "source")
    result = collected(source)
    document = source.publish_collection(result["manifest_id"])
    assert document["status"] == "partial" and document["quality"]["complete"] is False
    task = source.enqueue("data_collect", {"job_id": result["job_id"]})
    source.claim("test")
    source.publish_result(task["id"], result)
    exported = export_workspace(source)
    imported = Store(import_workspace(exported["path"], tmp_path / "destination")["path"])
    assert imported.get_document(document["id"]) == document
    assert validate_collection(imported.root, result["manifest_id"]) == validate_collection(source.root, result["manifest_id"])
    assert not (imported.root / ".ingestion-staging").exists()
    raw_file = next((source.root / "collections").rglob("*.parquet"))
    # Published shards are now read-only; simulate external corruption by an
    # owner who explicitly changes the permission, then require hash rejection.
    assert raw_file.stat().st_mode & 0o222 == 0
    raw_file.chmod(0o600)
    with raw_file.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(MigrationError):
        export_workspace(source)


def test_collection_catalogue_publication_rolls_back_on_owner_conflict(tmp_path):
    store = Store(tmp_path)
    result = collected(store)
    other = store.add_document("strategy", {"test": "unrelated"})
    with store.connect() as db:
        db.execute("INSERT INTO files VALUES(?,?,?,?)", (f"collections/{result['manifest_id']}/manifest.json", other["id"], 1, "bad"))
    with pytest.raises(StoreError):
        store.publish_collection(result["manifest_id"])
    with pytest.raises(KeyError):
        store.get_document(result["collection_id"])
