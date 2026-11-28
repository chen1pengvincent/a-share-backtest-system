"""Negative tests through the real run_backtest.main entry, never its validator alone."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "audit/rebuild"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from lqw import data_integrity as D
import run_backtest as entry
from test_data_integrity import make_fixture

STRATEGY = ROOT / "audit/expanded-20261107/strategies/ma20.json"


class FormalEntryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent, prefix="formal-entry-")
        self.root = Path(self.temp.name)
        self.out = self.root / "out"
        self.data = self.root / "data"
        make_fixture(self.data)
        self.codes = self.root / "universe.codes"
        self.codes.write_text("000001.SZ\n600000.SH\n")
        self.args = ["--data", str(self.data), "--strategy", str(STRATEGY),
                     "--start", "2020-01-01", "--end", "2020-01-06",
                     "--codes-file", str(self.codes), "--formal", "--out", str(self.out), "--tag", "synthetic"]
        preflight = entry.main([row for row in self.args if row != "--formal"] + ["--preflight-only"])
        self.assertEqual(preflight["status"], "VERIFIED", preflight["findings"])
        self.verified = self.root / "verified.json"
        self.verified.write_text(json.dumps(preflight, ensure_ascii=False, indent=2) + "\n")

    def tearDown(self):
        self.temp.cleanup()

    def expect_failure(self, code, extra=(), report="verified"):
        args = list(self.args)
        if report == "verified":
            report = self.verified
        if report is not None:
            args += ["--preflight-report", str(report)]
        args += list(extra)
        with self.assertRaises(D.DataIntegrityError) as caught:
            entry.main(args)
        self.assertEqual(caught.exception.code, code)
        self.assertFalse((self.out / "run_manifest.json").exists(),
                         "失败入口不能发布完整验收清单")
        # No test is allowed to alter the original temporary frozen bytes.
        self.assertEqual(D.frozen_data_inventory(self.data), json.loads(self.verified.read_text())["data_files"])

    def test_no_report_is_refused(self):
        self.expect_failure("PREFLIGHT_REQUIRED", report=None)

    def test_nonverified_report_is_refused(self):
        report = deepcopy(json.loads(self.verified.read_text()))
        report.update(passed=False, status="MISSING", blocking_units=1)
        report["binding_hash"] = D.preflight_binding(report)
        blocked = self.root / "nonverified.json"
        blocked.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        self.expect_failure("PREFLIGHT_NOT_VERIFIED", report=blocked)

    def test_changed_data_is_refused_without_touching_original(self):
        copied = self.root / "data-copy"
        copied.mkdir()
        for source in self.data.iterdir():
            if source.is_file():
                (copied / source.name).symlink_to(source)
        meta = copied / "meta.json"
        meta.unlink()
        shutil.copy2(self.data / "meta.json", meta)
        # Whitespace-only still changes the frozen bytes; no economic value is edited.
        meta.write_text(meta.read_text() + "\n")
        self.expect_failure("FROZEN_DATA_CHANGED", ["--data", str(copied)])

    def test_changed_strategy_is_refused(self):
        spec = json.loads(STRATEGY.read_text())
        spec["price_basis"] = "raw"
        changed = self.root / "strategy.json"
        changed.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n")
        self.expect_failure("PREFLIGHT_REQUIREMENT_MISMATCH", ["--strategy", str(changed)])

    def test_changed_initial_cash_is_refused(self):
        self.expect_failure("PREFLIGHT_EXECUTION_MISMATCH", ["--cash", "10000001"])

    def test_zero_costs_cannot_reuse_historical_cost_report(self):
        self.expect_failure("PREFLIGHT_EXECUTION_MISMATCH", ["--zero-costs"])

    def test_changed_code_is_refused(self):
        def changed_inventory():
            rows = deepcopy(self.original_inventory())
            rows[0]["sha256"] = "0" * 64
            return rows

        self.original_inventory = entry.code_inventory
        with patch.object(entry, "code_inventory", changed_inventory):
            self.expect_failure("PREFLIGHT_CODE_MISMATCH")

    def test_strict_historical_mode_is_explicitly_unsupported(self):
        self.expect_failure("UNSUPPORTED", ["--point-in-time-mode", "historical_as_of"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
