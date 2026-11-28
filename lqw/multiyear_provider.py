"""Durable, serial collection for the preregistered historical programme.

The ledger is user-wide, independent of workspace restore. A reservation is
committed before HTTP and never refunded. Exact response bytes and typed table
outputs are separate evidence; obtaining rows does not qualify a backtest.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from . import _filelock as fcntl
import hashlib
import inspect
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .data import API_FIELDS, TushareClient, canonical, response_has_continuation
from .akshare_provider import ProviderError, FUNCTIONS as OLD_FUNCTIONS, HOSTS as OLD_HOSTS

PROGRAMME = "8840645422c6f414f2f7f4b1735df8a2f3396f149cc9b91cd3e58223ac92937f"
FAMILY = "cn-historical-a-2012-through-latest-20261011"
CAPS = {"tushare": 30000, "akshare": 15000}
RAW_CAP = 12_000_000_000
STORAGE_POLICY_SCHEMA = "lqw-raw-storage-policy-v1"
_INVENTORIED = set()
FUNCTIONS = OLD_FUNCTIONS | {
    "stock_info_sh_delist", "stock_info_sz_delist", "stock_info_bj_name_code",
    "stock_info_sh_name_code", "stock_allotment_cninfo",
}
HOSTS = OLD_HOSTS | {"query.sse.com.cn", "www.bse.cn", "webapi.cninfo.com.cn", "stock.finance.sina.com.cn"}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def ledger_root():
    return Path.home() / "Library/Application Support/Local Quant Workbench/provider-ledgers" / FAMILY


def atomic(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


@contextmanager
def ledger(root=None):
    root = Path(root) if root is not None else ledger_root()
    root.mkdir(parents=True, exist_ok=True)
    with (root / "budget.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db = sqlite3.connect(root / "budget.sqlite3")
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS policy(provider TEXT PRIMARY KEY,cap INTEGER,programme TEXT);
                CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY,provider TEXT,endpoint TEXT,request_key TEXT,started REAL,status TEXT,receipt TEXT);
                CREATE TABLE IF NOT EXISTS stops(provider TEXT,endpoint TEXT,reason TEXT,PRIMARY KEY(provider,endpoint));
                CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY,receipt TEXT);
                CREATE TABLE IF NOT EXISTS bodies(sha256 TEXT PRIMARY KEY,size INTEGER);
                CREATE TABLE IF NOT EXISTS storage_roots(path TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS artifacts(path TEXT PRIMARY KEY,size INTEGER);
                CREATE TABLE IF NOT EXISTS storage_policy_history(revision INTEGER PRIMARY KEY,sha256 TEXT UNIQUE NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS storage_policy_state(singleton INTEGER PRIMARY KEY CHECK(singleton=1),sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS storage_failures(id INTEGER PRIMARY KEY,at TEXT NOT NULL,reason TEXT NOT NULL,policy_sha256 TEXT NOT NULL,details TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS storage_stop_resolutions(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS storage_stages(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS storage_stage_completions(stage_id TEXT PRIMARY KEY,sha256 TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS storage_policy_no_replace BEFORE INSERT ON storage_policy_history
                    WHEN EXISTS(SELECT 1 FROM storage_policy_history WHERE revision=NEW.revision OR sha256=NEW.sha256)
                    BEGIN SELECT RAISE(ABORT, 'STORAGE_POLICY_HISTORY_IMMUTABLE'); END;
                CREATE TRIGGER IF NOT EXISTS storage_policy_no_update BEFORE UPDATE ON storage_policy_history
                    BEGIN SELECT RAISE(ABORT, 'STORAGE_POLICY_HISTORY_IMMUTABLE'); END;
                CREATE TRIGGER IF NOT EXISTS storage_policy_no_delete BEFORE DELETE ON storage_policy_history
                    BEGIN SELECT RAISE(ABORT, 'STORAGE_POLICY_HISTORY_IMMUTABLE'); END;
            """)
            for table, key in (("storage_stages", "id"), ("storage_stage_completions", "stage_id"), ("storage_stop_resolutions", "id")):
                db.executescript(f"""
                    CREATE TRIGGER IF NOT EXISTS {table}_no_replace BEFORE INSERT ON {table}
                        WHEN EXISTS(SELECT 1 FROM {table} WHERE {key}=NEW.{key})
                        BEGIN SELECT RAISE(ABORT, 'STORAGE_STAGE_HISTORY_IMMUTABLE'); END;
                    CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table}
                        BEGIN SELECT RAISE(ABORT, 'STORAGE_STAGE_HISTORY_IMMUTABLE'); END;
                    CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table}
                        BEGIN SELECT RAISE(ABORT, 'STORAGE_STAGE_HISTORY_IMMUTABLE'); END;
                """)
            for provider, cap in CAPS.items():
                db.execute("INSERT OR IGNORE INTO policy VALUES(?,?,?)", (provider, cap, PROGRAMME))
                if tuple(db.execute("SELECT cap,programme FROM policy WHERE provider=?", (provider,)).fetchone()) != (cap, PROGRAMME):
                    raise ProviderError("MULTIYEAR_POLICY_CHANGED")
            db.commit()
            initialize_storage_policy(db)
            register_storage(db, root, root)
            yield db, root
        finally:
            db.close()


def prior_usage():
    """134 archived TS attempts plus the old family's live counter, never reset."""
    old = ledger_root().parent / "cn-first-listed-bank-2025/budget.sqlite3"
    if not old.is_file():
        raise ProviderError("PRIOR_USAGE_LEDGER_MISSING")
    with sqlite3.connect(old.as_uri() + "?mode=ro", uri=True) as db:
        result = {}
        for provider, fixed in (("tushare", 134), ("akshare", 0)):
            policy = db.execute("SELECT prior FROM policy WHERE provider=?", (provider,)).fetchone()
            if policy is None:
                raise ProviderError("PRIOR_USAGE_LEDGER_MISSING")
            result[provider] = fixed + policy[0] + db.execute("SELECT COUNT(*) FROM attempts WHERE provider=?", (provider,)).fetchone()[0]
    return result


def status(root=None):
    prior = prior_usage()
    with ledger(root) as (db, _):
        return {p: {"new_cap": cap, "prior_attempts": prior[p],
                    "new_attempts": db.execute("SELECT COUNT(*) FROM attempts WHERE provider=?", (p,)).fetchone()[0],
                    "stops": [dict(r) for r in db.execute("SELECT endpoint,reason FROM stops WHERE provider=?", (p,))]}
                for p, cap in CAPS.items()}


def reserve(db, provider, endpoint, key):
    if db.execute("SELECT 1 FROM stops WHERE provider=? AND endpoint IN (?, '*')", (provider, endpoint)).fetchone():
        raise ProviderError("PROVIDER_PERSISTENT_STOP")
    if db.execute("SELECT COUNT(*) FROM attempts WHERE provider=?", (provider,)).fetchone()[0] >= CAPS[provider]:
        raise ProviderError("PROVIDER_BUDGET_EXHAUSTED")
    if db.execute("SELECT COUNT(*) FROM attempts WHERE provider=? AND request_key=?", (provider, key)).fetchone()[0] >= 2:
        raise ProviderError("IDENTICAL_REQUEST_RETRY_EXHAUSTED")
    # Leave room for the maximum body, parsed receipt and workspace copies
    # before sending HTTP. These reservations are serial under the global lock.
    check_space(db, 40_000_000 if provider == "tushare" else 220_000_000)
    previous = db.execute("SELECT MAX(started) FROM attempts").fetchone()[0]
    if previous:
        time.sleep(max(0, previous + 1.25 - time.time()))
    attempt = db.execute("INSERT INTO attempts(provider,endpoint,request_key,started,status) VALUES(?,?,?,?,'reserved_outcome_unknown')",
                         (provider, endpoint, key, time.time())).lastrowid
    db.commit()
    return attempt


def body_ref(db, root, raw):
    sha = digest(raw)
    if not db.execute("SELECT 1 FROM bodies WHERE sha256=?", (sha,)).fetchone():
        budget_atomic(db, root / "bodies" / (sha + ".bin"), raw)
        db.execute("INSERT INTO bodies VALUES(?,?)", (sha, len(raw)))
        db.commit()
    return {"body_path": "bodies/" + sha + ".bin", "body_sha256": sha, "body_size": len(raw)}


def register_storage(db, root, directory, *, force=False):
    directory = Path(directory).resolve()
    db.execute("INSERT OR IGNORE INTO storage_roots VALUES(?)", (str(directory),))
    # Reconcile crash leftovers once per process and destination. Normal writes
    # update the byte ledger immediately, avoiding quadratic directory scans.
    key = (str(root), str(directory))
    if force or key not in _INVENTORIED:
        overhead_paths = {Path(root).resolve() / name for name in (
            "budget.sqlite3", "budget.sqlite3-journal", "budget.sqlite3-wal", "budget.sqlite3-shm", "budget.lock")}
        for row in list(db.execute("SELECT path FROM storage_roots")):
            directory = Path(row[0])
            if directory.is_file() or directory.is_symlink() or directory.resolve() != directory:
                raise ProviderError("STORAGE_ROOT_NOT_CANONICAL_DIRECTORY")
            for path in directory.rglob("*"):
                if path.is_symlink():
                    raise ProviderError("STORAGE_ROOT_UNEXPECTED_SYMLINK")
                if path.is_file() and path.resolve() not in overhead_paths:
                    db.execute("INSERT OR REPLACE INTO artifacts VALUES(?,?)", (str(path.resolve()), path.stat().st_size))
        for row in list(db.execute("SELECT path FROM artifacts")):
            if not Path(row[0]).is_file():
                db.execute("DELETE FROM artifacts WHERE path=?", (row[0],))
        _INVENTORIED.add(key)
    db.commit()


def initial_storage_policy():
    return {"schema_version": STORAGE_POLICY_SCHEMA, "revision": 1, "previous_sha256": None,
            "programme_sha256": PROGRAMME, "raw_storage_bytes": RAW_CAP,
            "minimum_free_disk_bytes": 0, "request_caps": dict(CAPS),
            "accounting": "absolute_file_paths_no_content_or_inode_deduplication",
            "reason": "Original preregistered programme resource estimate",
            "evidence_refs": [{"path": "programme-v1.json", "sha256": PROGRAMME}]}


def initialize_storage_policy(db):
    rows = db.execute("SELECT COUNT(*) FROM storage_policy_history").fetchone()[0]
    state = db.execute("SELECT sha256 FROM storage_policy_state WHERE singleton=1").fetchone()
    if not rows and state is None:
        payload = canonical(initial_storage_policy()).decode()
        sha = digest(payload.encode())
        db.execute("INSERT INTO storage_policy_history VALUES(?,?,?)", (1, sha, payload))
        db.execute("INSERT INTO storage_policy_state VALUES(1,?)", (sha,))
        db.commit()
    current_storage_policy(db)


def current_storage_policy(db):
    """Validate the append-only resource history; request limits never change."""
    expected = initial_storage_policy()
    keys = set(expected)
    previous_sha, previous_cap, previous_free = None, 0, 0
    rows = db.execute("SELECT revision,sha256,payload FROM storage_policy_history ORDER BY revision").fetchall()
    for index, (revision, sha, payload) in enumerate(rows, 1):
        try:
            value = json.loads(payload)
            valid = (set(value) == keys and payload.encode() == canonical(value)
                and digest(payload.encode()) == sha and revision == index
                and type(value["revision"]) is int and value["revision"] == index
                and value["schema_version"] == STORAGE_POLICY_SCHEMA and value["programme_sha256"] == PROGRAMME
                and value["previous_sha256"] == previous_sha and canonical(value["request_caps"]) == canonical(CAPS)
                and value["accounting"] == expected["accounting"]
                and type(value["raw_storage_bytes"]) is int and value["raw_storage_bytes"] > previous_cap
                and type(value["minimum_free_disk_bytes"]) is int and value["minimum_free_disk_bytes"] >= previous_free
                and isinstance(value["reason"], str) and bool(value["reason"].strip())
                and isinstance(value["evidence_refs"], list) and bool(value["evidence_refs"])
                and all(type(ref) is dict and set(ref) == {"path", "sha256"}
                    and isinstance(ref["path"], str) and bool(ref["path"])
                    and isinstance(ref["sha256"], str) and len(ref["sha256"]) == 64
                    and all(c in "0123456789abcdef" for c in ref["sha256"])
                    for ref in value["evidence_refs"]))
        except (ValueError, TypeError, KeyError, AttributeError):
            valid = False
        if not valid or (index == 1 and value != expected):
            raise ProviderError("STORAGE_POLICY_HISTORY_INVALID")
        previous_sha, previous_cap, previous_free = sha, value["raw_storage_bytes"], value["minimum_free_disk_bytes"]
    state = db.execute("SELECT sha256 FROM storage_policy_state WHERE singleton=1").fetchone()
    if not rows or state is None or state[0] != previous_sha:
        raise ProviderError("STORAGE_POLICY_HEAD_MISMATCH")
    return {**value, "sha256": previous_sha}


def activate_storage_policy(db, policy):
    """Called only by explicit local resource administration under ledger()."""
    if db.in_transaction:
        raise ProviderError("STORAGE_POLICY_REQUIRES_CLEAN_TRANSACTION")
    if type(policy) is not dict:
        raise ProviderError("STORAGE_POLICY_INVALID_OBJECT")
    previous = current_storage_policy(db)
    if digest(canonical(policy)) == previous["sha256"]:
        return previous  # Retry after a committed activation cannot append twice.
    if policy.get("revision") != previous["revision"] + 1 or policy.get("previous_sha256") != previous["sha256"]:
        raise ProviderError("STORAGE_POLICY_PARENT_MISMATCH")
    payload = canonical(policy).decode()
    sha = digest(payload.encode())
    # Own the whole transaction, including commit failure. A released savepoint
    # cannot undo an amendment left pending by a blocked outer commit.
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO storage_policy_history VALUES(?,?,?)", (policy["revision"], sha, payload))
        db.execute("UPDATE storage_policy_state SET sha256=? WHERE singleton=1", (sha,))
        checked = current_storage_policy(db)
        check_space(db, 0, persist_stop=False)
        db.commit()
        return checked
    except BaseException:
        db.rollback()
        raise


def _valid_stage_refs(refs):
    return (type(refs) is list and bool(refs) and all(
        type(ref) is dict and set(ref) == {"path", "sha256"}
        and type(ref["path"]) is str and bool(ref["path"])
        and type(ref["sha256"]) is str and len(ref["sha256"]) == 64
        and all(c in "0123456789abcdef" for c in ref["sha256"]) for ref in refs))


def resolve_storage_stop(db, *, failure_id, policy_sha256, reason, evidence_refs, evidence_root):
    """Explicit reviewed recovery; never invoked by collection or policy activation.

    Keep the original failure and append an immutable resolution before clearing
    only the matching storage stops, in one transaction. Other provider stops,
    request reservations, caches, and limits are untouched.
    """
    if db.in_transaction:
        raise ProviderError("STORAGE_RECOVERY_REQUIRES_CLEAN_TRANSACTION")
    if type(failure_id) is not int or failure_id < 1 or not isinstance(reason, str) or not reason.strip() or not _valid_stage_refs(evidence_refs):
        raise ProviderError("STORAGE_RECOVERY_INVALID_REVIEW")
    base = Path(evidence_root).resolve(strict=True)
    for ref in evidence_refs:
        relative = Path(ref["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ProviderError("STORAGE_RECOVERY_EVIDENCE_PATH")
        path = base / relative
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(base) or digest(path.read_bytes()) != ref["sha256"]:
            raise ProviderError("STORAGE_RECOVERY_EVIDENCE_CHANGED")
    policy = current_storage_policy(db)
    if policy["sha256"] != policy_sha256:
        raise ProviderError("STORAGE_RECOVERY_POLICY_CHANGED")
    identity_fields = {"failure_id": failure_id, "policy_sha256": policy_sha256, "reason": reason, "evidence_refs": evidence_refs}
    identity = digest(canonical(identity_fields))
    previous = db.execute("SELECT payload FROM storage_stop_resolutions WHERE id=?", (identity,)).fetchone()
    if previous:
        # An old retry never clears a later failure with the same reason.
        return json.loads(previous[0])
    failure = db.execute("SELECT * FROM storage_failures WHERE id=?", (failure_id,)).fetchone()
    if failure is None or failure_id != db.execute("SELECT MAX(id) FROM storage_failures").fetchone()[0] or failure["reason"] not in {"raw_storage_exhausted", "disk_headroom_exhausted"}:
        raise ProviderError("STORAGE_RECOVERY_FAILURE_CHANGED")
    if failure["reason"] == "raw_storage_exhausted" and failure["policy_sha256"] == policy_sha256:
        raise ProviderError("STORAGE_RECOVERY_REQUIRES_RESOURCE_AMENDMENT")
    if not any(ref in policy["evidence_refs"] for ref in evidence_refs):
        raise ProviderError("STORAGE_RECOVERY_REVIEW_NOT_BOUND_TO_POLICY")
    database = Path(db.execute("PRAGMA database_list").fetchone()[2])
    register_storage(db, database.parent, database.parent, force=True)
    stops = [dict(row) for row in db.execute("SELECT * FROM stops WHERE endpoint='*' AND reason=? ORDER BY provider", (failure["reason"],))]
    if not stops:
        raise ProviderError("STORAGE_RECOVERY_NO_MATCHING_STOP")
    try:
        db.execute("BEGIN IMMEDIATE")
        # Prove that even the larger provider's next reservation fits. This
        # also covers the small resolution record and SQLite transaction.
        check_space(db, 220_000_000, persist_stop=False)
        value = {"schema_version": "lqw-storage-stop-resolution-1", "id": identity,
            **identity_fields, "resolved_at": now(), "original_failure": dict(failure),
            "cleared_active_stops": stops, "next_request_headroom_bytes": 220_000_000,
            "request_history_reset": False}
        db.execute("INSERT INTO storage_stop_resolutions VALUES(?,?)", (identity, canonical(value).decode()))
        for stop in stops:
            db.execute("DELETE FROM stops WHERE provider=? AND endpoint=? AND reason=?", (stop["provider"], stop["endpoint"], stop["reason"]))
        db.commit()
        return value
    except BaseException:
        db.rollback()
        raise


def _valid_stage_plan(value):
    try:
        return (type(value) is dict and set(value) == {
            "schema_version", "created_at", "operation", "policy_sha256", "raw_copy_roots",
            "additional_raw_bytes", "peak_additional_disk_bytes", "categories", "evidence_refs"}
            and value["schema_version"] == "lqw-local-storage-stage-v1"
            and type(value["created_at"]) is str and bool(value["created_at"])
            and type(value["operation"]) is str and bool(value["operation"])
            and type(value["policy_sha256"]) is str and len(value["policy_sha256"]) == 64
            and all(c in "0123456789abcdef" for c in value["policy_sha256"])
            and type(value["additional_raw_bytes"]) is int and value["additional_raw_bytes"] >= 0
            and type(value["peak_additional_disk_bytes"]) is int
            and value["peak_additional_disk_bytes"] >= value["additional_raw_bytes"]
            and type(value["raw_copy_roots"]) is list and bool(value["raw_copy_roots"])
            and all(type(p) is str and Path(p).is_absolute() and str(Path(p)) == p and '..' not in Path(p).parts
                    for p in value["raw_copy_roots"])
            and len(set(value["raw_copy_roots"])) == len(value["raw_copy_roots"])
            and _valid_stage_refs(value["evidence_refs"])
            and type(value["categories"]) is dict
            and set(value["categories"]) == {"normalised_and_results", "temporary", "backup"}
            and all(type(c) is dict and set(c) == {"used_bytes", "additional_bytes", "cap_bytes"}
                    and all(type(n) is int and n >= 0 for n in c.values())
                    and c["used_bytes"] + c["additional_bytes"] <= c["cap_bytes"]
                    for c in value["categories"].values()))
    except (ValueError, TypeError, KeyError):
        return False


def _valid_stage_verification(plan, value):
    try:
        return (type(value) is dict and value.get("operation_finished") is True
            and value.get("raw_roots_reconciled") == plan["raw_copy_roots"]
            and _valid_stage_refs(value.get("evidence_refs"))
            and type(value.get("category_measurements")) is dict
            and set(value["category_measurements"]) == set(plan["categories"])
            and all(type(size) is int and 0 <= size <= plan["categories"][key]["cap_bytes"]
                    for key, size in value["category_measurements"].items()))
    except (ValueError, TypeError, KeyError):
        return False


def active_storage_stages(db):
    """An unfinished external copy survives process death; no timeout clears it."""
    stages = {}
    for identity, payload in db.execute("SELECT id,payload FROM storage_stages"):
        try:
            value = json.loads(payload)
            valid = (_valid_stage_plan(value) and canonical(value).decode() == payload
                     and digest(payload.encode()) == identity
                     and db.execute("SELECT 1 FROM storage_policy_history WHERE sha256=?", (value["policy_sha256"],)).fetchone() is not None)
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise ProviderError("STORAGE_STAGE_HISTORY_INVALID")
        stages[identity] = value
    for identity, sha, payload in db.execute("SELECT stage_id,sha256,payload FROM storage_stage_completions"):
        try:
            value = json.loads(payload)
            valid = (identity in stages and type(value) is dict
                     and set(value) == {"stage_id", "completed_at", "verification"}
                     and value["stage_id"] == identity and type(value["completed_at"]) is str and bool(value["completed_at"])
                     and _valid_stage_verification(stages[identity], value["verification"])
                     and canonical(value).decode() == payload and digest(payload.encode()) == sha)
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise ProviderError("STORAGE_STAGE_HISTORY_INVALID")
        del stages[identity]
    return stages


def begin_storage_stage(db, plan):
    """Persist the barrier before a separately running native copy may start."""
    if db.in_transaction:
        raise ProviderError("STORAGE_STAGE_REQUIRES_CLEAN_TRANSACTION")
    if not _valid_stage_plan(plan):
        raise ProviderError("STORAGE_STAGE_PLAN_INVALID")
    policy = current_storage_policy(db)
    if plan["policy_sha256"] != policy["sha256"]:
        raise ProviderError("STORAGE_STAGE_POLICY_MISMATCH")
    if any(Path(root).is_file() or Path(root).is_symlink() or str(Path(root).resolve()) != root
           for root in plan["raw_copy_roots"]):
        raise ProviderError("STORAGE_ROOT_NOT_CANONICAL_DIRECTORY")
    check_space(db, plan["additional_raw_bytes"], persist_stop=False)
    database = Path(db.execute("PRAGMA database_list").fetchone()[2])
    if shutil.disk_usage(database.parent).free - plan["peak_additional_disk_bytes"] < policy["minimum_free_disk_bytes"]:
        raise ProviderError("MINIMUM_DISK_HEADROOM_EXHAUSTED")
    payload = canonical(plan).decode()
    identity = digest(payload.encode())
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO storage_stages VALUES(?,?)", (identity, payload))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return identity


def _check_storage_evidence(root, refs):
    root = Path(root)
    if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
        raise ProviderError("STORAGE_STAGE_EVIDENCE_ROOT_INVALID")
    for ref in refs:
        relative = Path(ref["path"])
        if relative.is_absolute() or relative.as_posix() != ref["path"] or '..' in relative.parts:
            raise ProviderError("STORAGE_STAGE_EVIDENCE_PATH_INVALID")
        path = root / relative
        if (not path.is_relative_to(root) or not path.is_file() or path.is_symlink()
                or path.resolve() != path):
            raise ProviderError("STORAGE_STAGE_EVIDENCE_PATH_INVALID")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != ref["sha256"]:
                raise ProviderError("STORAGE_STAGE_EVIDENCE_CHANGED")


def complete_storage_stage(db, identity, verification, *, evidence_root=None):
    """Release only after the orchestration tool has reconciled every raw root.

    Every registered raw root is freshly reconciled here, including leftovers
    after failure. Task completion and category measurements are bound evidence;
    this administrative API never infers success from elapsed time.
    """
    if db.in_transaction:
        raise ProviderError("STORAGE_STAGE_REQUIRES_CLEAN_TRANSACTION")
    active = active_storage_stages(db)
    if set(active) != {identity}:
        raise ProviderError("STORAGE_STAGE_NOT_UNIQUE_ACTIVE")
    plan = active[identity]
    if not _valid_stage_verification(plan, verification):
        raise ProviderError("STORAGE_STAGE_COMPLETION_INVALID")
    refs = [*plan["evidence_refs"], *verification["evidence_refs"]]
    if evidence_root is not None:
        _check_storage_evidence(evidence_root, refs)
    database = Path(db.execute("PRAGMA database_list").fetchone()[2])
    for root in plan["raw_copy_roots"]:
        path = Path(root)
        if (path.is_file() or path.is_symlink() or path.resolve() != path
                or any(p.is_symlink() for p in path.rglob("*"))):
            raise ProviderError("STORAGE_STAGE_UNEXPECTED_SYMLINK")
        db.execute("INSERT OR IGNORE INTO storage_roots VALUES(?)", (root,))
    db.commit()
    register_storage(db, database.parent, plan["raw_copy_roots"][-1], force=True)
    check_space(db, 0, persist_stop=False, completing_stage=identity)
    payload = canonical({"stage_id": identity, "completed_at": now(), "verification": verification}).decode()
    try:
        db.execute("BEGIN IMMEDIATE")
        # Root reconciliation can be slow. Recheck original evidence and the
        # completion receipt after that work, immediately before committing.
        if evidence_root is not None:
            _check_storage_evidence(evidence_root, refs)
        db.execute("INSERT INTO storage_stage_completions VALUES(?,?,?)", (identity, digest(payload.encode()), payload))
        db.commit()
    except BaseException:
        db.rollback()
        raise


def check_space(db, additional, *, persist_stop=True, completing_stage=None):
    if type(additional) is not int or additional < 0:
        raise ProviderError("INVALID_STORAGE_RESERVATION")
    active = active_storage_stages(db)
    if active and (completing_stage is None or set(active) != {completing_stage} or additional != 0):
        raise ProviderError("LOCAL_STORAGE_STAGE_PENDING_RECONCILIATION")
    policy = current_storage_policy(db)
    used = db.execute("SELECT COALESCE(SUM(size),0) FROM artifacts").fetchone()[0]
    database = Path(db.execute("PRAGMA database_list").fetchone()[2])
    overhead = sum(p.stat().st_size for p in [database, *[Path(str(database) + suffix) for suffix in ("-journal", "-wal", "-shm")],
                                             database.parent / "budget.lock"] if p.is_file())
    free = shutil.disk_usage(database.parent).free
    def stop(reason):
        if not persist_stop:
            return
        for provider in CAPS:
            # A storage failure must not erase a prior authorization/rate stop.
            db.execute("INSERT OR IGNORE INTO stops VALUES(?, '*', ?)", (provider, reason))
        details = {"used_file_bytes": used, "database_overhead_bytes": overhead,
                   "additional_bytes": additional, "free_disk_bytes": free,
                   "raw_cap": policy["raw_storage_bytes"], "minimum_free_disk_bytes": policy["minimum_free_disk_bytes"]}
        db.execute("INSERT INTO storage_failures(at,reason,policy_sha256,details) VALUES(?,?,?,?)",
                   (now(), reason, policy["sha256"], canonical(details).decode()))
        db.commit()
    if used + overhead + additional > policy["raw_storage_bytes"]:
        stop('raw_storage_exhausted')
        raise ProviderError("RAW_STORAGE_BUDGET_EXHAUSTED")
    if free - additional < policy["minimum_free_disk_bytes"]:
        stop('disk_headroom_exhausted')
        raise ProviderError("MINIMUM_DISK_HEADROOM_EXHAUSTED")


def budget_atomic(db, path, raw):
    # Peak disk includes the temporary new copy until rename completes.
    check_space(db, len(raw))
    atomic(path, raw)
    db.execute("INSERT OR REPLACE INTO artifacts VALUES(?,?)", (str(path.resolve()), len(raw)))
    db.commit()


def finish(db, root, attempt, receipt, *, key, success):
    receipt["finished_at"] = now()
    relative = "receipts/" + str(attempt) + ".json"
    budget_atomic(db, root / relative, canonical(receipt))
    db.execute("UPDATE attempts SET status=?,receipt=? WHERE id=?", (receipt["status"], relative, attempt))
    if success:
        db.execute("INSERT OR REPLACE INTO cache VALUES(?,?)", (key, relative))
    db.commit()
    return relative


def validate_receipt(root, relative):
    if not relative.startswith("receipts/") or Path(relative).name != relative.removeprefix("receipts/"):
        raise ProviderError("RECEIPT_PATH")
    raw = (root / relative).read_bytes()
    receipt = json.loads(raw)
    if "body_path" in receipt:
        if receipt["body_path"] != "bodies/" + receipt["body_sha256"] + ".bin":
            raise ProviderError("BODY_PATH")
        body = (root / receipt["body_path"]).read_bytes()
        if digest(body) != receipt["body_sha256"] or len(body) != receipt["body_size"]:
            raise ProviderError("FROZEN_BODY_CORRUPT")
    return receipt


def persist_tushare(db, root, output_dir, key, receipt):
    """The latest pointer may change; each displaced response remains immutable."""
    output = Path(output_dir)
    saved = {**receipt, "id": digest(canonical(receipt))}
    raw = canonical(saved)
    path = output / (key + ".json")
    if "body_path" in receipt:
        body = (root / receipt["body_path"]).read_bytes()
        destination = output / receipt["body_path"]
        if not destination.exists() or destination.read_bytes() != body:
            budget_atomic(db, destination, body)
    if path.exists() and path.read_bytes() != raw:
        old_raw = path.read_bytes()
        old = json.loads(old_raw)
        if old.get("id") != digest(canonical({k: v for k, v in old.items() if k != "id"})) or old.get("call") != receipt["call"]:
            raise ProviderError("DISPLACED_RECEIPT_CORRUPT")
        history = output / "attempt-history" / key
        previous = history / (old["id"] + ".json")
        if previous.exists() and previous.read_bytes() != old_raw:
            raise ProviderError("IMMUTABLE_ATTEMPT_CHANGED")
        if not previous.exists():
            budget_atomic(db, previous, old_raw)
        entries = [{"path": p.name, "sha256": digest(p.read_bytes()),
                    "receipt_id": p.stem, "disposition": "superseded_by_explicit_counted_retry_not_used_for_coverage"}
                   for p in sorted(history.glob("*.json")) if p.name != "index.json"]
        budget_atomic(db, history / "index.json", canonical({"request_key": key,
            "current_receipt_id": saved["id"], "preserved_attempts": entries}))
    if not path.exists() or path.read_bytes() != raw:
        budget_atomic(db, path, raw)
    return saved


def request_tushare(token, request, output_dir, *, fields=None, root=None, transport=None, attempt_checkpoint=None, observation=None, cache_acceptable=None):
    """Exactly one transport attempt; all retries are explicit and counted."""
    if type(request) is not dict or set(request) != {"api", "params", "limit"}:
        raise ProviderError("REQUEST_CONTRACT_KEYS")
    if attempt_checkpoint is not None and (type(attempt_checkpoint) is not int or not 1 <= attempt_checkpoint <= CAPS["tushare"]):
        raise ProviderError("INVALID_REQUEST_CHECKPOINT")
    if cache_acceptable is not None and not callable(cache_acceptable):
        raise ProviderError("INVALID_CACHE_REQUIREMENT")
    prior_usage()
    field_contract = dict(API_FIELDS if fields is None else fields)
    api = request["api"]
    call = {**request, "fields": field_contract[api], "provider": "tushare", "programme_sha256": PROGRAMME}
    base_key = digest(canonical(call))
    if observation is not None:
        call['observation_version'] = observation
    key = digest(canonical(call))
    with ledger(root) as (db, root):
        if observation is not None:
            from .historical_update import bind_observation
            bind_observation(db, observation, 'tushare', base_key, key)
        register_storage(db, root, Path(output_dir))
        cached = db.execute("SELECT receipt FROM cache WHERE key=?", (key,)).fetchone()
        declined_attempt = None
        if cached:
            receipt = validate_receipt(root, cached[0])
            validate_tushare(receipt, root, call)
            if cache_acceptable is not None and not cache_acceptable(receipt):
                declined_attempt = receipt["attempt"]
                cached = None
        if not cached:
            if attempt_checkpoint is not None and db.execute("SELECT COUNT(*) FROM attempts WHERE provider='tushare'").fetchone()[0] >= attempt_checkpoint:
                raise ProviderError("DECLARED_REQUEST_CHECKPOINT")
            attempt = reserve(db, "tushare", api, key)
            receipt = {"call": call, "started_at": now(), "attempt": attempt, "status": "interrupted_or_failed"}
            if declined_attempt is not None:
                receipt["retry_of_incomplete_observation_attempt"] = declined_attempt
            def raw_sink(raw, meta):
                receipt.update(body_ref(db, root, raw), http=meta)
            try:
                actual_token = token() if callable(token) else token
                with TushareClient(actual_token, max_attempts=1, min_interval=1.25, field_contract=field_contract,
                                   raw_sink=raw_sink, transport=transport) as client:
                    result = client.request(api, request["params"], limit=request["limit"])
                receipt.update(result=result, status=result["status"])
                if result.get("http_status") in {401, 403, 429}:
                    db.execute("INSERT OR REPLACE INTO stops VALUES('tushare','*',?)", ("http_" + str(result["http_status"]),))
                if result["status"] in {"credential_invalid", "rate_limited", "permission_denied"}:
                    endpoint = api if result["status"] == "permission_denied" else "*"
                    db.execute("INSERT OR REPLACE INTO stops VALUES('tushare',?,?)", (endpoint, result["status"]))
            finally:
                finish(db, root, attempt, receipt, key=key, success=receipt.get("result", {}).get("accepted", False))
                persist_tushare(db, root, output_dir, key, receipt)
        return persist_tushare(db, root, output_dir, key, receipt)


def validate_tushare(receipt, root, call):
    if receipt.get("call") != call or not receipt.get("result", {}).get("accepted") or "body_path" not in receipt:
        raise ProviderError("TUSHARE_CACHE_CALL_MISMATCH")
    if receipt["body_path"] != "bodies/" + receipt.get("body_sha256", "") + ".bin":
        raise ProviderError("TUSHARE_BODY_PATH")
    raw = (root / receipt["body_path"]).read_bytes()
    if digest(raw) != receipt["body_sha256"] or len(raw) != receipt.get("body_size"):
        raise ProviderError("TUSHARE_BODY_HASH")
    value = json.loads(raw)
    data, result = value.get("data", {}), receipt["result"]
    if not isinstance(data, dict):
        raise ProviderError("TUSHARE_CACHE_BODY_SCHEMA")
    fields, items = data.get("fields"), data.get("items")
    expected = call["fields"].split(",")
    if (value.get("code") != 0 or not isinstance(fields, list) or len(fields) != len(set(fields))
            or set(fields) != set(expected) or not isinstance(items, list) or len(items) > call["limit"]
            or any(not isinstance(row, list) or len(row) != len(fields)
                   or any(isinstance(v, (dict, list)) for v in row) for row in items)):
        raise ProviderError("TUSHARE_CACHE_BODY_SCHEMA")
    rows = [dict(zip(fields, row)) for row in items]
    actual = {"rows": rows, "row_count": len(rows), "response_sha256": digest(raw),
              "at_limit": len(rows) >= call["limit"] or response_has_continuation(value), "status": "accepted" if rows else "accepted_empty",
              "request": {"api_name": call["api"], "params": call["params"], "limit": call["limit"], "fields": expected}}
    if any(result.get(key) != val for key, val in actual.items()) or receipt["status"] != actual["status"]:
        raise ProviderError("TUSHARE_CACHE_TABLE_MISMATCH")
    return True


def request_identity(request):
    parsed = urlsplit(request.url)
    normalized = urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                            urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True))), ""))
    body = request.body
    if body is None:
        body = b""
    if isinstance(body, str):
        body = body.encode()
    if not isinstance(body, bytes) or len(body) > 65536:
        raise ProviderError("UNREVIEWED_REQUEST_BODY")
    # These AKShare calls use public query parameters, with no account cookies.
    if request.method not in {"GET", "POST"} or parsed.hostname not in HOSTS or parsed.username or parsed.password:
        raise ProviderError("UNREVIEWED_HTTP_REQUEST")
    if request.method == "POST" and parsed.hostname not in {"www.bse.cn", "webapi.cninfo.com.cn"}:
        raise ProviderError("UNREVIEWED_HTTP_POST")
    return {"method": request.method, "url": normalized, "body_hex": body.hex()}


def collect_akshare(function, params, output_dir, *, root=None, observation=None):
    if function not in FUNCTIONS or type(params) is not dict:
        raise ProviderError("AKSHARE_FUNCTION_UNSUPPORTED")
    prior_usage()
    import akshare as ak
    import requests
    fn = getattr(ak, function)
    call = {"function": function, "params": params, "library": "akshare", "version": ak.__version__,
            "source_sha256": digest(inspect.getsource(fn).encode()), "programme_sha256": PROGRAMME}
    if observation is not None:
        call['observation_version'] = observation
    callkey = digest(canonical(call))
    output = Path(output_dir)
    with ledger(root) as (db, root):
        if observation is not None:
            from .historical_update import require_observation_call
            require_observation_call(db, observation, 'akshare', {'function': function, 'params': params})
        register_storage(db, root, output)
        path = output / (callkey + ".json")
        if path.is_file():
            value = json.loads(path.read_bytes())
            validate_akshare(value, output)
            if value.get("call") != call:
                raise ProviderError("AKSHARE_CACHE_CALL_MISMATCH")
            replay_akshare(value, output)
            from .historical_update import record_function_run
            record_function_run(db,observation,function,params,'success',receipt_id=value['id'])
            return value
        from .historical_update import prepare_function_observation, record_function_run
        allow_new_http=prepare_function_observation(db,observation,function,params)
        refs = []
        original = requests.Session.send
        def send(session, request, **kwargs):
            identity = request_identity(request)
            endpoint = urlsplit(request.url).hostname
            key = digest(canonical({"provider": "akshare", **identity}))
            if observation is not None:
                base_key = key
                key = digest(canonical({'base_request_key': key, 'observation_version': observation}))
                from .historical_update import bind_observation
                bind_observation(db, observation, 'akshare', base_key, key, http=True)
            cached = db.execute("SELECT receipt FROM cache WHERE key=?", (key,)).fetchone()
            if cached:
                relative = cached[0]
                receipt = validate_receipt(root, relative)
                if receipt.get("request") != identity or receipt.get("status") != "success":
                    raise ProviderError("AKSHARE_HTTP_CACHE_CALL_MISMATCH")
                response = requests.Response()
                response.status_code = receipt["http_status"]
                response._content = (root / receipt["body_path"]).read_bytes()
                response.headers.update(receipt["response_headers"])
                response.encoding = receipt["encoding"]
                response.url, response.request = request.url, request
            else:
                if not allow_new_http:
                    raise ProviderError('UNRESOLVED_FUNCTION_OBSERVATION_ONLY_CACHE_REPLAY')
                attempt = reserve(db, "akshare", endpoint, key)
                receipt = {"request": identity, "function": function, "attempt": attempt,
                           "started_at": now(), "status": "interrupted_or_failed"}
                try:
                    for adapter in session.adapters.values():
                        adapter.max_retries = requests.adapters.Retry(total=0)
                    kwargs.update(timeout=20, allow_redirects=False, stream=True)
                    response = original(session, request, **kwargs)
                    chunks, size = [], 0
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > 50_000_000:
                            response.close()
                            raise ProviderError("RESPONSE_TOO_LARGE")
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    response._content, response._content_consumed = body, True
                    receipt.update(body_ref(db, root, body), http_status=response.status_code,
                                   response_headers={k: v for k, v in response.headers.items() if k.lower() in {"content-type", "content-encoding"}},
                                   encoding=response.encoding)
                    if response.status_code in {401, 403, 429}:
                        db.execute("INSERT OR REPLACE INTO stops VALUES('akshare',?,?)",
                                   ("*" if response.status_code == 429 else endpoint, "http_" + str(response.status_code)))
                        db.commit()
                        raise ProviderError("RATE_OR_PERMISSION_DENIED")
                    if response.is_redirect:
                        raise ProviderError("REDIRECT_REQUIRES_REVIEW")
                    response.raise_for_status()
                    receipt["status"] = "success"
                except Exception as exc:
                    receipt.update(status="failed", error=str(exc) if isinstance(exc, ProviderError) else type(exc).__name__)
                    raise
                finally:
                    relative = finish(db, root, attempt, receipt, key=key, success=receipt["status"] == "success")
                    budget_atomic(db, output / relative, canonical(receipt))
                    if "body_path" in receipt:
                        budget_atomic(db, output / receipt["body_path"], (root / receipt["body_path"]).read_bytes())
                    refs.append({"receipt": relative, "sha256": digest(canonical(receipt))})
            if cached:
                budget_atomic(db, output / relative, canonical(receipt))
                budget_atomic(db, output / receipt["body_path"], (root / receipt["body_path"]).read_bytes())
                refs.append({"receipt": relative, "sha256": digest(canonical(receipt))})
            return response
        result = {"call": call, "started_at": now()}
        try:
            requests.Session.send = send
            if hasattr(fn, "cache_clear"):
                fn.cache_clear()
            frame = fn(**params)
            rows = json.loads(frame.to_json(orient="records", date_format="iso", force_ascii=False))
            if not refs:
                raise ProviderError("AKSHARE_OUTPUT_WITHOUT_FROZEN_SOURCE")
            result.update(status="success", rows=rows, columns=list(frame.columns), rows_sha256=digest(canonical(rows)))
        except Exception as exc:
            result.update(status="failed", error=str(exc) if isinstance(exc, ProviderError) else type(exc).__name__)
        finally:
            requests.Session.send = original
        result.update(finished_at=now(), http_receipts=refs)
        result["id"] = digest(canonical(result))
        budget_atomic(db, output / (result["id"] + ".receipt.json"), canonical(result))
        if result["status"] == "success":
            budget_atomic(db, path, canonical(result))
        record_function_run(db,observation,function,params,result['status'],receipt_id=result['id'])
        return result


def validate_akshare(value, root):
    root = Path(root)
    if digest(canonical({k: v for k, v in value.items() if k != "id"})) != value.get("id"):
        raise ProviderError("AKSHARE_RESULT_HASH")
    if value.get("status") == "success" and digest(canonical(value.get("rows"))) != value.get("rows_sha256"):
        raise ProviderError("AKSHARE_ROWS_HASH")
    for ref in value["http_receipts"]:
        receipt = validate_receipt(root, ref["receipt"])
        if digest(canonical(receipt)) != ref["sha256"]:
            raise ProviderError("AKSHARE_RECEIPT_HASH")
    return value


def replay_akshare(value, root):
    import akshare as ak
    import requests
    root = Path(root)
    validate_akshare(value, root)
    if not value.get("http_receipts"):
        raise ProviderError("AKSHARE_OUTPUT_WITHOUT_FROZEN_SOURCE")
    call = value["call"]
    if call["function"] not in FUNCTIONS or call["version"] != ak.__version__:
        raise ProviderError("AKSHARE_REPLAY_LIBRARY")
    fn = getattr(ak, call["function"])
    if digest(inspect.getsource(fn).encode()) != call["source_sha256"]:
        raise ProviderError("AKSHARE_REPLAY_SOURCE")
    receipts = [validate_receipt(root, ref["receipt"]) for ref in value["http_receipts"]]
    used = set()
    original = requests.Session.send
    def send(session, request, **kwargs):
        identity = request_identity(request)
        matches = [i for i, r in enumerate(receipts) if r["request"] == identity and r["status"] == "success"]
        if not matches:
            raise ProviderError("FROZEN_REPLAY_NETWORK_FORBIDDEN")
        # Repeated identical requests must return the same frozen body.
        if len({receipts[i]["body_sha256"] for i in matches}) != 1:
            raise ProviderError("FROZEN_REPLAY_AMBIGUOUS")
        used.update(matches)
        receipt = receipts[matches[0]]
        response = requests.Response()
        response.status_code, response.url, response.request = receipt["http_status"], request.url, request
        response._content = (root / receipt["body_path"]).read_bytes()
        response.headers.update(receipt["response_headers"])
        response.encoding = receipt["encoding"]
        return response
    try:
        requests.Session.send = send
        if hasattr(fn, "cache_clear"):
            fn.cache_clear()
        frame = fn(**call["params"])
        rows = json.loads(frame.to_json(orient="records", date_format="iso", force_ascii=False))
        if used != set(range(len(receipts))) or rows != value["rows"] or list(frame.columns) != value["columns"]:
            raise ProviderError("FROZEN_REPLAY_TABLE_MISMATCH")
    finally:
        requests.Session.send = original
    return True
