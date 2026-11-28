"""Controlled account probe. No token is printed, written, or passed in argv."""
from pathlib import Path
import json
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from lqw.store import Store
from lqw.security import Keychain, CredentialError
from lqw.data import TushareClient

try:
    store = Store(root / "workspaces/acceptance")
    credential = Keychain(store)
    with TushareClient(credential.get(), max_attempts=1) as client:
        result = client.probe()
    (root / "evidence/tushare-probe.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"credential_verified": result["credential_verified"], "interfaces": {name: value["status"] for name, value in result["capabilities"].items()}}, ensure_ascii=False))
except CredentialError as exc:
    print(json.dumps({"status": exc.code, "message": str(exc)}, ensure_ascii=False))
    sys.exit(2)
except Exception as exc:
    print(json.dumps({"status": "probe_failed", "exception_type": type(exc).__name__}))
    sys.exit(3)
