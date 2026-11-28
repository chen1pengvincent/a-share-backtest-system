import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lqw.detail_store import DetailSink, DetailReader, DetailError
from lqw.store import Store, canonical, digest
from lqw.migration import export_workspace, import_workspace, MigrationError
from tests.test_migration import tiny_snapshot, strategy_spec, fake_build


class DetailContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()

    def tearDown(self):
        self.temp.cleanup()

    def sample(self, root=None):
        sink = DetailSink(root or self.root / "details", rows_per_file=2)
        for index in range(7):
            sink.append("ledger", {"index": index, "金额": "1.00"})
        return sink

    def test_bounded_shards_stable_identity_and_read_before_after_finish(self):
        sink = self.sample()
        expected = [{"index": index, "金额": "1.00"} for index in range(7)]
        self.assertEqual(list(sink.iter_rows("ledger")), expected)
        refs = sink.finish()
        self.assertEqual([x["rows"] for x in refs["tables"]["ledger"]["files"]], [2, 2, 2, 1])
        self.assertEqual(list(sink.iter_rows("ledger")), expected)
        self.assertEqual(self.sample().finish(), refs)
        self.assertEqual(sink.finish(), refs)
        with self.assertRaises(DetailError):
            sink.append("ledger", {})
        reader = DetailReader(self.root / "details", refs["detail_id"])
        self.assertEqual(reader.page("ledger", 1, 3)["rows"], expected[1:4])
        self.assertEqual(reader.page("ledger", 10, 3)["rows"], [])
        self.assertEqual(reader.verify(), refs)

    def test_invalid_types_and_path_do_not_create_rows(self):
        sink = DetailSink(self.root / "details")
        for table, row in (("../escape", {}), ("ledger", []), ("ledger", {"x": "x" * (1024 * 1024)})):
            with self.subTest(table=table):
                with self.assertRaises(DetailError):
                    sink.append(table, row)
        sink.abort()
        with self.assertRaises(DetailError):
            DetailReader(self.root / "details", "detail-../escape")

    def test_corrupted_same_size_bytes_missing_files_and_symlink_rejected(self):
        refs = self.sample().finish()
        directory = self.root / "details" / refs["manifest_id"]
        file = directory / refs["tables"]["ledger"]["files"][0]["path"]
        original = file.read_bytes()
        file.chmod(0o600)
        file.write_bytes(original.replace(b'"index":0', b'"index":9'))
        with self.assertRaises(DetailError):
            DetailReader(self.root / "details", refs["detail_id"]).page("ledger")
        file.unlink()
        with self.assertRaises(DetailError):
            DetailReader(self.root / "details", refs["detail_id"])
        external = self.root / "external"
        external.write_bytes(original)
        file.symlink_to(external)
        with self.assertRaises(DetailError):
            DetailReader(self.root / "details", refs["detail_id"])

    def test_fake_row_counts_rejected_even_with_rehashed_manifest(self):
        refs = self.sample().finish()
        directory = self.root / "details" / refs["manifest_id"]
        path = directory / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["tables"]["ledger"]["files"][0]["rows"] += 1
        manifest["tables"]["ledger"]["rows"] += 1
        path.chmod(0o600)
        path.write_text(canonical(manifest))
        new_id = digest(manifest)
        directory.rename(directory.parent / new_id)
        with self.assertRaises(DetailError):
            DetailReader(self.root / "details", "detail-" + new_id).page("ledger")

    def populated_store(self):
        store = Store(self.root / "workspace")
        refs = self.sample(store.root / "research-details").finish()
        store.publish_detail_files(refs["detail_id"])
        snapshot = store.publish_snapshot(tiny_snapshot())
        strategy = store.add_document("strategy", {"spec": strategy_spec()})
        store.add_document("run", {"run_kind": "backtest", "strategy_id": strategy["id"],
            "snapshot_id": snapshot["id"], "result": {"detail_refs": refs}})
        return store, refs

    def test_publish_export_import_preserves_entire_owned_artifact(self):
        store, refs = self.populated_store()
        self.assertEqual(store.publish_detail_files(refs["detail_id"])["id"], refs["detail_id"])
        with patch("lqw.migration.build_identity", return_value=fake_build("details")):
            archive = export_workspace(store)
            imported = import_workspace(archive["path"], self.root / "imports")
        self.assertEqual(DetailReader(Path(imported["path"]) / "research-details", refs["detail_id"]).verify(), refs)

    def test_export_rejects_missing_ownership_or_reference(self):
        store, refs = self.populated_store()
        with store.connect() as db:
            db.execute("DELETE FROM files WHERE owner_id=?", (refs["detail_id"],))
        with patch("lqw.migration.build_identity", return_value=fake_build("details")):
            with self.assertRaises(MigrationError):
                export_workspace(store)
        store.publish_detail_files(refs["detail_id"])
        with store.connect() as db:
            db.execute("DELETE FROM files WHERE owner_id=?", (refs["detail_id"],))
            db.execute("DELETE FROM documents WHERE id=?", (refs["detail_id"],))
        with patch("lqw.migration.build_identity", return_value=fake_build("details")):
            with self.assertRaises(MigrationError):
                export_workspace(store)
