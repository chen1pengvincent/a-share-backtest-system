"""External native copies retain their budget barrier across process death."""
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from lqw import multiyear_provider as p
from lqw.data import canonical


def plan(db, destination):
    return {
        "schema_version": "lqw-local-storage-stage-v1", "created_at": p.now(),
        "operation": "isolated-native-copy", "policy_sha256": p.current_storage_policy(db)["sha256"],
        "raw_copy_roots": [str(destination.resolve())], "additional_raw_bytes": 100,
        "peak_additional_disk_bytes": 150,
        "categories": {key: {"used_bytes": 0, "additional_bytes": 150, "cap_bytes": 1000}
                       for key in ("normalised_and_results", "temporary", "backup")},
        "evidence_refs": [{"path": "fixture.json", "sha256": "a" * 64}],
    }


def verification(value):
    return {"operation_finished": True, "raw_roots_reconciled": value["raw_copy_roots"],
            "evidence_refs": [{"path": "fixture-completion.json", "sha256": "b" * 64}],
            "category_measurements": {key: 0 for key in value["categories"]}}


def test_crashed_owner_blocks_next_process_and_force_reconciliation_counts_new_files(tmp_path):
    root, dest = tmp_path / "ledger", tmp_path / "native-copy"
    dest.mkdir()
    with p.ledger(root) as (db, _):
        # Previously this cached registration hid files subsequently copied by native code.
        p.register_storage(db, root, dest)
        value = plan(db, dest)
        identity = p.begin_storage_stage(db, value)
    (dest / "original.bin").write_bytes(b"x" * 28)
    with p.ledger(root) as (db, _):
        assert set(p.active_storage_stages(db)) == {identity}
        with pytest.raises(p.ProviderError, match="STAGE_PENDING"):
            p.reserve(db, "tushare", "daily", "no-http")
        with pytest.raises(p.ProviderError, match="STAGE_PENDING"):
            p.budget_atomic(db, root / "must-not-write", b"x")
        assert not (root / "must-not-write").exists()
        assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM stops").fetchone()[0] == 0
        p.complete_storage_stage(db, identity, verification(value))
        assert not p.active_storage_stages(db)
        assert db.execute("SELECT size FROM artifacts WHERE path=?", (str(dest / "original.bin"),)).fetchone()[0] == 28
    with p.ledger(root) as (db, _):
        assert not p.active_storage_stages(db)
        p.check_space(db, 0)


def test_unfinished_or_wrong_roots_cannot_release_barrier(tmp_path):
    with p.ledger(tmp_path / "ledger") as (db, _):
        value = plan(db, tmp_path / "copy")
        identity = p.begin_storage_stage(db, value)
        for changes in ({"operation_finished": False}, {"raw_roots_reconciled": []},
                        {"category_measurements": {k: 1001 for k in value["categories"]}}):
            with pytest.raises(p.ProviderError):
                p.complete_storage_stage(db, identity, verification(value) | changes)
            assert set(p.active_storage_stages(db)) == {identity}
        with pytest.raises(p.ProviderError, match="STAGE_PENDING"):
            p.begin_storage_stage(db, value)


def test_peak_allocation_and_category_ceiling_reject_before_reserving(tmp_path):
    with p.ledger(tmp_path / "ledger") as (db, _):
        value = plan(db, tmp_path / "copy")
        with patch.object(p.shutil, "disk_usage", return_value=SimpleNamespace(free=125)):
            with pytest.raises(p.ProviderError, match="HEADROOM"):
                p.begin_storage_stage(db, value)
        value["categories"]["backup"]["additional_bytes"] = 1001
        with pytest.raises(p.ProviderError, match="PLAN_INVALID"):
            p.begin_storage_stage(db, value)
        assert db.execute("SELECT COUNT(*) FROM storage_stages").fetchone()[0] == 0


def test_stages_and_completions_are_append_only(tmp_path):
    with p.ledger(tmp_path / "ledger") as (db, _):
        value = plan(db, tmp_path / "copy")
        identity = p.begin_storage_stage(db, value)
        p.complete_storage_stage(db, identity, verification(value))
        for table in ("storage_stages", "storage_stage_completions"):
            row = tuple(db.execute("SELECT * FROM " + table).fetchone())
            for sql, params in (("DELETE FROM " + table, ()),
                                ("UPDATE " + table + " SET payload='{}'", ()),
                                ("INSERT OR REPLACE INTO " + table + " VALUES(" + ",".join("?" * len(row)) + ")", row)):
                with pytest.raises(sqlite3.IntegrityError, match="IMMUTABLE"):
                    db.execute(sql, params)
                db.rollback()
        assert not p.active_storage_stages(db)


def test_completion_commit_failure_leaves_durable_barrier(tmp_path):
    with p.ledger(tmp_path / "ledger") as (db, root):
        value = plan(db, tmp_path / "copy")
        identity = p.begin_storage_stage(db, value)
        # Complete registration once so its early commit has no page changes.
        p.register_storage(db, root, tmp_path / "copy", force=True)
        reader = sqlite3.connect((root / "budget.sqlite3").as_uri() + "?mode=ro", uri=True)
        db.execute("PRAGMA busy_timeout=0")
        try:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM storage_stages").fetchall()
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                p.complete_storage_stage(db, identity, verification(value))
            reader.rollback()
            db.rollback()
            db.commit()
            assert set(p.active_storage_stages(db)) == {identity}
        finally:
            reader.close()


def test_file_root_is_rejected_and_copied_database_filename_is_counted(tmp_path):
    dest = tmp_path / 'native-copy'
    dest.mkdir()
    copied_db = dest / 'budget.sqlite3'
    copied_db.write_bytes(b'copied database is raw too')
    with p.ledger(tmp_path / 'ledger') as (db, _):
        with pytest.raises(p.ProviderError, match='DIRECTORY'):
            p.begin_storage_stage(db, plan(db, copied_db))
        value = plan(db, dest)
        identity = p.begin_storage_stage(db, value)
        p.complete_storage_stage(db, identity, verification(value))
        assert db.execute('SELECT size FROM artifacts WHERE path=?', (str(copied_db),)).fetchone()[0] == copied_db.stat().st_size


def test_hash_valid_but_incomplete_completion_cannot_erase_barrier(tmp_path):
    with p.ledger(tmp_path / 'ledger') as (db, _):
        identity = p.begin_storage_stage(db, plan(db, tmp_path / 'copy'))
        raw = canonical({'stage_id': identity})
        db.execute('INSERT INTO storage_stage_completions VALUES(?,?,?)', (identity, p.digest(raw), raw.decode()))
        db.commit()
        with pytest.raises(p.ProviderError, match='HISTORY_INVALID'):
            p.check_space(db, 0)


def test_replaced_ancestor_cannot_hide_existing_copy(tmp_path):
    parent = tmp_path / 'parent'
    dest = parent / 'copy'
    dest.mkdir(parents=True)
    (dest / 'original.bin').write_bytes(b'keep this evidence')
    with p.ledger(tmp_path / 'ledger') as (db, _):
        value = plan(db, dest)
        identity = p.begin_storage_stage(db, value)
        parent.rename(tmp_path / 'preserved-parent')
        empty = tmp_path / 'empty-parent'
        empty.mkdir()
        parent.symlink_to(empty, target_is_directory=True)
        with pytest.raises(p.ProviderError, match='SYMLINK'):
            p.complete_storage_stage(db, identity, verification(value))
        assert set(p.active_storage_stages(db)) == {identity}


@pytest.mark.parametrize('changed_file', [None, 'fixture.json', 'fixture-completion.json'])
def test_completion_rechecks_original_evidence_after_slow_root_scan(tmp_path, monkeypatch, changed_file):
    evidence, dest = tmp_path / 'evidence', tmp_path / 'copy'
    evidence.mkdir(); dest.mkdir()
    for name in ('fixture.json', 'fixture-completion.json'):
        (evidence / name).write_bytes(b'{ "preserve_original_spacing": true }\n')
    with p.ledger(tmp_path / 'ledger') as (db, _):
        value = plan(db, dest)
        value['evidence_refs'][0]['sha256'] = p.digest((evidence / 'fixture.json').read_bytes())
        receipt = verification(value)
        receipt['evidence_refs'][0]['sha256'] = p.digest((evidence / 'fixture-completion.json').read_bytes())
        identity = p.begin_storage_stage(db, value)
        original = p.register_storage
        def scan_then_change(*args, **kwargs):
            result = original(*args, **kwargs)
            if changed_file:
                # Identical JSON meaning is still changed original evidence.
                (evidence / changed_file).write_bytes(b'{"preserve_original_spacing":true}\n')
            return result
        monkeypatch.setattr(p, 'register_storage', scan_then_change)
        if changed_file:
            with pytest.raises(p.ProviderError, match='EVIDENCE_CHANGED'):
                p.complete_storage_stage(db, identity, receipt, evidence_root=evidence.resolve())
            assert not db.in_transaction
            assert set(p.active_storage_stages(db)) == {identity}
            assert db.execute('SELECT COUNT(*) FROM storage_stage_completions').fetchone()[0] == 0
        else:
            p.complete_storage_stage(db, identity, receipt, evidence_root=evidence.resolve())
            assert not p.active_storage_stages(db)
        assert db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM stops').fetchone()[0] == 0
