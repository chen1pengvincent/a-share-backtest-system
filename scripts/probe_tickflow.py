#!/usr/bin/env python3
"""Read-only TickFlow capability probe, using Keychain or the public service."""
from pathlib import Path
import argparse
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lqw.security import Keychain, CredentialError
from lqw.store import Store
from lqw.tickflow_provider import TickFlowClient, daily_rows, midnight_ms


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=ROOT / "workspaces/daily-research-v3")
    parser.add_argument("--service", choices=("public", "authenticated"), default="public")
    parser.add_argument("--symbol", default="600000.SH")
    parser.add_argument("--start", default="2018-05-02")
    parser.add_argument("--end", default="2018-05-04")
    parser.add_argument("--include-restricted", action="store_true", help="同时检查财务与复权因子权限")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    # Existing records are not silently overwritten by a new observation.
    target = args.out / "probe.json"
    if target.exists():
        parser.error("输出位置已有核验记录，请选择新目录")
    key = None
    try:
        if args.service == "authenticated":
            key = Keychain(Store(args.workspace), provider="tickflow").get()
        results = []
        with TickFlowClient(key) as client:
            price = client.daily(args.symbol, args.start, args.end, output_dir=args.out / "raw")
            results.append(price)
            normalization = daily_rows(price) if price["accepted"] else None
            calls = [("/v1/instruments", {"symbols": args.symbol})]
            if args.include_restricted:
                calls += [(path, {"symbols": args.symbol, "start_date": args.start,
                                  "end_date": args.end, "latest": "false"})
                          for path in ("/v1/financials/shares", "/v1/financials/income")]
                calls += [("/v1/klines/ex-factors", {"symbols": args.symbol,
                           "start_time": midnight_ms(args.start), "end_time": midnight_ms(args.end) + 86_399_999})]
            for path, params in calls:
                if results[-1]["status"] in {"credential_invalid", "rate_limited"}:
                    break
                results.append(client.request(path, params, output_dir=args.out / "raw"))
        report = {"provider": "tickflow", "service": args.service, "receipts": results,
                  "daily_observations": normalization, "historical_coverage_certified": False,
                  "volume_and_amount_unit": "supplier_units_not_qualified_for_account_execution",
                  "snapshot_metadata_is_historical_membership_proof": False}
        args.out.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"report": str(target.resolve()),
                          "interfaces": {r["path"]: r["status"] for r in results},
                          "price_rows": len(normalization["rows"]) if normalization else None}, ensure_ascii=False))
        return 0 if all(r["accepted"] for r in results) else 2
    except CredentialError as exc:
        print(json.dumps({"status": exc.code}, ensure_ascii=False))
        return 3
    except Exception as exc:
        print(json.dumps({"status": "probe_failed", "exception_type": type(exc).__name__}, ensure_ascii=False))
        return 4


if __name__ == "__main__":
    sys.exit(main())
