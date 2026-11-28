"""Bounded AKShare calls with frozen HTTP receipts and a user-wide budget.

Only use in an isolated worker: AKShare's synchronous requests transport is
temporarily wrapped so its *nested* HTTP calls cannot evade accounting.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
from . import _filelock as fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit


FAMILY = "cn-first-listed-bank-2025"
PLAN_HASH = "38bb4a879f698ecec07a7f50d3f873d694dbf90c48b700252509226addfa0b10"
CAPS = {"akshare": 60, "tushare": 32}
MAX_BYTES = 50_000_000
FUNCTIONS = {
    "stock_zh_a_hist", "stock_zh_a_daily",
    "stock_zh_index_daily_em", "stock_zh_index_daily",
    "stock_fhps_detail_em", "stock_history_dividend_detail",
    "tool_trade_date_hist_sina", "stock_tfp_em",
    "stock_info_sz_name_code", "stock_info_sz_change_name", "stock_individual_info_em",
}
HOSTS = {
    "push2his.eastmoney.com", "datacenter-web.eastmoney.com", "push2.eastmoney.com",
    "finance.sina.com.cn", "money.finance.sina.com.cn", "vip.stock.finance.sina.com.cn",
    "quotes.sina.cn", "web.ifzq.gtimg.cn", "www.szse.cn",
}


class ProviderError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def ledger_root():
    return Path.home() / "Library/Application Support/Local Quant Workbench/provider-ledgers" / FAMILY


def _atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("wb") as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@contextmanager
def budget():
    root = ledger_root()
    root.mkdir(parents=True, exist_ok=True)
    with (root / "budget.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db = sqlite3.connect(root / "budget.sqlite3")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS policy(provider TEXT PRIMARY KEY,cap INTEGER,prior INTEGER,stopped INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY,provider TEXT,request_key TEXT,started REAL,status TEXT,receipt TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY,receipt TEXT)")
        for provider, cap in CAPS.items():
            db.execute("INSERT OR IGNORE INTO policy VALUES(?,?,?,0)", (provider, cap, 21 if provider == "tushare" else 0))
            row = db.execute("SELECT * FROM policy WHERE provider=?", (provider,)).fetchone()
            if row["cap"] != cap or row["prior"] != (21 if provider == "tushare" else 0):
                raise ProviderError("PROVIDER_BUDGET_POLICY_CHANGED")
        db.commit()
        try:
            yield db, root
        finally:
            db.close()


def budget_status():
    with budget() as (db, root):
        return {r["provider"]: {"cap": r["cap"], "prior": r["prior"], "attempts": r["prior"] + db.execute(
            "SELECT COUNT(*) FROM attempts WHERE provider=?", (r["provider"],)).fetchone()[0],
            "stopped_on_denial": bool(r["stopped"])} for r in db.execute("SELECT * FROM policy")}


def request_tushare_in_family(client, request):
    """Additional scoped Tushare attempts share the original 21/32 budget."""
    with budget() as (db, root):
        policy = db.execute("SELECT * FROM policy WHERE provider='tushare'").fetchone()
        count = db.execute("SELECT COUNT(*) FROM attempts WHERE provider='tushare'").fetchone()[0]
        if policy["stopped"] or policy["prior"] + count >= policy["cap"]:
            raise ProviderError("TUSHARE_FAMILY_BUDGET_OR_PROVIDER_STOP")
        key = digest(canonical(request))
        if db.execute("SELECT COUNT(*) FROM attempts WHERE provider='tushare' AND request_key=?", (key,)).fetchone()[0] >= 2:
            raise ProviderError("TUSHARE_ENDPOINT_RETRY_EXHAUSTED")
        previous = db.execute("SELECT MAX(started) FROM attempts").fetchone()[0]
        if previous:
            time.sleep(max(0, previous + 1.25 - time.time()))
        attempt = db.execute("INSERT INTO attempts(provider,request_key,started,status) VALUES('tushare',?,?,'reserved')", (key, time.time())).lastrowid
        db.commit()
        status = "interrupted_or_failed"
        try:
            result = client.request(request["api"], request["params"], limit=request["limit"])
            status = result.get("status", "unrecognized")
            return result
        finally:
            db.execute("UPDATE attempts SET status=? WHERE id=?", (status, attempt))
            if status in {"rate_limited", "permission_denied", "credential_invalid"}:
                db.execute("UPDATE policy SET stopped=1 WHERE provider='tushare'")
            db.commit()


def validate_result(result, root=None):
    root = Path(root) if root is not None else ledger_root()
    if result.get("id") != digest(canonical({k: v for k, v in result.items() if k != "id"})):
        raise ProviderError("AKSHARE_RESULT_HASH")
    if result.get("status") == "success" and result.get("rows_sha256") != digest(canonical(result.get("rows"))):
        raise ProviderError("AKSHARE_ROWS_HASH")
    for ref in result.get("http_receipts", []):
        relative = ref.get("receipt", "")
        if not relative.startswith("receipts/") or Path(relative).name != relative.removeprefix("receipts/"):
            raise ProviderError("AKSHARE_RECEIPT_PATH")
        raw = (root / relative).read_bytes()
        if digest(raw) != ref.get("sha256"):
            raise ProviderError("AKSHARE_RECEIPT_HASH")
        receipt = json.loads(raw)
        if "body_path" in receipt:
            if receipt["body_path"] != "bodies/" + receipt["body_sha256"] + ".bin":
                raise ProviderError("AKSHARE_BODY_PATH")
            if digest((root / receipt["body_path"]).read_bytes()) != receipt["body_sha256"]:
                raise ProviderError("AKSHARE_BODY_HASH")
    return result


def replay_frozen_result(result, root):
    """Rebuild AKShare's table from its exact frozen HTTP responses, offline.

    Matching hashes alone do not prove that a price table came from a price
    response. This transport rejects every request absent from that call's
    receipts and never delegates to a network transport.
    """
    import akshare as ak
    import requests
    validate_result(result, root)
    call = result["call"]
    if call.get("library") != "akshare" or call.get("version") != ak.__version__ or call["function"] not in FUNCTIONS:
        raise ProviderError("AKSHARE_REPLAY_LIBRARY_MISMATCH")
    available = {}
    for ref in result["http_receipts"]:
        receipt = json.loads((Path(root) / ref["receipt"]).read_bytes())
        if receipt.get("function") != call["function"] or receipt.get("status") != "success" or receipt.get("http_status") != 200:
            raise ProviderError("AKSHARE_REPLAY_RECEIPT_FUNCTION")
        available[receipt["url"]] = receipt
    used = set()
    original = requests.Session.send
    def send(session, request, **kwargs):
        parsed = urlsplit(request.url)
        url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True))), ""))
        if request.method != "GET" or request.body or url not in available:
            raise ProviderError("AKSHARE_REPLAY_NETWORK_FORBIDDEN")
        receipt = available[url]
        used.add(url)
        response = requests.Response()
        response.status_code = receipt["http_status"]
        response.url, response.request = request.url, request
        response._content = (Path(root) / receipt["body_path"]).read_bytes()
        response.encoding = receipt["encoding"]
        response.headers.update(receipt["response_headers"])
        return response
    try:
        requests.Session.send = send
        fn = getattr(ak, call["function"])
        if hasattr(fn, "cache_clear"):
            fn.cache_clear()
        frame = fn(**call["params"])
        rows = json.loads(frame.to_json(orient="records", date_format="iso", force_ascii=False))
        if used != set(available) or rows != result["rows"] or list(frame.columns) != result["columns"]:
            raise ProviderError("AKSHARE_REPLAY_TABLE_MISMATCH")
    finally:
        requests.Session.send = original
    return True


def collect(function, params, output_dir):
    """No implicit retries. A caller may explicitly retry a failed endpoint once."""
    if function not in FUNCTIONS or type(params) is not dict:
        raise ProviderError("AKSHARE_FUNCTION_UNSUPPORTED")
    import akshare as ak
    import pandas as pd
    import requests
    import platform
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with budget() as (db, root):
        call = {"function": function, "params": params, "library": "akshare", "version": ak.__version__,
                "python": platform.python_version(), "plan_sha256": PLAN_HASH}
        key = digest(canonical(call))
        dest = output_dir / (key + ".json")
        if dest.exists():
            previous = json.loads(dest.read_bytes())
            if previous.get("call") == call and previous.get("status") == "success":
                return validate_result(previous, root)
        receipts = []
        original_send = requests.Session.send

        def send(session, request, **kwargs):
            parsed = urlsplit(request.url)
            if request.method != "GET" or request.body or parsed.hostname not in HOSTS:
                raise ProviderError("AKSHARE_UNREVIEWED_HTTP_REQUEST")
            normalized = urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                                    urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True))), ""))
            request_key = digest(normalized.encode())
            cached = db.execute("SELECT receipt FROM cache WHERE key=?", (request_key,)).fetchone()
            if cached:
                receipt = json.loads((root / cached[0]).read_bytes())
                body = (root / receipt["body_path"]).read_bytes()
                if digest(body) != receipt["body_sha256"]:
                    raise ProviderError("AKSHARE_CACHE_CORRUPT")
                response = requests.Response()
                response.status_code = receipt["http_status"]
                response._content = body
                response.url = request.url
                response.headers.update(receipt["response_headers"])
                response.encoding = receipt["encoding"]
                response.request = request
                receipts.append({"receipt": cached[0], "cached": True, "sha256": digest(canonical(receipt))})
                return response
            policy = db.execute("SELECT * FROM policy WHERE provider='akshare'").fetchone()
            if policy["stopped"]:
                raise ProviderError("AKSHARE_STOPPED_ON_DENIAL")
            attempts = db.execute("SELECT COUNT(*) FROM attempts WHERE provider='akshare'").fetchone()[0]
            if attempts + policy["prior"] >= policy["cap"]:
                raise ProviderError("AKSHARE_BUDGET_EXHAUSTED")
            if db.execute("SELECT COUNT(*) FROM attempts WHERE request_key=?", (request_key,)).fetchone()[0] >= 2:
                raise ProviderError("AKSHARE_ENDPOINT_RETRY_EXHAUSTED")
            previous = db.execute("SELECT MAX(started) FROM attempts").fetchone()[0]
            if previous:
                time.sleep(max(0, previous + 1.25 - time.time()))
            attempt = db.execute("INSERT INTO attempts(provider,request_key,started,status) VALUES('akshare',?,?,'reserved')",
                                 (request_key, time.time())).lastrowid
            db.commit()  # A killed process still consumes this attempt.
            receipt = {"url": normalized, "method": "GET", "started_at": now(), "attempt": attempt,
                       "function": function, "library_version": ak.__version__}
            try:
                for adapter in session.adapters.values():
                    adapter.max_retries = requests.adapters.Retry(total=0)
                kwargs.update(timeout=20, allow_redirects=False, stream=True)
                response = original_send(session, request, **kwargs)
                size = sum(p.stat().st_size for p in (root / "bodies").glob("*") if p.is_file())
                chunks = []
                for chunk in response.iter_content(65536):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        response.close()
                        raise ProviderError("AKSHARE_STORAGE_BUDGET_EXHAUSTED")
                    chunks.append(chunk)
                body = b"".join(chunks)
                response._content = body
                response._content_consumed = True
                body_hash = digest(body)
                body_path = "bodies/" + body_hash + ".bin"
                _atomic(root / body_path, body)
                receipt.update(http_status=response.status_code, body_path=body_path, body_sha256=body_hash,
                               response_headers={k: v for k, v in response.headers.items() if k.lower() in {"content-type", "content-encoding"}},
                               encoding=response.encoding)
                if response.status_code in {401, 403, 429}:
                    db.execute("UPDATE policy SET stopped=1 WHERE provider='akshare'")
                    raise ProviderError("AKSHARE_RATE_OR_PERMISSION_DENIED")
                if response.is_redirect:
                    raise ProviderError("AKSHARE_REDIRECT_REQUIRES_REVIEW")
                response.raise_for_status()
                receipt["status"] = "success"
            except Exception as exc:
                receipt["status"] = "failed"
                receipt["error"] = str(exc) if isinstance(exc, ProviderError) else type(exc).__name__
                raise
            finally:
                receipt["finished_at"] = now()
                relative = "receipts/" + str(attempt) + ".json"
                _atomic(root / relative, canonical(receipt))
                db.execute("UPDATE attempts SET status=?,receipt=? WHERE id=?", (receipt["status"], relative, attempt))
                if receipt["status"] == "success":
                    db.execute("INSERT OR REPLACE INTO cache VALUES(?,?)", (request_key, relative))
                db.commit()
                receipts.append({"receipt": relative, "cached": False, "sha256": digest(canonical(receipt))})
            return response

        requests.Session.send = send
        result = {"call": call, "started_at": now()}
        try:
            fn = getattr(ak, function)
            if hasattr(fn, "cache_clear"):
                fn.cache_clear()
            frame = fn(**params)
            # pandas serializes dates without inventing publication timestamps.
            rows = json.loads(frame.to_json(orient="records", date_format="iso", force_ascii=False))
            result.update(status="success", columns=list(frame.columns), rows=rows, rows_sha256=digest(canonical(rows)))
        except Exception as exc:
            result.update(status="failed", error=str(exc) if isinstance(exc, ProviderError) else type(exc).__name__)
        finally:
            requests.Session.send = original_send
        result.update(finished_at=now(), http_receipts=receipts)
        result["id"] = digest(canonical(result))
        # Failures are immutable too; the deterministic success pointer is never
        # used as the only copy of a prior attempt.
        _atomic(output_dir / (result["id"] + ".receipt.json"), canonical(result))
        if result["status"] == "success":
            _atomic(dest, canonical(result))
        return result
