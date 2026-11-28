"""Independently re-sign both transport levels before testing graph closure."""
import hashlib
import json
import zipfile

import pytest

from lqw import migration
from lqw.store import Store, canonical


@pytest.fixture
def sectioned_package(tmp_path, monkeypatch):
    # Keep the test directory budget independent of the tracked source tree size.
    build_bytes = len(canonical(migration.build_identity()).encode())
    monkeypatch.setattr(migration, "MAX_MANIFEST", build_bytes + 24000)
    monkeypatch.setattr(migration, "MAX_MANIFEST_SECTION", 12000)
    monkeypatch.setattr(migration, "MAX_SECTION_ENTRIES", 24)
    store = Store(tmp_path / "source")
    owner = store.add_document("v04_independent_evidence", {"name": "Independent transport adversarial fixture"})
    folder = store.root / "v04-evidence" / owner["id"]
    folder.mkdir(parents=True)
    for index in range(120):
        (folder / (f"{index:05d}-" + "a" * 160 + ".bin")).write_bytes(str(index).encode())
    store.register_files(owner["id"], folder)
    migration.seal_v04_files(store, owner["id"])
    with zipfile.ZipFile(migration.export_workspace(store)["path"]) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(contents["manifest.json"])
    assert manifest["format"] == migration.SECTIONED_FORMAT and len(manifest["file_sections"]) > 1
    return store, contents, manifest


def resign_all(contents, manifest):
    all_rows = []
    for section in manifest["file_sections"]:
        raw = contents[section["path"]]
        rows = json.loads(raw)
        section.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest(), entries=len(rows))
        all_rows.extend(rows)
    manifest.update(file_count=len(all_rows), files_bytes=sum(row["size"] for row in all_rows),
                    file_entries_sha256=hashlib.sha256(canonical(all_rows).encode()).hexdigest())


@pytest.mark.parametrize("corruption", ["entry_credential", "missing_referenced_file", "extra_unreferenced_file",
    "unlisted_section", "duplicate_entry_across_sections", "v2_disguised_as_v1"])
def test_validly_resigned_sections_still_require_credential_free_complete_graph(tmp_path, sectioned_package, corruption):
    store, contents, manifest = sectioned_package
    first_name = manifest["file_sections"][0]["path"]
    rows = json.loads(contents[first_name])
    ordinary = next(row for row in rows if row["path"] != "workspace.sqlite3")
    if corruption == "entry_credential":
        ordinary["api_key"] = "synthetic-private-sentinel"
    elif corruption == "missing_referenced_file":
        rows.remove(ordinary)
        del contents[ordinary["path"]]
    elif corruption == "extra_unreferenced_file":
        body = b"unregistered"
        path = "v04-evidence/unregistered.bin"
        rows.append({"path": path, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()})
        contents[path] = body
        # Keep the same section row ceiling; move the extra row to a last,
        # already registered section that has spare capacity.
        if len(rows) > migration.MAX_SECTION_ENTRIES:
            last_name = manifest["file_sections"][-1]["path"]
            last_rows = json.loads(contents[last_name]); last_rows.append(rows.pop())
            contents[last_name] = canonical(last_rows).encode()
    elif corruption == "unlisted_section":
        contents["migration-manifests/files-999999.json"] = b"[]"
    elif corruption == "duplicate_entry_across_sections":
        second_name = manifest["file_sections"][1]["path"]
        second_rows = json.loads(contents[second_name]); second_rows[0] = ordinary
        contents[second_name] = canonical(second_rows).encode()
    contents[first_name] = canonical(rows).encode()
    resign_all(contents, manifest)
    if corruption == "v2_disguised_as_v1":
        manifest["format"] = migration.FORMAT
    contents["manifest.json"] = canonical(manifest).encode()
    poisoned = tmp_path / "fully-resigned.zip"
    with zipfile.ZipFile(poisoned, "w") as archive:
        for name, raw in contents.items():
            archive.writestr(name, raw)
    parent = tmp_path / "destinations"
    with pytest.raises(migration.MigrationError):
        migration.import_workspace(poisoned, parent)
    assert not list(parent.iterdir())
    # Source originals and their registered hashes remain complete.
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 120


def test_aggregate_directory_limit_rejects_before_reading_any_section():
    class NoSectionAccess:
        def getinfo(self, *_):
            raise AssertionError("Oversized directory must be rejected before touching a section")

        def read(self, *_):
            raise AssertionError("Oversized directory must be rejected before decoding any body")

    count = migration.MAX_DIRECTORY_BYTES // migration.MAX_MANIFEST_SECTION + 1
    manifest = {"format": migration.SECTIONED_FORMAT, "file_count": count,
        "files_bytes": 0, "file_entries_sha256": "a" * 64,
        "file_sections": [{"path": f"migration-manifests/files-{index:06d}.json",
            "size": migration.MAX_MANIFEST_SECTION, "sha256": "a" * 64, "entries": 1}
            for index in range(count)]}
    with pytest.raises(migration.MigrationError):
        migration._read_transport_files(NoSectionAccess(), manifest)
