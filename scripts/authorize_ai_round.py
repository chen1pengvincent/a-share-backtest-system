"""One authorized development round only; no reset switch and no secret output."""
import argparse
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from lqw.ai_budget import AIError, Budget, CAMPAIGN

parser = argparse.ArgumentParser()
parser.add_argument("action", choices=["initialize", "status", "close"])
parser.add_argument("--authorized-request", choices=["680253235"])
args = parser.parse_args()
try:
    budget = Budget()
    if args.action == "initialize":
        if args.authorized_request != "680253235":
            parser.error("Initialize requires this round's explicit recorded user authorization")
        result = budget.initialize(root / ".ai-round2")
    elif args.action == "close":
        result = budget.close()
    else:
        result = budget.summary()
    print(json.dumps(result, ensure_ascii=False, indent=2))
except AIError as exc:
    print(json.dumps({"status": "blocked", "code": exc.code, "message": str(exc)}, ensure_ascii=False))
    raise SystemExit(2)
