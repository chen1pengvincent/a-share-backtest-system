"""Packaged, offline replay of two pinned synthetic capacity inputs.

The workload is the account/labels portion of scripts/benchmark_round2.py.
This entry point deliberately has no input generator, credentials, Store,
provider, configurable strategy, or network operation.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import signal
import subprocess
import sys
import threading
import time
import uuid

from .build_info import build_identity
from .data import SnapshotReader
from .detail_store import DetailReader, DetailSink
from .engine import run_backtest
from .labels import build_label_report
from .store import canonical, digest
from .timing import clock_info, continuous_seconds

LIMIT_SECONDS = 3600
INPUTS = {
    "pilot": {
        "securities": 1000, "start_date": "2012-01-03", "end_date": "2015-12-31",
        "contract_sha256": "338d820c45054701ad3ddb9a17ee87cc34851e47e66841a55cced93c5015480a",
        "snapshot_id": "ba48216a164691ab5c0a3b5a0026f5a4c260d28aed1622c8606320907b8fcdb6",
        "manifest_sha256": "20b012ea64198a689bd3210d7bd1e28a31feb9f45cbabcc9c5ddab5484381d2f",
    },
    "full": {
        "securities": 6000, "start_date": "2012-01-03", "end_date": "2026-09-30",
        "contract_sha256": "71e74568a078d984e8232c262bd9dac8fdeb8159d90af4a30f520740445834c8",
        "snapshot_id": "72bce228eff7afe54689b722098acfedc0571d2c6020c87091a1cfc663988678",
        "manifest_sha256": "8d5a03c13a6189119ca6914a1f9480ca0b72aebef0d20f3dffa2e173da3fa0de",
    },
}


class CapacityError(ValueError):
    """Closed, public error code; never embeds arbitrary input text."""


class CapacityTimeout(CapacityError):
    pass


def workload(name):
    fixed = INPUTS[name]
    config = {"schema": "round2-capacity-v1", "evidence": "synthetic", "calendar": "weekdays_only_not_real_market",
        "prices": "constant_10_plus_security_index_mod_41_raw_cny", "volume_shares": 100_000_000,
        "initial_cash": "1000000000", "strategy": "buy_hold_all_securities_equal_floor_8dp",
        "commission_rate": "0.0003", "minimum_commission": "5", "slippage_bps": "10",
        "label_horizons": [1, 3, 5, 7, 10], "labels_anchor_window": "last_20_synthetic_sessions",
        "detail_mode": "artifact", "purpose": "capacity_only_not_market_or_hardware_equivalence",
        **{key: fixed[key] for key in ("securities", "start_date", "end_date")}}
    if name == "full":
        config["total_target_weight"] = "0.95"
    days, current = [], date.fromisoformat(config["start_date"])
    while current <= date.fromisoformat(config["end_date"]):
        if current.weekday() < 5:
            days.append(current.isoformat())
        current += timedelta(days=1)
    config["calendar_days"] = len(days)
    config["bar_rows"] = len(days) * config["securities"]
    return config, days


class Deadline:
    def __init__(self):
        self.started_continuous = continuous_seconds()
        self.started_monotonic = time.monotonic()
        self.started_time_ns = time.time_ns()
        self.expires = self.started_continuous + LIMIT_SECONDS

    def check(self):
        if continuous_seconds() >= self.expires:
            raise CapacityTimeout("CAPACITY_DEADLINE_EXCEEDED")
        return False


class CheckedSnapshotReader(SnapshotReader):
    def __init__(self, root, identity, deadline):
        self.deadline = deadline
        deadline.check()
        super().__init__(root, identity)

    def verify(self):
        self.deadline.check()
        result = super().verify()
        self.deadline.check()
        return result

    def _iter_rows(self, *args, **kwargs):
        self.deadline.check()
        for row in super()._iter_rows(*args, **kwargs):
            self.deadline.check()
            yield row
        self.deadline.check()


class CheckedDetailSink(DetailSink):
    def __init__(self, root, deadline):
        self.deadline = deadline
        super().__init__(root)

    def append(self, table, row):
        self.deadline.check()
        return super().append(table, row)

    def iter_rows(self, table):
        self.deadline.check()
        for row in super().iter_rows(table):
            self.deadline.check()
            yield row
        self.deadline.check()

    def finish(self):
        self.deadline.check()
        result = super().finish()
        self.deadline.check()
        return result


def _write_json(path, value, *, before_publish=None):
    temporary = path.with_suffix(".pending")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    if before_publish:
        before_publish()
    os.replace(temporary, path)


def _disk_bytes(root, *, check=None):
    total = 0
    for path in root.rglob("*"):
        if check:
            check()
        if path.is_file() and not path.is_symlink():
            total += path.stat().st_size
    return total


def _regular_bytes(path, limit):
    if any(p.is_symlink() for p in (path, *path.parents)) or not path.is_file() or path.stat().st_size > limit:
        raise CapacityError("CAPACITY_INPUT_FILE_INVALID")
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise CapacityError("CAPACITY_INPUT_FILE_INVALID")
    return raw


def _input(input_root, deadline):
    deadline.check()
    raw_contract = _regular_bytes(input_root / "workload.json", 64 * 1024)
    try:
        config = json.loads(raw_contract)
    except (ValueError, UnicodeError):
        raise CapacityError("CAPACITY_CONTRACT_INVALID") from None
    if raw_contract != canonical(config).encode():
        raise CapacityError("CAPACITY_CONTRACT_ENCODING_NOT_PINNED")
    contract_sha = digest(config)
    name = next((name for name, fixed in INPUTS.items() if fixed["contract_sha256"] == contract_sha), None)
    if name is None:
        raise CapacityError("CAPACITY_CONTRACT_NOT_PINNED")
    expected, days = workload(name)
    if config != expected:
        raise CapacityError("CAPACITY_CONTRACT_NOT_PINNED")
    fixed = INPUTS[name]
    if _regular_bytes(input_root / "snapshot-id.txt", 256).decode("ascii").strip() != fixed["snapshot_id"]:
        raise CapacityError("CAPACITY_SNAPSHOT_NOT_PINNED")
    manifest = input_root / "snapshots" / fixed["snapshot_id"] / "manifest.json"
    if hashlib.sha256(_regular_bytes(manifest, SnapshotReader.MAX_MANIFEST)).hexdigest() != fixed["manifest_sha256"]:
        raise CapacityError("CAPACITY_MANIFEST_NOT_PINNED")
    reader = CheckedSnapshotReader(input_root / "snapshots", fixed["snapshot_id"], deadline)
    verified = reader.verify()
    if verified["rows"] != {"bars": expected["bar_rows"], "benchmark": expected["calendar_days"]}:
        raise CapacityError("CAPACITY_INPUT_COUNT_MISMATCH")
    if reader.metadata.get("evidence") != "synthetic" or reader.metadata.get("calendar") != days:
        raise CapacityError("CAPACITY_INPUT_METADATA_MISMATCH")
    return name, expected, days, reader, verified


def _physical_memory():
    if sys.platform == "darwin":
        try:
            process = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.memsize"], capture_output=True, timeout=5)
            if process.returncode == 0 and process.stdout.strip().isdigit():
                return int(process.stdout), "sysctl_hw_memsize"
        except (OSError, subprocess.SubprocessError):
            pass
    return None, "unavailable_in_process"


def _actual_details(root, refs, deadline):
    reader = DetailReader(root, refs["detail_id"])
    if reader.refs != refs:
        raise CapacityError("CAPACITY_DETAIL_REFERENCE_MISMATCH")
    counts, maximum = {}, 0
    for table in reader.tables:
        count = 0
        for row in reader.iter_rows(table):
            deadline.check()
            count += 1
            if table == "equity_curve":
                maximum = max(maximum, len(row.get("positions", {})))
        counts[table] = count
    deadline.check()
    return counts, maximum


def _stamp_elapsed(report, deadline):
    report.update(ended_time_ns=time.time_ns(), elapsed_monotonic_seconds=time.monotonic() - deadline.started_monotonic,
                  elapsed_continuous_seconds=continuous_seconds() - deadline.started_continuous)
    report["elapsed_realtime_seconds"] = (report["ended_time_ns"] - deadline.started_time_ns) / 1_000_000_000
    report["wall_seconds"] = report["elapsed_continuous_seconds"]


def run_capacity(stage, input_path, workspace):
    """Create one new evidence directory and return its completed/failed report.

    Invalid/missing snapshots also get a failed report. Workspace creation or
    overlapping input/output paths must fail before any output mutation.
    """
    if stage not in {"account", "labels"}:
        raise CapacityError("CAPACITY_STAGE_INVALID")
    input_root = Path(input_path).expanduser().absolute()
    root = Path(workspace).expanduser().resolve()
    resolved_input = input_root.resolve()
    if root == resolved_input or root.is_relative_to(resolved_input) or resolved_input.is_relative_to(root):
        raise CapacityError("CAPACITY_INPUT_OUTPUT_OVERLAP")
    deadline = Deadline()
    usage = resource.getrusage(resource.RUSAGE_SELF)
    destination = root / "capacity-checks" / (stage + "-" + str(deadline.started_time_ns) + "-" + uuid.uuid4().hex)
    destination.mkdir(parents=True, mode=0o700)
    report_path = destination / "report.json"
    report = {"schema": "lqw-packaged-capacity-v1", "status": "running", "stage": stage,
        "source": build_identity(), "platform": platform.platform(), "architecture": platform.machine(),
        "packaged": bool(getattr(sys, "frozen", False)), "input_path": str(input_root),
        "output_directory": str(destination), "report_path": str(report_path),
        "limit_seconds": LIMIT_SECONDS, "clock": clock_info(), "started_time_ns": deadline.started_time_ns,
        "disk_scope": "unique_output_directory_excluding_report_and_pending_report",
        "disk_before_bytes": 0, "max_positions_held": None,
        "warning": "仅固定合成工作负载；不代表真实市场、指定设备或其他硬件容量。"}
    _write_json(report_path, report)
    print(canonical({"stage": stage, "status": "running", "report_path": str(report_path)}), flush=True)
    sink, armed, previous_alarm = None, False, None
    try:
        if not report["clock"]["includes_suspend"]:
            raise CapacityError("CAPACITY_SUSPEND_CLOCK_UNAVAILABLE")
        if threading.current_thread() is not threading.main_thread():
            raise CapacityError("CAPACITY_MAIN_THREAD_REQUIRED")
        if signal.getitimer(signal.ITIMER_REAL)[0]:
            raise CapacityError("CAPACITY_ALARM_ALREADY_IN_USE")
        previous_alarm = signal.getsignal(signal.SIGALRM)
        def timed_out(*_):
            raise CapacityTimeout("CAPACITY_DEADLINE_EXCEEDED")
        signal.signal(signal.SIGALRM, timed_out)
        armed = True
        signal.setitimer(signal.ITIMER_REAL, max(.001, deadline.expires - continuous_seconds()))
        memory, basis = _physical_memory()
        report.update(physical_memory_bytes=memory, physical_memory_basis=basis,
                      sixteen_gib_device_tested=memory == 16 * 1024**3)
        name, config, days, reader, verified = _input(input_root, deadline)
        report.update(workload_name=name, workload=config, workload_sha256=digest(config),
            snapshot_id=reader.identity, manifest_sha256=INPUTS[name]["manifest_sha256"],
            snapshot_verification=verified, actual_input_rows=verified["rows"])
        _write_json(report_path, report, before_publish=deadline.check)
        sink = CheckedDetailSink(destination / "research-details", deadline)
        identities = [f"PERF_{i:06d}" for i in range(config["securities"])]
        if stage == "account":
            weight = format((Decimal(config.get("total_target_weight", "1")) / len(identities)).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN), "f")
            spec = {key: config[key] for key in ("initial_cash", "commission_rate", "minimum_commission", "slippage_bps")}
            spec["strategy"] = {"kind": "buy_hold", "weights": dict.fromkeys(identities, weight)}
            result = run_backtest(spec, reader, detail_sink=sink)
            report.update(metrics=result["metrics"], detail_counts=result.get("detail_counts"),
                          memory_statistics=result.get("memory_statistics"))
        else:
            result = build_label_report(reader, as_of=days[-1], anchor_start=days[-20], anchor_end=days[-1],
                                        detail_sink=sink, cancelled=deadline.check)
            report.update(rows_count=result["rows_count"], peak_buffered_bar_rows=result["peak_buffered_bar_rows"],
                          rows_sha256=result["rows_sha256"])
        deadline.check()
        counts, maximum = _actual_details(sink.root, result["detail_refs"], deadline)
        if any(counts.get(table, 0) != count for table, count in result.get("detail_counts", {}).items()):
            raise CapacityError("CAPACITY_DETAIL_COUNT_MISMATCH")
        if stage == "labels" and counts.get("labels") != config["securities"] * 20 * len(config["label_horizons"]):
            raise CapacityError("CAPACITY_LABEL_COUNT_MISMATCH")
        if stage == "labels" and result["rows_count"] != counts.get("labels"):
            raise CapacityError("CAPACITY_LABEL_COUNT_MISMATCH")
        if stage == "account" and counts.get("equity_curve") != config["calendar_days"]:
            raise CapacityError("CAPACITY_ACCOUNT_COUNT_MISMATCH")
        if stage == "account" and name == "full" and any(value != config["securities"] for value in
                                                        (maximum, counts.get("fills"), counts.get("orders"))):
            raise CapacityError("CAPACITY_FULL_POSITIONS_OR_TRADES_MISMATCH")
        result_path = destination / (stage + "-" + digest(result) + ".json")
        _write_json(result_path, result, before_publish=deadline.check)
        report.update(result_sha256=digest(result), result_path=str(result_path), detail_refs=result["detail_refs"],
                      actual_detail_counts=counts, max_positions_held=maximum if stage == "account" else None)
        deadline.check()
        report["status"] = "completed"
    except BaseException as exc:
        report.update(status="failed", error_type=type(exc).__name__,
                      error_code=str(exc) if isinstance(exc, CapacityError) else "CAPACITY_EXECUTION_FAILED")
        if sink is not None:
            try:
                sink.abort()
            except BaseException:
                report["staging_cleanup_failed"] = True
    finally:
        if armed:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous_alarm)
        after = resource.getrusage(resource.RUSAGE_SELF)
        # Reporting remains possible after the budget is exhausted; no expired
        # run may be published as completed, even if it finished after sleep.
        report.update(disk_after_bytes=_disk_bytes(destination) - report_path.stat().st_size,
            cpu_seconds=round(after.ru_utime + after.ru_stime - usage.ru_utime - usage.ru_stime, 6),
            peak_rss_bytes=after.ru_maxrss if sys.platform == "darwin" else after.ru_maxrss * 1024)
        pending_report = report_path.with_suffix(".pending")
        if pending_report.exists():
            report["disk_after_bytes"] -= pending_report.stat().st_size
        report["disk_added_bytes"] = report["disk_after_bytes"]
        _stamp_elapsed(report, deadline)
        if report["elapsed_realtime_seconds"] < 0:
            report.update(status="failed", error_type="CapacityError", error_code="CAPACITY_REALTIME_CLOCK_REVERSED")
        elif report["elapsed_continuous_seconds"] >= LIMIT_SECONDS:
            report.update(status="failed", error_type="CapacityTimeout", error_code="CAPACITY_DEADLINE_EXCEEDED")
        try:
            _write_json(report_path, report, before_publish=deadline.check if report["status"] == "completed" else None)
        except CapacityTimeout:
            report.update(status="failed", error_type="CapacityTimeout", error_code="CAPACITY_DEADLINE_EXCEEDED")
            _stamp_elapsed(report, deadline)
            _write_json(report_path, report)
        print(canonical({key: report[key] for key in ("stage", "status", "wall_seconds", "peak_rss_bytes", "disk_added_bytes", "report_path")}), flush=True)
    return report
