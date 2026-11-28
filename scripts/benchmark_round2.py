"""Fixed synthetic capacity workloads; no network, credentials, or market claims."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN
import json
from pathlib import Path
import platform
import resource
import subprocess
import sys
import time

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from lqw.build_info import build_identity
from lqw.data import open_snapshot, write_snapshot_stream
from lqw.detail_store import DetailSink
from lqw.engine import run_backtest
from lqw.labels import build_label_report
from lqw.store import canonical, digest

WORKLOADS = {
    "pilot": {"securities": 1000, "start_date": "2012-01-03", "end_date": "2015-12-31"},
    "full": {"securities": 6000, "start_date": "2012-01-03", "end_date": "2026-09-30"},
}


def workload(name):
    config = {"schema": "round2-capacity-v1", "evidence": "synthetic", "calendar": "weekdays_only_not_real_market",
        "prices": "constant_10_plus_security_index_mod_41_raw_cny", "volume_shares": 100_000_000,
        "initial_cash": "1000000000", "strategy": "buy_hold_all_securities_equal_floor_8dp",
        "commission_rate": "0.0003", "minimum_commission": "5", "slippage_bps": "10",
        "label_horizons": [1, 3, 5, 7, 10], "labels_anchor_window": "last_20_synthetic_sessions",
        "detail_mode": "artifact", "purpose": "capacity_only_not_market_or_hardware_equivalence", **WORKLOADS[name]}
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


def disk_bytes(root):
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file() and not path.is_symlink())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("workload", choices=WORKLOADS)
    parser.add_argument("stage", choices=["generate", "account", "labels"])
    args = parser.parse_args()
    config, days = workload(args.workload)
    config_sha = digest(config)
    root = PROJECT / "workspaces" / ("performance-" + args.workload)
    root.mkdir(parents=True, exist_ok=True)
    contract_path = root / "workload.json"
    if contract_path.exists() and contract_path.read_text() != canonical(config):
        raise RuntimeError("Existing benchmark workload differs; will not overwrite evidence")
    if not contract_path.exists():
        contract_path.write_text(canonical(config))
    before = disk_bytes(root)
    wall = time.monotonic()
    usage = resource.getrusage(resource.RUSAGE_SELF)
    memory = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.memsize"], capture_output=True, timeout=5)
    physical_memory = int(memory.stdout) if memory.returncode == 0 and memory.stdout.strip().isdigit() else None
    output = {"workload": config, "workload_sha256": config_sha, "stage": args.stage,
        "source": build_identity(), "platform": platform.platform(), "physical_memory_bytes": physical_memory,
        "physical_memory_basis": "sysctl_hw_memsize" if physical_memory else "unavailable_in_process",
        "sixteen_gib_device_tested": physical_memory == 16 * 1024**3,
        "disk_before_bytes": before, "status": "running"}
    destination = PROJECT / "evidence" / "round2" / ("performance-" + args.workload + "-" + args.stage + "-" + str(time.time_ns()) + ".json")
    destination.write_text(json.dumps(output, ensure_ascii=False, indent=2))
    print(canonical({"stage": args.stage, "status": "started", "workload_sha256": config_sha,
                     "bar_rows": config["bar_rows"], "evidence_file": str(destination)}), flush=True)
    try:
        identities = [f"PERF_{i:06d}" for i in range(config["securities"])]
        if args.stage == "generate":
            if (root / "snapshot-id.txt").exists():
                raise RuntimeError("Existing benchmark input is immutable; use account or labels stage")
            securities = [{"security_id": sid, "code": sid, "board": "synthetic", "list_date": days[0]}
                          for sid in identities]
            metadata = {"evidence": "synthetic", "price_basis": "raw", "volume_unit": "shares", "calendar": days,
                "quality": {"complete": True, "issues": [], "scope": "synthetic_generator_contract"},
                "coverage": {"start_date": days[0], "end_date": days[-1], "securities": len(identities), "rows": config["bar_rows"]},
                "source": {"kind": "synthetic", "generator": config["schema"], "workload_sha256": config_sha},
                "warnings": ["虚构证券、工作日历、价格和交易制度；仅测试容量，不能代表真实市场。"],
                "corporate_actions": [], "securities": securities, "benchmark_kind": "synthetic_price_index",
                "rules": [{"board": "synthetic", "effective_from": days[0], "buy_min": 100, "buy_step": 100,
                           "sell_step": 1, "stamp_tax_sell": "0.001", "transfer_fee": "0.00001", "t_plus": 1, "price_tick": "0.01"}]}
            def bars():
                for day in days:
                    for i, sid in enumerate(identities):
                        price = str(10 + i % 41)
                        yield {"date": day, "security_id": sid, "open": price, "high": price, "low": price,
                            "close": price, "volume": config["volume_shares"], "suspended": False,
                            "limit_up": None, "limit_down": None, "known_at": day + "T15:00:00+08:00"}
            info = write_snapshot_stream(root / "snapshots", metadata,
                {"bars": bars, "benchmark": lambda: ({"date": day, "close": "100"} for day in days)})
            (root / "snapshot-id.txt").write_text(info["id"])
            output["snapshot_id"] = info["id"]
        else:
            snapshot_id = (root / "snapshot-id.txt").read_text().strip()
            reader = open_snapshot(root / "snapshots", snapshot_id)
            sink = DetailSink(root / "research-details")
            if args.stage == "account":
                weight = format((Decimal(config.get("total_target_weight", "1")) / len(identities)).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN), "f")
                spec = {key: config[key] for key in ("initial_cash", "commission_rate", "minimum_commission", "slippage_bps")}
                spec["strategy"] = {"kind": "buy_hold", "weights": dict.fromkeys(identities, weight)}
                result = run_backtest(spec, reader, detail_sink=sink)
                output.update(metrics=result["metrics"], detail_counts=result.get("detail_counts"),
                              memory_statistics=result.get("memory_statistics"))
                output["max_positions_held"] = max((len(row.get("positions", {})) for row in sink.iter_rows("equity_curve")), default=0)
            else:
                result = build_label_report(reader, as_of=days[-1], anchor_start=days[-20], anchor_end=days[-1],
                    detail_sink=sink)
                output.update(rows_count=result["rows_count"], peak_buffered_bar_rows=result["peak_buffered_bar_rows"],
                              rows_sha256=result["rows_sha256"])
            result_path = root / (args.stage + "-" + digest(result) + ".json")
            result_path.write_text(canonical(result))
            output.update(snapshot_id=snapshot_id, result_sha256=digest(result), result_path=str(result_path),
                          detail_refs=result.get("detail_refs"))
        output["status"] = "completed"
    except Exception as exc:
        output.update(status="failed", error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        after = resource.getrusage(resource.RUSAGE_SELF)
        output.update(wall_seconds=round(time.monotonic()-wall, 3),
            cpu_seconds=round(after.ru_utime + after.ru_stime - usage.ru_utime - usage.ru_stime, 3),
            peak_rss_bytes=after.ru_maxrss if sys.platform == "darwin" else after.ru_maxrss * 1024,
            disk_after_bytes=disk_bytes(root))
        output["disk_added_bytes"] = output["disk_after_bytes"] - before
        destination.write_text(json.dumps(output, ensure_ascii=False, indent=2))
        print(canonical({key: output[key] for key in ("stage", "status", "wall_seconds", "peak_rss_bytes", "disk_added_bytes")}), flush=True)


if __name__ == "__main__":
    main()
