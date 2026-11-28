"""Dataset serialization preserves identities and one recoverable size contract."""
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store, canonical, digest
from lqw.v04_inputs import Dataset, dataset_digest, dataset_json_chunks, MAX_DATASET_BYTES
from lqw import v04_service as service


def test_streaming_bytes_match_existing_canonical_identity():
    value = {"中文": ["☃", "\\\n", -1, 0.00001, True, None], "z": {"b": "a" * 1100000}}
    assert b"".join(dataset_json_chunks(value)) == canonical(value).encode()
    assert dataset_digest(value) == digest(value)
    raw = service.demo_dataset()
    data = Dataset(raw)
    assert data.identity == digest({k: v for k, v in data.data.items() if k != "content_sha256"})


def test_oversized_save_publishes_nothing_and_removes_temporary_file(tmp_path, monkeypatch):
    store = Store(tmp_path)
    monkeypatch.setattr(service, "MAX_DATASET_BYTES", 100)
    with pytest.raises(ResearchBlocked, match="1GiB"):
        service.save_dataset(store, service.demo_dataset())
    assert store.documents("v04_dataset") == []
    assert list(tmp_path.glob(".v04-dataset-*")) == []
    assert not (tmp_path / "v04-inputs").exists()


def test_oversized_load_is_rejected_before_parsing_file(tmp_path, monkeypatch):
    store = Store(tmp_path)
    saved = service.save_dataset(store, service.demo_dataset())
    path = tmp_path / saved["data_file"]
    with path.open("wb") as stream:
        stream.truncate(MAX_DATASET_BYTES + 1)
    def forbidden(*args, **kwargs):
        raise AssertionError("oversized data must not be decoded")
    monkeypatch.setattr(service.json, "load", forbidden)
    with pytest.raises(ResearchBlocked, match="1GiB"):
        service.load_dataset(store, saved["id"])
