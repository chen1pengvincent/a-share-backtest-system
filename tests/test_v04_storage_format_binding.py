import hashlib
import json

import pytest

from lqw import migration
from lqw.contracts import ResearchBlocked
from lqw.store import Store, canonical
from lqw.v04_inputs import Dataset
from lqw import v04_service as service
from lqw.v04_partitioned import LEGACY_FORMAT


def test_rehashed_registry_cannot_mislabel_actual_partition_format(tmp_path):
    raw = {"name": "synthetic storage format binding", "evidence_kind": "synthetic",
           "calendar": ["2023-01-03", "2023-01-04"],
           "securities": [{"security_id": "S", "market": "SZSE", "membership_status": "known", "list_date": "2000-01-01"}],
           "bars": [{"security_id": "S", "date": day, "open": "10", "high": "11", "low": "9", "close": "10", "adj_factor": "1"}
                    for day in ("2023-01-03", "2023-01-04")]}
    store = Store(tmp_path / "source")
    record = service.save_partitioned_dataset(store, raw, iter(Dataset(raw).data["bars"]))
    data = service.load_dataset(store, record["id"])
    try:
        assert data.row_count == 2
    finally:
        data.close()
    migration.export_workspace(store)
    with store.connect() as db:
        value = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (record["id"],)).fetchone()[0])
        value["storage_format"] = LEGACY_FORMAT
        text = canonical(value)
        db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (text, hashlib.sha256(text.encode()).hexdigest(), record["id"]))
    with pytest.raises(ResearchBlocked, match="存储版本"):
        service.load_dataset(store, record["id"])
    with pytest.raises(migration.MigrationError):
        migration.export_workspace(store)
