"""Large transport directories remain complete and reject poisoned sections."""
import hashlib
import json
from pathlib import Path
import zipfile

import pytest

from lqw import migration
from lqw.store import Store, canonical


def source_workspace(tmp_path):
    store = Store(tmp_path / "source")
    owner = store.add_document("v04_independent_evidence", {"name": "synthetic manifest capacity fixture"})
    folder = store.root / "v04-evidence" / owner["id"]
    folder.mkdir(parents=True)
    for index in range(150):
        (folder / (f"{index:06d}-" + "x" * 100 + ".bin")).write_bytes(b"synthetic-only " + str(index).encode())
    store.register_files(owner["id"], folder)
    migration.seal_v04_files(store, owner["id"])
    return store


def small_limits(monkeypatch):
    # Keep the test directory budget independent of the tracked source tree size.
    build_bytes = len(canonical(migration.build_identity()).encode())
    monkeypatch.setattr(migration, "MAX_MANIFEST", build_bytes + 24000)
    monkeypatch.setattr(migration, "MAX_MANIFEST_SECTION", 12000)
    monkeypatch.setattr(migration, "MAX_SECTION_ENTRIES", 24)


def test_sectioned_actual_export_restore_keeps_every_file(tmp_path, monkeypatch):
    small_limits(monkeypatch)
    store = source_workspace(tmp_path)
    exported = migration.export_workspace(store)
    with zipfile.ZipFile(exported["path"]) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["format"] == migration.SECTIONED_FORMAT
        assert len(manifest["file_sections"]) > 1
        entries, sections = migration._read_transport_files(archive, manifest)
        assert len(entries) == manifest["file_count"] == 151
        assert all(archive.getinfo(name).file_size <= 12000 for name in sections)
    restored = migration.import_workspace(exported["path"], tmp_path / "restored")
    with store.connect() as db, Store(restored["path"]).connect() as other:
        assert list(map(tuple, db.execute("SELECT * FROM files ORDER BY path"))) == list(map(tuple, other.execute("SELECT * FROM files ORDER BY path")))


@pytest.mark.parametrize("corruption", ["body", "missing_section", "duplicate_section", "rehashed_omission", "mixed_v1", "unsafe_section_path"])
def test_section_tampering_cannot_publish_restored_workspace(tmp_path, monkeypatch, corruption):
    small_limits(monkeypatch)
    exported = migration.export_workspace(source_workspace(tmp_path))
    with zipfile.ZipFile(exported["path"]) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(contents["manifest.json"])
    section = manifest["file_sections"][0]
    if corruption == "body":
        contents[section["path"]] += b" "
    elif corruption == "missing_section":
        del contents[section["path"]]
    elif corruption == "duplicate_section":
        manifest["file_sections"].append(dict(section))
    elif corruption == "rehashed_omission":
        rows = json.loads(contents[section["path"]]); rows.pop()
        raw = canonical(rows).encode(); contents[section["path"]] = raw
        section.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest(), entries=len(rows))
    elif corruption == "mixed_v1":
        manifest["files"] = []
    else:
        section["path"] = "../outside.json"
    contents["manifest.json"] = canonical(manifest).encode()
    poisoned = tmp_path / "poisoned.zip"
    with zipfile.ZipFile(poisoned, "w") as archive:
        for name, raw in contents.items():
            archive.writestr(name, raw)
    parent = tmp_path / "restored"
    with pytest.raises(migration.MigrationError):
        migration.import_workspace(poisoned, parent)
    assert not list(parent.glob("imported-*"))


def test_export_cannot_publish_package_above_member_limit(tmp_path, monkeypatch):
    store = source_workspace(tmp_path)
    monkeypatch.setattr(migration, "MAX_FILES", 150)
    with pytest.raises(migration.MigrationError):
        migration.export_workspace(store)
    assert not list((store.root / "exports").glob("*.zip"))
    assert not list((store.root / "exports").glob("*.partial"))
