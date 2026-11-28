"""Transport is checked independently of the producer, including poisoned ZIPs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from lqw import __version__
from lqw.data import read_snapshot
from lqw.engine import run_backtest
from lqw.migration import MigrationError, export_workspace, import_workspace
from lqw.store import Store, StoreError, canonical


def tiny_snapshot():
    days = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    return {"evidence": "synthetic", "price_basis": "raw", "volume_unit": "shares", "calendar": days,
            "quality": {"complete": True, "issues": []}, "coverage": {"start_date": days[0], "end_date": days[-1]},
            "source": {"kind": "synthetic"}, "warnings": ["全部为合成数据"], "corporate_actions": [],
            "securities": [{"security_id": "MOCK", "code": "SYN", "board": "synthetic", "list_date": days[0]}],
            "rules": [{"board": "synthetic", "effective_from": days[0], "buy_min": 100, "buy_step": 100,
                       "sell_step": 1, "stamp_tax_sell": "0.001", "transfer_fee": "0.00001", "t_plus": 1, "price_tick": "0.01"}],
            "bars": [{"date": day, "security_id": "MOCK", "open": str(price), "close": str(price), "high": str(price + 1),
                      "low": str(price - 1), "volume": 1000000, "suspended": False, "limit_up": None, "limit_down": None}
                     for day, price in zip(days, (10, 10, 11, 11))],
            "benchmark_kind": "synthetic_price_index", "benchmark": [{"date": day, "close": "100"} for day in days]}


def strategy_spec():
    return {"initial_cash": "2000", "commission_rate": "0.0003", "minimum_commission": "5", "slippage_bps": "0",
            "max_participation": "1", "strategy": {"kind": "targets", "targets": {"2024-01-02": {"MOCK": ".6"}, "2024-01-03": {"MOCK": "0"}}}}


def filehash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fake_build(label):
    files = {"lqw/mock.py": hashlib.sha256(label.encode()).hexdigest()}
    return {"app_version": __version__, "files": files, "source_sha256": hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "python": "3.14.8", "sqlite": "3.53.4", "architecture": "arm64", "packaged": False}


class MigrationContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.parent = Path(self.temp.name)
        self.store = Store(self.parent / "source")
        self.destinations = self.parent / "destinations"
        self.published = self.store.publish_snapshot(tiny_snapshot())
        self.snapshot_id = self.published["id"]
        self.strategy = self.store.add_document("strategy", {"name": "合成费用算例", "spec": strategy_spec()})
        self.store.set_meta("active_strategy_id", self.strategy["id"])
        self.original_data = read_snapshot(self.store.root / "snapshots", self.snapshot_id)
        self.original_run = run_backtest(strategy_spec(), self.original_data)
        self.run = self.store.add_document("run", {"task_id": "not-required-to-resume", "run_kind": "backtest", "strategy_id": self.strategy["id"],
            "snapshot_id": self.snapshot_id, "result": self.original_run, "provenance": fake_build("test")})
        self.build_patch = patch("lqw.migration.build_identity", return_value=fake_build("test"))
        self.build_patch.start()

    def tearDown(self):
        self.build_patch.stop()
        self.temp.cleanup()

    def exported(self):
        return Path(export_workspace(self.store)["path"])

    def records(self):
        with self.store.connect() as db:
            return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1")] for table in ("meta", "documents", "files", "tasks")}

    def mutate_archive(self, archive_path, *, db_edit=None, member_edit=None, manifest_edit=None, extra=None):
        """Update outer hashes so inner graph checks, not incidental CRC, must fail."""
        with zipfile.ZipFile(archive_path) as archive:
            members = {member.filename: archive.read(member) for member in archive.infolist()}
        manifest = json.loads(members.pop("manifest.json"))
        if db_edit:
            path = self.parent / "editing.sqlite3"
            path.write_bytes(members["workspace.sqlite3"])
            with closing(sqlite3.connect(path)) as db:
                db_edit(db)
                db.commit()
            members["workspace.sqlite3"] = path.read_bytes()
        if member_edit:
            member_edit(members)
        manifest["files"] = [{"path": name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in sorted(members.items())]
        if manifest_edit:
            manifest_edit(manifest)
        path = self.parent / "mutated.lqw.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, raw in members.items():
                archive.writestr(name, raw)
            archive.writestr("manifest.json", canonical(manifest))
            if extra:
                archive.writestr(*extra)
        return path

    def reject(self, path, message=None):
        before = self.records()
        with self.assertRaises(MigrationError) as raised:
            import_workspace(path, self.destinations)
        if message:
            self.assertIn(message, str(raised.exception))
        self.assertEqual(before, self.records())
        self.assertEqual(list(self.destinations.iterdir()), [])

    def update_document(self, identity, change):
        with self.store.connect() as db:
            raw = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (identity,)).fetchone()[0])
            change(raw)
            raw = canonical(raw)
            db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), identity))

    def test_offline_move_replays_signals_orders_fills_and_decimal_amounts_exactly(self):
        queued = self.store.enqueue("backtest", {"strategy_id": self.strategy["id"], "snapshot_id": self.snapshot_id})
        self.store.claim("source-worker")
        settings = self.store.meta("settings")
        settings.update(schedule_enabled=True, ai_enabled=True)
        self.store.set_meta("settings", settings)
        self.store.set_meta("credential_tushare", "synthetic-private-reference-sentinel")
        self.store.set_meta("daily_start_date", "2024-01-03")
        before, original_id = self.records(), self.store.meta("instance_id")
        archive = self.exported()
        with zipfile.ZipFile(archive) as package:
            self.assertNotIn(b"synthetic-private-reference-sentinel", package.read("workspace.sqlite3"))
            manifest = json.loads(package.read("manifest.json"))
            self.assertEqual(manifest["source_build_manifest"], fake_build("test"))
        imported = import_workspace(archive, self.destinations)
        self.assertTrue(imported["exact_replay_available"])
        self.assertFalse(imported["activated"])
        target = Store(imported["path"])
        data = read_snapshot(target.root / "snapshots", self.snapshot_id)
        self.assertEqual(data, self.original_data)
        replay = run_backtest(target.get_document(self.strategy["id"])["spec"], data)
        self.assertEqual(replay, self.original_run)
        self.assertEqual(replay["equity_curve"][-1]["cash"], "2088.88")
        self.assertEqual(replay["closed_trades"][0]["pnl"], "88.88")
        self.assertNotEqual(original_id, target.meta("instance_id"))
        self.assertIsNone(target.meta("credential_tushare"))
        self.assertTrue(target.meta("credentials_require_setup"))
        self.assertFalse(target.meta("settings")["schedule_enabled"])
        self.assertFalse(target.meta("settings")["ai_enabled"])
        self.assertEqual(target.meta("active_strategy_id"), self.strategy["id"])
        self.assertEqual(target.meta("daily_start_date"), "2024-01-03")
        self.assertEqual(target.task(queued["id"])["status"], "interrupted")
        self.assertEqual(target.get_document(self.run["id"])["result"], self.original_run)
        self.assertEqual(before, self.records())

    def test_different_source_can_be_viewed_but_not_claim_exact_replay(self):
        archive = self.exported()
        with patch("lqw.migration.build_identity", return_value=fake_build("changed")):
            result = import_workspace(archive, self.destinations)
        self.assertFalse(result["source_code_matches"])
        self.assertFalse(result["exact_replay_available"])
        self.assertEqual(Store(result["path"]).meta("migration_origin")["source_build_manifest"], fake_build("test"))

    def test_different_runtime_is_not_exact_replay(self):
        archive = self.exported()
        build = fake_build("test")
        build["architecture"] = "x86_64"
        with patch("lqw.migration.build_identity", return_value=build):
            result = import_workspace(archive, self.destinations)
        self.assertTrue(result["source_code_matches"])
        self.assertFalse(result["runtime_matches"])
        self.assertFalse(result["exact_replay_available"])

    def test_old_historical_run_cannot_inherit_current_build_provenance(self):
        self.update_document(self.run["id"], lambda payload: payload.update(provenance=fake_build("old-run")))
        result = import_workspace(self.exported(), self.destinations)
        self.assertTrue(result["source_code_matches"])
        self.assertFalse(result["exact_replay_available"])
        self.assertFalse(result["historical_replay_status"][0]["source_code_matches"])

    def test_daily_history_and_failed_trials_keep_references_after_migration(self):
        candidate_strategy = self.store.add_document("strategy", {"spec": strategy_spec(), "name": "候选"})
        plan = self.store.add_document("daily_plan", {"snapshot_id": self.snapshot_id, "plan": {
            "baseline_strategy_id": self.strategy["id"], "candidate_strategy_ids": [candidate_strategy["id"]]}})
        failed = self.store.add_document("run", {"run_kind": "backtest", "strategy_id": candidate_strategy["id"],
            "snapshot_id": self.snapshot_id, "daily_plan_id": plan["id"], "result": {"status": "failed"}, "provenance": fake_build("test")})
        candidate = self.store.add_document("candidate", {"strategy_id": candidate_strategy["id"], "run_id": failed["id"],
            "baseline_run_id": self.run["id"], "snapshot_id": self.snapshot_id, "daily_plan_id": plan["id"]})
        report = self.store.add_document("daily_report", {"snapshot_id": self.snapshot_id, "daily_plan_id": plan["id"],
            "run_ids": [self.run["id"], failed["id"]], "candidate_ids": [candidate["id"]], "observations": []})
        migrated = Store(import_workspace(self.exported(), self.destinations)["path"])
        self.assertEqual(migrated.get_document(report["id"]), report)
        self.assertEqual(migrated.get_document(failed["id"])["result"]["status"], "failed")
        with self.store.connect() as db:
            db.execute("DELETE FROM documents WHERE id=?", (candidate["id"],))
        with self.assertRaisesRegex(MigrationError, "引用缺失"):
            self.exported()

    def test_export_midcopy_failure_keeps_original_and_cleans_partial(self):
        before = self.records()
        with self.assertRaisesRegex(MigrationError, "故障注入"):
            export_workspace(self.store, fail_after_files=1)
        self.assertEqual(before, self.records())
        self.assertEqual(list((self.store.root / "exports").iterdir()), [])
        self.assertEqual(list(self.store.root.glob(".export-*")), [])

    def test_external_mutation_between_hash_and_copy_cannot_publish_bad_archive(self):
        original_write = zipfile.ZipFile.write
        changed = False
        def change_then_copy(archive, path, *args, **kwargs):
            nonlocal changed
            if str(path).endswith(".parquet") and not changed:
                changed = True
                with Path(path).open("ab") as stream:
                    stream.write(b"external-change")
            return original_write(archive, path, *args, **kwargs)
        with patch("lqw.migration.zipfile.ZipFile.write", new=change_then_copy):
            with self.assertRaisesRegex(MigrationError, "复制期间"):
                self.exported()
        self.assertTrue(changed)
        self.assertEqual(list((self.store.root / "exports").iterdir()), [])

    def test_import_failure_before_publish_keeps_source_and_cleans_scratch(self):
        archive, before = self.exported(), self.records()
        with self.assertRaisesRegex(MigrationError, "故障注入"):
            import_workspace(archive, self.destinations, fail_before_publish=True)
        self.assertEqual(before, self.records())
        self.assertEqual(list(self.destinations.iterdir()), [])

    def test_store_initialization_failure_never_publishes_target(self):
        archive = self.exported()
        with patch("lqw.migration.Store", side_effect=StoreError("readiness failed")):
            self.reject(archive)

    def test_missing_snapshot_document_manifest_is_rejected(self):
        manifest_path = f"snapshots/{self.snapshot_id}/manifest.json"
        archive = self.mutate_archive(self.exported(), member_edit=lambda members: members.pop(manifest_path),
            db_edit=lambda db: db.execute("DELETE FROM files WHERE path=?", (manifest_path,)))
        self.reject(archive, "清单")

    def test_empty_snapshot_file_registration_is_not_a_valid_migration(self):
        archive = self.mutate_archive(self.exported(), db_edit=lambda db: db.execute("DELETE FROM files"))
        self.reject(archive, "清单")

    def test_missing_snapshot_document_does_not_orphan_files(self):
        archive = self.mutate_archive(self.exported(), db_edit=lambda db: db.execute("DELETE FROM documents WHERE id=?", (self.snapshot_id,)))
        self.reject(archive)

    def test_manifest_logical_tamper_rejected_after_all_physical_hashes_updated(self):
        archive = self.exported()
        name = f"snapshots/{self.snapshot_id}/manifest.json"
        with zipfile.ZipFile(archive) as package:
            manifest = json.loads(package.read(name))
        manifest["metadata"]["source"]["seed"] = "tampered"
        raw = canonical(manifest).encode()
        poisoned = self.mutate_archive(archive, member_edit=lambda members: members.update({name: raw}),
            db_edit=lambda db: db.execute("UPDATE files SET size=?,sha256=? WHERE path=?", (len(raw), hashlib.sha256(raw).hexdigest(), name)))
        self.reject(poisoned, "内容哈希")

    def test_snapshot_metadata_cannot_disagree_with_manifest(self):
        self.update_document(self.snapshot_id, lambda payload: payload.update(evidence="verified"))
        with self.assertRaisesRegex(MigrationError, "元数据"):
            self.exported()

    def test_dangling_run_reference_blocks_export(self):
        self.update_document(self.run["id"], lambda payload: payload.update(snapshot_id="a" * 64))
        with self.assertRaisesRegex(MigrationError, "引用缺失"):
            self.exported()

    def test_task_result_cannot_point_to_a_missing_version(self):
        task = self.store.enqueue("backtest", {"strategy_id": self.strategy["id"], "snapshot_id": self.snapshot_id})
        self.store.claim("worker")
        self.store.update_task(task["id"], status="succeeded", result={"id": "missing-run"})
        with self.assertRaisesRegex(MigrationError, "引用缺失"):
            self.exported()

    def test_daily_raw_update_references_survive_move_with_early_blocked_task(self):
        from tests.test_ingestion import Vendor, run as collect_fixture
        raw = collect_fixture(self.store, Vendor())
        collection = self.store.publish_collection(raw["manifest_id"])
        update = {"collection_id": collection["id"], "job_id": raw["job_id"], "progress": raw["progress"],
                  "converted_to_verified_snapshot": False}
        daily_plan = self.store.add_document("daily_plan", {"snapshot_id": self.snapshot_id,
            "plan": {"baseline_strategy_id": self.strategy["id"], "candidate_strategy_ids": []}, "data_update": update})
        report = self.store.add_document("daily_report", {"snapshot_id": self.snapshot_id, "daily_plan_id": daily_plan["id"],
            "run_ids": [], "candidate_ids": [], "observations": [], "data_update": update})
        task = self.store.enqueue("daily", {"date": "2024-01-03"})
        self.store.claim("worker")
        self.store.update_task(task["id"], status="blocked", result={"status": "blocked", "collection_id": collection["id"],
            "job_id": raw["job_id"], "progress": raw["progress"], "data_update": update})
        restored = Store(import_workspace(self.exported(), self.destinations)["path"])
        self.assertEqual(restored.get_document(daily_plan["id"])["data_update"], update)
        self.assertEqual(restored.get_document(report["id"])["data_update"], update)
        self.assertEqual(restored.task(task["id"])["result"]["collection_id"], collection["id"])
        self.assertNotIn("snapshot_id", restored.task(task["id"])["result"])
        self.assertFalse(restored.get_document(collection["id"])["quality"]["complete"])

    def test_recorded_response_original_collection_reference_must_exist(self):
        from tests.test_ingestion import Vendor, run as collect_fixture
        raw = collect_fixture(self.store, Vendor())
        collection = self.store.publish_collection(raw["manifest_id"])
        for origin in ("missing-collection", self.strategy["id"]):
            with self.subTest(origin=origin):
                self.update_document(collection["id"], lambda value: value.update(
                    recorded_response_import={"original_collection_id": origin}))
                with self.assertRaisesRegex(MigrationError, "引用缺失|类型"):
                    self.exported()

    def test_daily_collection_references_cannot_be_missing_or_wrong_kind(self):
        plan = self.store.add_document("daily_plan", {"snapshot_id": self.snapshot_id,
            "plan": {"baseline_strategy_id": self.strategy["id"], "candidate_strategy_ids": []}, "data_update": {"collection_id": None}})
        report = self.store.add_document("daily_report", {"snapshot_id": self.snapshot_id, "daily_plan_id": plan["id"],
            "run_ids": [], "candidate_ids": [], "data_update": {"collection_id": ""}})
        task = self.store.enqueue("daily", {"date": "2024-01-03"})
        self.store.claim("worker")
        self.store.update_task(task["id"], status="blocked", result={"collection_id": None, "data_update": {"collection_id": ""}})
        original = self.exported()
        for location in ("task_top", "task_nested", "plan", "report"):
            for identity in ("missing-collection", self.strategy["id"]):
                with self.subTest(location=location, identity=identity):
                    def poison(db):
                        if location.startswith("task"):
                            value = {"collection_id": identity} if location == "task_top" else {"data_update": {"collection_id": identity}}
                            db.execute("UPDATE tasks SET result=? WHERE id=?", (canonical(value), task["id"]))
                        else:
                            document_id = plan["id"] if location == "plan" else report["id"]
                            value = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (document_id,)).fetchone()[0])
                            value["data_update"] = {"collection_id": identity}
                            raw = canonical(value)
                            db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), document_id))
                    self.reject(self.mutate_archive(original, db_edit=poison), "引用缺失")

    def test_replay_audit_keeps_original_account_and_input_references(self):
        replay = self.store.add_document("run", {"run_kind": "replay", "original_run_id": self.run["id"],
            "strategy_id": self.strategy["id"], "snapshot_id": self.snapshot_id, "result": {"status": "completed", "match": True}, "provenance": fake_build("test")})
        restored = Store(import_workspace(self.exported(), self.destinations)["path"])
        self.assertEqual(restored.get_document(replay["id"]), replay)
        self.update_document(replay["id"], lambda payload: payload.update(original_run_id="missing-run"))
        with self.assertRaisesRegex(MigrationError, "引用缺失"):
            self.exported()

    def test_imported_account_runs_through_offline_replay_worker(self):
        from lqw.worker import execute_task
        restored = Store(import_workspace(self.exported(), self.destinations)["path"])
        task = restored.enqueue("replay", {"run_id": self.run["id"]})
        restored.claim("replay-worker")
        with patch("lqw.worker.build_identity", return_value=fake_build("test")):
            execute_task(restored, task["id"])
        completed = restored.task(task["id"])
        self.assertEqual(completed["status"], "succeeded", completed)
        audit = restored.get_document(completed["result_id"])
        self.assertEqual(audit["run_kind"], "replay")
        self.assertTrue(audit["result"]["exact_match"])
        self.assertEqual(audit["result"]["difference_count"], 0)
        self.assertFalse(audit["result"]["workbench_data_fetch_performed"])
        self.assertEqual(audit["result"]["expected_result_sha256"], audit["result"]["actual_result_sha256"])

    def test_owner_of_files_cannot_be_strategy(self):
        archive = self.mutate_archive(self.exported(), db_edit=lambda db: db.execute("UPDATE files SET owner_id=?", (self.strategy["id"],)))
        self.reject(archive, "归属")

    def test_same_size_corrupted_parquet_is_rejected(self):
        name = next((self.store.root / "snapshots").rglob("*.parquet"))
        raw = name.read_bytes()
        name.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        with self.assertRaisesRegex(MigrationError, "发生改变"):
            self.exported()

    def test_parent_symlink_is_rejected_even_when_it_points_inside_root(self):
        directory = self.store.root / "snapshots" / self.snapshot_id / "bars"
        moved = directory.with_name("moved-bars")
        directory.rename(moved)
        directory.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(MigrationError, "符号链接"):
            self.exported()

    def test_zip_path_attacks_and_collisions_are_rejected(self):
        original = self.exported()
        for name in ("../escape", "/absolute", "C:/drive", "snapshots\\escape", "a/./b", "a//b", "MANIFEST.JSON"):
            with self.subTest(name=name):
                self.reject(self.mutate_archive(original, extra=(name, b"x")))
        path = self.parent / "unicode-collision.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("caf\u00e9", b"one")
            archive.writestr("cafe\u0301", b"two")
        self.reject(path, "重复路径")

    def test_zip_special_files_and_directories_are_rejected(self):
        original = self.exported()
        for mode in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFBLK, stat.S_IFCHR, stat.S_IFSOCK):
            with self.subTest(mode=mode):
                info = zipfile.ZipInfo("special")
                info.create_system = 3
                info.external_attr = (mode | 0o600) << 16
                self.reject(self.mutate_archive(original, extra=(info, b"target")), "特殊文件")
        self.reject(self.mutate_archive(original, extra=("directory/", b"")))

    def test_extraction_disk_space_file_count_and_size_limits(self):
        archive = self.exported()
        with patch("lqw.migration.MAX_EXPANDED", 1):
            self.reject(archive, "体积")
        with patch("lqw.migration.MAX_FILES", 1):
            self.reject(archive, "数量")
        usage = shutil.disk_usage(self.parent)._replace(free=1)
        with patch("lqw.migration.shutil.disk_usage", return_value=usage):
            self.reject(archive, "空间不足")

    def test_duplicate_json_fields_and_unknown_versions_are_rejected(self):
        archive = self.exported()
        self.reject(self.mutate_archive(archive, manifest_edit=lambda manifest: manifest.update(schema_version=999)), "不兼容")
        with zipfile.ZipFile(archive) as package:
            values = [(i.filename, package.read(i)) for i in package.infolist()]
        duplicate = self.parent / "duplicate-json.zip"
        with zipfile.ZipFile(duplicate, "w") as package:
            for name, raw in values:
                if name == "manifest.json":
                    raw = b'{"format":"poison",' + raw[1:]
                package.writestr(name, raw)
        self.reject(duplicate, "重复字段")

    def test_unknown_sqlite_trigger_is_rejected(self):
        archive = self.mutate_archive(self.exported(), db_edit=lambda db: db.execute("CREATE TRIGGER poison AFTER INSERT ON meta BEGIN DELETE FROM documents; END"))
        self.reject(archive, "触发器")

    def test_same_named_columns_without_required_sql_constraints_are_rejected(self):
        def weaken(db):
            db.execute("PRAGMA writable_schema=ON")
            db.execute("UPDATE sqlite_master SET sql=replace(sql, 'size INTEGER NOT NULL CHECK(size >= 0)', 'size INTEGER') WHERE name='files'")
            db.execute("PRAGMA writable_schema=OFF")
        self.reject(self.mutate_archive(self.exported(), db_edit=weaken), "表结构")

    def test_missing_build_identity_and_forged_build_hash_are_rejected(self):
        archive = self.exported()
        self.reject(self.mutate_archive(archive, manifest_edit=lambda manifest: manifest.pop("source_build_manifest")), "构建清单")
        def forge(manifest):
            manifest["source_build_manifest"]["files"]["lqw/mock.py"] = "a" * 64
        self.reject(self.mutate_archive(archive, manifest_edit=forge), "源码身份")

    def test_credentials_in_document_or_task_block_export_without_reading_keychain(self):
        self.store.add_document("draft", {"config": {"api_key": "synthetic-secret-sentinel"}})
        with self.assertRaisesRegex(MigrationError, "凭据"):
            self.exported()
        with self.store.connect() as db:
            db.execute("DELETE FROM documents WHERE kind='draft'")
        self.store.enqueue("probe", {"token": "synthetic-secret-sentinel"})
        with self.assertRaisesRegex(MigrationError, "凭据"):
            self.exported()

    def test_freeze_keeps_database_and_file_manifest_in_one_revision(self):
        reached, release, published = threading.Event(), threading.Event(), threading.Event()
        original_backup = self.store.backup
        def paused_backup(destination):
            original_backup(destination)
            reached.set()
            self.assertTrue(release.wait(5))
        def publish():
            other = Store(self.store.root)
            other.add_document("strategy", {"name": "later"}, "later-version")
            published.set()
        with patch.object(self.store, "backup", side_effect=paused_backup), ThreadPoolExecutor(max_workers=2) as pool:
            exporting = pool.submit(export_workspace, self.store)
            self.assertTrue(reached.wait(5))
            writing = pool.submit(publish)
            self.assertFalse(published.wait(.05))
            release.set()
            output = exporting.result(timeout=10)
            writing.result(timeout=10)
        restored = Store(import_workspace(output["path"], self.destinations)["path"])
        with self.assertRaises(KeyError):
            restored.get_document("later-version")
        self.assertEqual(self.store.get_document("later-version")["name"], "later")


if __name__ == "__main__":
    unittest.main()
