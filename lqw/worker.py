"""One durable queue owner, isolated task children and atomic result publication.

Task processes inherit the worker's flock descriptor. If the worker dies, its
unfinished child still owns that lock: a replacement cannot replay its work.
Python strategies are trusted local code; process isolation is not a sandbox.
"""
from __future__ import annotations

from copy import deepcopy
from . import _filelock as fcntl
import math
import os
from pathlib import Path
import signal
import sqlite3
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

from .build_info import build_identity
from .contracts import ResearchBlocked
from .data import DataError, TushareClient, make_demo_snapshot, read_snapshot, open_snapshot
from .detail_store import DetailSink, DetailReader, DetailError
from .evidence import EvidenceError, require_snapshot_review
from .engine import run_backtest
from .errors import public_blocked
from .macro_overlay import run_macro_comparison
from .migration import MigrationError, export_workspace, import_workspace
from .research import compare_returns
from .security import CredentialError, Keychain
from .store import Store, StoreError, canonical, digest, utcnow
from .ai_budget import AIError
from .timing import continuous_seconds


class WorkerBusy(RuntimeError):
    pass


class WorkerShutdown(BaseException):
    pass


def entry_command(*args):
    """Frozen executables have explicit modes; never invoke them with -m/-c."""
    from .runtime_command import command
    return command(*args)


class WorkerLock:
    def __init__(self, store):
        self.path = store.root / ".worker.lock"
        self.fd = None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.fd)
            self.fd = None
            raise WorkerBusy("此工作区已有任务进程，不能重复启动。") from None
        return self.fd

    def __exit__(self, *_):
        # Explicit LOCK_UN would release the child's inherited lock as well.
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def _validate_inherited_lock(store, fd):
    try:
        actual, expected = os.fstat(fd), os.stat(store.root / ".worker.lock", follow_symlinks=False)
        if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
            raise WorkerBusy("任务没有有效的工作区锁。")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, TypeError):
        raise WorkerBusy("任务没有有效的工作区锁。") from None


def _document(store, identity, kind):
    value = store.get_document(identity)
    if value["kind"] != kind:
        raise ResearchBlocked("reference_kind", "所引用的版本类型不正确。")
    return value


def _inputs(store, payload, *, purpose=None):
    strategy = _document(store, payload["strategy_id"], "strategy")
    _document(store, payload["snapshot_id"], "snapshot")
    snapshot = open_snapshot(store.root / "snapshots", payload["snapshot_id"])
    require_snapshot_review(store, snapshot, purpose=purpose)
    spec = deepcopy(strategy["spec"])
    if "strategy" not in spec:
        spec = {"strategy": spec}
    parameters = payload.get("parameters", {})
    if not isinstance(parameters, dict) or set(parameters) - {
        "initial_cash", "commission_rate", "minimum_commission", "slippage_bps", "max_participation", "start_date", "end_date", "decision_time", "corporate_action_policy", "cash_payment_timing"
    }:
        raise ResearchBlocked("execution_parameters", "账户参数包含未支持的字段。")
    spec.update(parameters)
    return strategy, snapshot, spec


def _detail_sink(store, snapshot, task_id=None):
    # Keep the small built-in synthetic fixture exactly reproducible for AI's
    # privacy check. Larger runs stream all bulky account details to disk.
    rows = snapshot.verify()["rows"]["bars"]
    multiyear = snapshot.metadata.get('daily_research', {}).get('schema_version') == 'lqw-multiyear-research-contract-v1'
    # Derived years and scenarios multiply output even for one security.
    return DetailSink(store.root / "research-details", owner_id=task_id) if multiyear or rows > 10_000 else None


def _cleanup_task_details(store, task_id=None):
    """Only called while holding the worker lock, after the owner child exits."""
    root = store.root / "research-details"
    if not root.exists() or root.is_symlink():
        return
    for path in root.iterdir():
        match = re.fullmatch(r"\.staging-(task-[0-9a-f]{32})-[0-9a-f]{32}", path.name)
        if not match or (task_id is not None and match[1] != task_id) or path.is_symlink() or not path.is_dir():
            continue
        try:
            task = store.task(match[1])
        except KeyError:
            continue
        if task["status"] in {"succeeded", "cancelled", "interrupted", "failed", "blocked"}:
            shutil.rmtree(path)


def _publish_details(store, value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "detail_refs":
                published = store.publish_detail_files(child["detail_id"])
                if any(published.get(field) != expected for field, expected in child.items()):
                    raise StoreError("研究结果与明细文件引用不一致。")
            elif isinstance(child, (dict, list)):
                _publish_details(store, child)
    elif isinstance(value, list):
        for child in value:
            if isinstance(child, (dict, list)):
                _publish_details(store, child)


def _run_record(store, task, output, inputs, *, status="succeeded", message=None):
    _publish_details(store, output)
    identity = "run-" + task["id"]
    record = {"task_id": task["id"], "run_kind": task["kind"], **inputs,
              "result": output, "evidence": output.get("evidence", inputs.get("evidence")),
              "provenance": build_identity()}
    message = message or ("研究受阻；原因已保留。" if status == "blocked" else "执行完成")
    store.publish_result(task["id"], {"id": identity}, kind="run", payload=record,
                         document_id=identity, status=status, message=message)


def _difference_paths(expected, actual, *, limit=50):
    """Count exact structural/value differences; never include raw values."""
    count, paths = 0, []
    def record(path):
        nonlocal count
        count += 1
        if len(paths) < limit:
            paths.append(path)
    def descend(left, right, path):
        if type(left) is not type(right):
            record(path)
        elif isinstance(left, dict):
            for key in sorted(set(left) | set(right)):
                pointer = path + "/" + str(key).replace("~", "~0").replace("/", "~1")
                if key not in left or key not in right:
                    record(pointer)
                else:
                    descend(left[key], right[key], pointer)
        elif isinstance(left, list):
            if len(left) != len(right):
                record(path + "/length")
            for index, (a, b) in enumerate(zip(left, right)):
                descend(a, b, path + "/" + str(index))
        elif canonical(left) != canonical(right):
            record(path)
    descend(expected, actual, "")
    return {"difference_count": count, "difference_paths": paths, "paths_truncated": count > len(paths)}


def _replay(store, task):
    original = _document(store, task["payload"]["run_id"], "run")
    expected = original.get("result", {})
    if original.get("run_kind") != "backtest" or expected.get("status") != "completed":
        raise ResearchBlocked("REPLAY_ACCOUNT_REQUIRED", "仅已完成的独立账户运行可以按原输入复算。")
    current, previous = build_identity(), original.get("provenance", {})
    if previous.get("source_sha256") != current["source_sha256"]:
        raise ResearchBlocked("REPLAY_CODE_MISMATCH", "当前程序源码身份与原运行不同，未执行或冒称精确复算。")
    if any(previous.get(key) != current.get(key) for key in ("python", "sqlite", "architecture")):
        raise ResearchBlocked("REPLAY_RUNTIME_MISMATCH", "当前运行库身份与原运行不同，不能声称同环境精确复算。")
    _document(store, original["strategy_id"], "strategy")
    _document(store, original["snapshot_id"], "snapshot")
    snapshot = open_snapshot(store.root / "snapshots", original["snapshot_id"])
    require_snapshot_review(store, snapshot, purpose="replay")
    manifest = expected.get("manifest", {})
    spec = manifest.get("spec")
    if not isinstance(spec, dict) or digest(spec) != manifest.get("spec_hash") or snapshot.input_hash != manifest.get("snapshot_hash"):
        raise ResearchBlocked("REPLAY_INPUT_MISMATCH", "原运行的冻结规格或快照哈希无法核对，未执行复算。")
    # No credential or data client is used. The engine sees the exact original
    # manifest specification, never current settings or newly edited defaults.
    sink = DetailSink(store.root / "research-details", owner_id=task["id"]) if manifest.get("detail_mode") == "artifact" else None
    if sink is not None:
        _publish_details(store, expected)
    actual = run_backtest(deepcopy(spec), snapshot, detail_sink=sink)
    _publish_details(store, actual)
    expected_sha, actual_sha = digest(expected), digest(actual)
    differences = _difference_paths(expected, actual)
    matches = expected_sha == actual_sha
    output = {"status": "completed" if matches else "mismatch", "evidence": expected.get("evidence"),
              "exact_match": matches, "comparison": "exact_json_types_structure_and_values_no_tolerance",
              "expected_result_sha256": expected_sha, "actual_result_sha256": actual_sha,
              "source_identity_matches": True, "runtime_identity_matches": True,
              "frozen_local_inputs": True, "workbench_data_fetch_performed": False, **differences,
              "message": "原冻结输入离线复算逐字段完全一致。" if matches else "离线复算与原结果不一致，差异已保留；未放宽金额、数量或决策比较。"}
    if spec.get("strategy", {}).get("kind") == "python":
        output["warning"] = "Python 策略为受信任的本地代码；复算不替它补取外部数据，外部依赖可能导致失败或结果不同。"
    _run_record(store, task, output, {"original_run_id": original["id"], "strategy_id": original["strategy_id"],
                "snapshot_id": original["snapshot_id"]}, status="succeeded" if matches else "failed", message=output["message"])


def _research(store, task):
    payload = task["payload"]
    ids = payload.get("candidate_run_ids")
    settings = store.meta("settings")
    if not isinstance(ids, list) or not 1 <= len(ids) <= min(10, settings["max_candidates"]) or len(ids) != len(set(ids)) or payload.get("baseline_run_id") in ids:
        raise ResearchBlocked("candidate_family", "候选家族为空、重复或超出每日上限。")
    baseline = _document(store, payload["baseline_run_id"], "run")
    candidates = {identity: _document(store, identity, "run") for identity in ids}
    runs = [baseline, *candidates.values()]
    if any(run.get("run_kind") != "backtest" for run in runs):
        raise ResearchBlocked("account_run_required", "统计检验必须引用独立账户回测。")
    if len({run.get("snapshot_id") for run in runs}) != 1:
        raise ResearchBlocked("common_snapshot", "基线和候选必须使用同一个冻结快照。")
    snapshot = open_snapshot(store.root / "snapshots", baseline["snapshot_id"])
    require_snapshot_review(store, snapshot, purpose="research")
    protocol = deepcopy(payload.get("protocol", {}))
    if protocol.get("candidate_family") != ids:
        raise ResearchBlocked("candidate_family", "协议必须预先冻结本次完整候选家族。")
    protocol["accounting_validated"] = all(
        run.get("result", {}).get("status") == "completed" and run["result"].get("accounting_validated") is True
        for run in runs)
    evidence_set = {run.get("result", {}).get("evidence") for run in runs}
    if len(evidence_set) != 1 or not evidence_set <= {"verified", "synthetic"}:
        raise ResearchBlocked("common_evidence", "证据等级不一致或尚未验收。")
    evidence = next(iter(evidence_set))
    output = compare_returns(protocol, baseline["result"]["equity_curve"],
                             {identity: run["result"]["equity_curve"] for identity, run in candidates.items()})
    output["evidence"] = evidence
    output["real_market_conclusion_available"] = evidence == "verified" and output.get("status") == "completed"
    if evidence == "synthetic":
        output.setdefault("warnings", []).append("合成数据统计仅用于验证计算流程，不能形成真实市场结论。")
    _run_record(store, task, output, {"baseline_run_id": baseline["id"], "candidate_run_ids": ids, "protocol": protocol},
                status="blocked" if output.get("status") == "blocked" else "succeeded")


def _dispatch(store, task):
    kind, payload = task["kind"], task["payload"]
    if kind in {"v04_update", "v04_daily", "v04_execute"}:
        from .v04_scheduler import guard_scheduled_task
        guard_scheduled_task(store, task)
    from .historical_access import guard_task
    guard_task(store,kind,payload)
    if kind == "tushare_pull":
        from .tushare_pull import run_task
        run_task(store, task)
    elif kind == "v04_research":
        from .v04_service import research_task
        research_task(store, task)
    elif kind == "v04_update":
        from .v04_ingestion import run_update
        output=run_update(store,payload["config_id"],payload["date"],purpose=payload.get("purpose","signal"),
            task_id=task["id"],cancelled=lambda:store.task(task["id"])["cancel_requested"])
        terminal="cancelled" if output["status"]=="cancelled" else "blocked" if output["status"]=="blocked" else "succeeded"
        store.publish_result(task["id"],{"id":output["id"],"dataset_id":output.get("dataset_id"),"status":output["status"],
            "formal_signal_eligible":output.get("formal_signal_eligible",False)},status=terminal,
            message="原始响应、资料版本和用途缺口已保存；正式资格须按实际取得和校验时间判断。")
    elif kind == "v04_daily":
        from .v04_service import daily
        output = daily(store, payload)
        store.publish_result(task["id"], {"id": output["id"], "status": output["status"]}, message="每日计算与正式发布状态已分别保存")
    elif kind == "v04_execute":
        from .v04_service import execute_day, load_dataset
        output = execute_day(store, load_dataset(store, payload["dataset_id"]), payload["account_id"], payload["date"], event_id="v04-execute:"+digest({k:v for k,v in payload.items() if k not in {"technical_retry_of", "root_task_id"}}))
        identity = "v04-opening-"+digest([payload["account_id"], payload["date"], payload["dataset_id"]])
        store.publish_result(task["id"], {"id": identity, "status": output["status"]}, kind="v04_opening", payload=output, document_id=identity, message="模拟开盘结果和账户流水已保存")
    elif kind == "demo":
        snapshot = store.publish_snapshot(make_demo_snapshot())
        weights = {"DEMO_SH": "0.34", "DEMO_SZ": "0.33", "DEMO_BJ": "0.33"}
        strategies = []
        for strategy_kind, name in (("buy_hold", "合成演示 · 持有基线"), ("moving_average", "合成演示 · 20 日均线")):
            strategy = {"kind": strategy_kind, "weights": weights}
            if strategy_kind == "moving_average":
                strategy["lookback"] = 20
            strategies.append(store.add_document("strategy", {"name": name, "description": "仅演示软件流程，不构成市场研究证据。",
                "spec": {"strategy": strategy, "initial_cash": "1000000", "slippage_bps": "10"}})["id"])
        store.publish_result(task["id"], {"snapshot_id": snapshot["id"], "strategy_ids": strategies, "evidence": "synthetic"})
    elif kind in {"backtest", "macro_compare"}:
        _, snapshot, spec = _inputs(store, payload, purpose=kind)
        inputs = {"strategy_id": payload["strategy_id"], "snapshot_id": payload["snapshot_id"], "parameters": payload.get("parameters", {})}
        if kind == "macro_compare":
            macro = _document(store, payload["macro_id"], "macro")
            # Document identity wraps the macro's content identity; validation
            # recomputes the macro hash from content, excluding storage metadata.
            macro_content = {key: value for key, value in macro.items() if key not in {"id", "kind", "created_at"}}
            use_details = snapshot.verify()["rows"]["bars"] > 10_000
            output = run_macro_comparison(spec, snapshot, macro_content, payload["policy"],
                detail_sink_factory=(lambda _: DetailSink(store.root / "research-details", owner_id=task["id"])) if use_details else None)
            inputs.update(macro_version_id=macro["id"], policy=payload["policy"])
        else:
            output = run_backtest(spec, snapshot, detail_sink=_detail_sink(store, snapshot, task["id"]))
        _run_record(store, task, output, inputs)
    elif kind == "research":
        _research(store, task)
    elif kind in {"rolling", "labels"}:
        _document(store, payload["snapshot_id"], "snapshot")
        snapshot = open_snapshot(store.root / "snapshots", payload["snapshot_id"])
        require_snapshot_review(store, snapshot)
        if kind == "rolling":
            from .rolling_pipeline import run_rolling_research
            def preserve_attempt(attempt):
                _publish_details(store, attempt)
                store.add_document("rolling_trial", {"task_id": task["id"],
                    "snapshot_id": payload["snapshot_id"], "protocol_sha256": attempt["protocol_sha256"],
                    "submitted_protocol_sha256": digest(payload["protocol"]),
                    "provenance": build_identity(), "attempt": attempt},
                    f"trial-{task['id']}-{attempt['attempt_index']}-{attempt['status']}")
            output = run_rolling_research(payload["protocol"], snapshot,
                cancelled=lambda: store.task(task["id"])["cancel_requested"], on_attempt=preserve_attempt,
                detail_sink_factory=lambda _: DetailSink(store.root / "research-details", owner_id=task["id"]))
            inputs = {"snapshot_id": payload["snapshot_id"], "protocol": payload["protocol"]}
        else:
            from .labels import build_label_report, LabelError
            parameters = {key: payload[key] for key in ("as_of", "anchor_start", "anchor_end", "horizons", "decision_time") if key in payload}
            try:
                output = build_label_report(snapshot, **parameters,
                    cancelled=lambda: store.task(task["id"])["cancel_requested"],
                    detail_sink=_detail_sink(store, snapshot, task["id"]))
            except LabelError as exc:
                output = {"status": "blocked", "evidence": snapshot.metadata["evidence"], "reason": "LABEL_INPUT_BLOCKED", "message": str(exc)}
            inputs = {"snapshot_id": payload["snapshot_id"], "parameters": parameters}
        _run_record(store, task, output, inputs, status="blocked" if output.get("status") == "blocked" else "succeeded")
    elif kind == "replay":
        _replay(store, task)
    elif kind in {"probe", "data_sample"}:
        # No cached token: reconfiguration takes effect on the next task.
        with TushareClient(Keychain(store).get()) as client:
            output = client.probe() if kind == "probe" else client.representative_sample()
        identity = kind + "-" + task["id"]
        published = store.publish_result(task["id"], {"id": identity, **output}, kind="capability" if kind == "probe" else "data_sample",
            payload=output, document_id=identity)
        if published and store.task(task["id"])["status"] == "succeeded" and kind == "probe":
            store.set_meta("last_probe", output)
    elif kind == "data_collect":
        from .ingestion import collect_raw, seal_checkpoint
        if payload.get("offline_seal") is True:
            output = seal_checkpoint(store, payload["job_id"])
        else:
            with TushareClient(Keychain(store).get(), max_attempts=1) as client:
                output = collect_raw(store, payload.get("config"), client=client,
                    job_id=payload.get("job_id"), max_requests=payload.get("max_requests", 100),
                    retry_failed=payload.get("retry_failed", False),
                    cancel=lambda: store.task(task["id"])["cancel_requested"])
        if output.get("manifest_id"):
            published = store.publish_collection(output["manifest_id"])
            output["collection_id"] = published["id"]
        terminal = "blocked" if output.get("status") in {"blocked", "failed"} else "succeeded"
        store.publish_result(task["id"], output, status=terminal,
            message="采集检查点已离线封存，未联网或读取凭据。" if payload.get("offline_seal") else "本批原始采集结束；请核对进度和缺口，尚未成为已验收研究快照。")
    elif kind == "export":
        store.publish_result(task["id"], export_workspace(store))
    elif kind == "import":
        store.publish_result(task["id"], import_workspace(payload["path"], store.root.parent))
    elif kind == "daily":
        from .scheduler import execute_daily
        output = execute_daily(store, payload, task_id=task["id"])
        store.publish_result(task["id"], output, status=output["task_status"], message=output["message"])
    elif kind in {"ai", "ai_credential"}:
        from .ai_workflow import execute_ai
        execute_ai(store, task)
    elif kind == "evidence_import":
        from .evidence import import_pack
        output = import_pack(store, payload["path"], cancelled=lambda: store.task(task["id"])["cancel_requested"])
        store.publish_result(task["id"], output)
    elif kind == 'historical_data_import':
        from .historical_data import import_version
        output=import_version(store,payload['path'],cancelled=lambda:store.task(task['id'])['cancel_requested'])
        store.publish_result(task['id'],{'id':output['id'],'version_id':output['version_id'],
            'account_qualified':False},message='历史范围和分项资料资格已导入；尚未授予账户资格。')
    elif kind == 'historical_data_assessment':
        from .historical_data import assess
        document=store.get_document(payload['version_id'])
        if document['kind'] != 'historical_data':
            raise ResearchBlocked('historical_version_kind','所选记录不是历史资料版本。')
        output=assess(store.root/document['path'],payload['security_ids'],payload['start'],payload['end'],
            purpose=payload.get('purpose','data_inspection'))
        if output['data_version_id'] != document['version_id']:
            raise ResearchBlocked('historical_version_changed','登记的资料版本与实际读取版本不同。')
        saved=store.add_document('historical_assessment',output)
        store.publish_result(task['id'],{'id':saved['id'],'status':output['status'],
            'data_version_id':output['data_version_id'],'category_records':len(output['categories']),
            'data_input_ready':output['data_input_ready'],'account_qualified':False},
            status='succeeded' if output['status']=='ready_for_data_inspection' else 'blocked',
            message='已从冻结范围重算指定证券与日期的分项资格；账户资格仍未授予。')
    elif kind == "daily_research":
        if "collection_id" in payload:
            from .daily_research import import_and_normalize
            output = import_and_normalize(store, payload["collection_id"], payload["path"])
        else:
            from .multiyear_inputs import import_and_normalize
            output = import_and_normalize(store, payload["path"])
        blocked=output.get('status') in {'blocked','data_ready_account_blocked'}
        store.publish_result(task["id"], output,status='blocked' if blocked else 'succeeded',
            message=('资料已具备，账户仍须单独验收。' if output.get('data_input_ready') else '完整输入已读取，仍有资料缺口；阻断原因已保存。')
            if blocked else "日频研究资料核对通过；历史证据未知项和成交假设已分别保存。")
    elif kind == "normalize":
        from .normalization import normalize_collections
        from .evidence import publish_normalization
        output = normalize_collections(store, payload["collection_ids"], evidence_pack_id=payload.get("evidence_pack_id"),
            max_rows=payload.get("max_rows", 5_000_000), cancel=lambda: store.task(task["id"])["cancel_requested"])
        with store.freeze():
            current = store.task(task["id"])
            if current["cancel_requested"] or output["status"] == "cancelled":
                store.publish_result(task["id"], None, status="cancelled")
            else:
                document = publish_normalization(store, output)
                store.publish_result(task["id"], {"id": document["id"], "status": document["status"],
                    "snapshot_id": document["snapshot_id"]}, status="succeeded" if document["status"] == "completed" else "blocked",
                    message="资料整理及核验通过，已发布新研究数据。" if document["status"] == "completed" else "资料整理完成，但存在核验缺口；没有发布可回测快照。")
    else:
        raise ResearchBlocked("task_kind", "任务类型不受支持。")


def execute_task(store: Store, task_id, *, lock_fd=None, deadline=None):
    if lock_fd is None:
        with WorkerLock(store) as fd:
            return execute_task(store, task_id, lock_fd=fd, deadline=deadline)
    _validate_inherited_lock(store, lock_fd)
    task = store.task(task_id)
    if task["status"] != "running":
        return 0
    if task["cancel_requested"]:
        store.publish_result(task_id, None, status="cancelled")
        return 0
    now = continuous_seconds()
    if deadline is None:
        deadline = now + _timeout(store)
    if type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline <= 0 or deadline > now + 3602:
        raise WorkerBusy("任务没有有效的本机执行截止时间。")
    store._execution_deadlines[task_id] = deadline
    if now >= deadline:
        try:
            store.publish_result(task_id, None, status="interrupted")
        finally:
            store._execution_deadlines.pop(task_id, None)
        return 0
    # A killed supervisor cannot enforce its wall-clock timeout. The isolated
    # child therefore has an OS alarm too; no Python callback is required for
    # the default action. Recovery preserves its record as interrupted.
    armed = "--task" in sys.argv and os.getpgrp() == os.getpid()
    if armed:
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline - now) + 2)
    try:
        _dispatch(store, task)
    except AIError as exc:
        store.publish_result(task_id, None, status="blocked", message="AI 操作受阻；其他本机功能继续可用。",
                             error={"code": exc.code, "message": str(exc)})
    except EvidenceError as exc:
        store.publish_result(task_id, None, status="blocked", message="资料来源或本机审查未通过。",
                             error={"code": "EVIDENCE_REVIEW_REQUIRED", "message": str(exc)})
    except (ResearchBlocked, CredentialError) as exc:
        store.publish_result(task_id, None, status="blocked", message="任务受阻，未生成成功结果。",
                             error=public_blocked(exc))
    except (DataError, MigrationError, StoreError, KeyError, ValueError, TypeError, OSError):
        # Never echo arbitrary exceptions: provider data, paths, Python strategy
        # output and credentials may be present in their text.
        store.publish_result(task_id, None, status="failed", message="任务输入、文件或数据校验失败。",
                             error={"code": "TASK_VALIDATION_FAILED", "message": "输入版本、文件完整性或数据格式未通过校验，请检查引用和数据质量。"})
    except Exception:
        store.publish_result(task_id, None, status="failed", message="任务执行失败；未发布未完成结果。",
                             error={"code": "TASK_EXECUTION_FAILED", "message": "执行未完成，请检查策略代码或重新运行。原始异常未写入日志。"})
    finally:
        if armed:
            signal.setitimer(signal.ITIMER_REAL, 0)
        store._execution_deadlines.pop(task_id, None)
    return 0


def _stop_child(child):
    if child.poll() is not None:
        return
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=5)


def _resume_v04_time_slice(store, task):
    """Continue only when this bounded process committed new business dates."""
    if task["kind"] != "v04_research" or task["payload"].get("type") not in {"factor", "backtest", "compare"}:
        return None
    current = store.task(task["id"])
    if current["cancel_requested"] or current["status"] != "interrupted" or (current.get("error") or {}).get("code") != "TASK_TIMEOUT":
        return None
    root = task["payload"].get("root_task_id", task["id"])
    with store.connect() as db:
        factor_count = db.execute("SELECT COUNT(*) FROM documents WHERE kind='v04_factor_step' AND json_extract(payload,'$.signature.checkpoint_id')=?", (root,)).fetchone()[0]
        backtest_count = db.execute("""SELECT COUNT(*) FROM documents step JOIN documents session
            ON json_extract(step.payload,'$.session_id')=session.id
            WHERE step.kind IN ('v04_backtest_step','v04_backtest_report_step') AND session.kind='v04_backtest_session'
            AND (json_extract(session.payload,'$.account_id')=? OR json_extract(session.payload,'$.account_id') LIKE ?)""",
            ("v04-research-"+root, "v04-compare-"+root+"-%")).fetchone()[0]
        layer_count = db.execute("""SELECT COUNT(*) FROM documents step JOIN documents session
            ON json_extract(step.payload,'$.signature.checkpoint_id')=session.id
            WHERE step.kind='v04_layer_step' AND session.kind='v04_backtest_session'
            AND (json_extract(session.payload,'$.account_id')=? OR json_extract(session.payload,'$.account_id') LIKE ?)""",
            ("v04-research-"+root, "v04-compare-"+root+"-%")).fetchone()[0]
    count = factor_count + backtest_count + layer_count
    previous = 0
    parent = task["payload"].get("technical_retry_of")
    if parent:
        try:
            previous = store.get_document("v04-time-slice-" + digest(parent))["completed_dates"]
        except KeyError:
            pass
    if count <= previous:
        return None  # no automatic infinite loop around a stuck date
    store.add_document("v04_time_slice", {"task_id": task["id"], "root_task_id": root,
        "completed_dates": count, "prior_completed_dates": previous, "reason": "bounded_process_timeout_with_durable_progress"},
        "v04-time-slice-" + digest(task["id"]))
    resumed = {**task["payload"], "technical_retry_of": task["id"], "root_task_id": root}
    return store.enqueue("v04_research", resumed, "v04-time-slice-resume-"+digest(task["id"]))


def _try_heartbeat(store, identity):
    """A busy business writer may postpone status, never the supervisor deadline."""
    try:
        db = sqlite3.connect(store.path, timeout=0)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            with db:
                now = utcnow()
                db.execute("UPDATE tasks SET heartbeat=?,updated_at=? WHERE id=? AND status='running'", (now, now, identity))
        finally:
            db.close()
    except sqlite3.OperationalError as error:
        code = getattr(error, "sqlite_errorcode", None)
        if type(code) is not int or code & 255 != sqlite3.SQLITE_BUSY:
            raise
        return False
    return True


def _monitor(store, task, child, *, timeout, poll_seconds=0.5, deadline=None):
    deadline = continuous_seconds() + timeout if deadline is None else deadline
    while child.poll() is None:
        current = store.task(task["id"])
        if current["cancel_requested"]:
            _stop_child(child)
            store.publish_result(task["id"], None, status="cancelled", message="任务已取消。")
            return
        if task["kind"] in {"v04_research", "backtest", "macro_compare", "research", "rolling"}:
            with store.connect() as db:
                urgent = db.execute("SELECT id FROM tasks WHERE kind IN ('v04_daily','v04_execute','v04_update') AND status='queued' AND cancel_requested=0 ORDER BY CASE WHEN kind='v04_update' THEN 1 ELSE 0 END,created_at,id LIMIT 1").fetchone()
            if urgent:
                _stop_child(child)
                current = store.task(task["id"])
                if current["cancel_requested"]:
                    store.publish_result(task["id"], None, status="cancelled", message="任务已取消；未派发研究续跑。")
                    return
                if store.task(task["id"])["status"] == "running":
                    store.publish_result(task["id"], None, status="interrupted", message="已为每日账户任务让出运行资源；原研究与恢复点保留。",
                        error={"code": "DAILY_PRIORITY", "message": "每日账户优先；研究尚未完成。"})
                    if task["kind"] == "v04_research":
                        with store.freeze():
                            if not store.task(task["id"])["cancel_requested"]:
                                resumed = {**task["payload"], "technical_retry_of": task["id"], "root_task_id": task["payload"].get("root_task_id", task["id"])}
                                store.enqueue("v04_research", resumed, "v04-priority-resume-"+digest([task["id"], urgent["id"]]))
                return
        current = store.task(task["id"])
        if current["cancel_requested"]:
            _stop_child(child)
            store.publish_result(task["id"], None, status="cancelled", message="任务已取消。")
            return
        if continuous_seconds() >= deadline:
            _stop_child(child)
            store.publish_result(task["id"], None, status="interrupted", message="任务超过时限，完整样本未完成；可重新提交。",
                                 error={"code": "TASK_TIMEOUT", "message": "达到任务时限，未缩小样本或冒称成功。"})
            _resume_v04_time_slice(store, task)
            return
        # Heartbeats are not snapshot publishers. Waiting for the publication
        # lock here would prevent a supervisor timing out a stalled export.
        _try_heartbeat(store, task["id"])
        time.sleep(poll_seconds)
    current = store.task(task["id"])
    if current["status"] == "running":
        if current["cancel_requested"]:
            store.publish_result(task["id"], None, status="cancelled", message="任务已取消。")
        elif continuous_seconds() >= deadline:
            store.publish_result(task["id"], None, status="interrupted", message="任务超过时限，未发布完整结果。",
                                 error={"code": "TASK_TIMEOUT", "message": "达到任务时限，未缩小样本或冒称成功。"})
            _resume_v04_time_slice(store, task)
        else:
            store.publish_result(task["id"], None, status="interrupted", message="任务子进程退出，未发布完整结果。",
                                 error={"code": "TASK_PROCESS_EXITED", "message": "任务进程中断，原记录保留。"})
    elif current["status"] == "interrupted":
        _resume_v04_time_slice(store, task)


def _timeout(store):
    timeout = store.meta("settings").get("timeout_seconds", 3600)
    return timeout if type(timeout) is int and 1 <= timeout <= 3600 else 3600


def _work_loop(store, fd, worker_id, *, once, drain):
    while True:
        task = store.claim(worker_id)
        if task:
            timeout = _timeout(store)
            deadline = continuous_seconds() + timeout
            command = entry_command("--workspace", store.root, "--task", task["id"], "--worker-lock-fd", fd,
                                    "--task-deadline", repr(deadline))
            child = None
            try:
                child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, cwd=store.root if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1],
                    pass_fds=(fd,), start_new_session=True)
                _monitor(store, task, child, timeout=timeout, deadline=deadline)
            except BaseException:
                if child is not None:
                    _stop_child(child)
                store.publish_result(task["id"], None, status="interrupted", message="任务进程中断，原记录保留。")
                raise
            finally:
                if child is None or child.poll() is not None:
                    _cleanup_task_details(store, task["id"])
        if once or (drain and not task):
            return 0
        if not task:
            time.sleep(0.5)


def run_worker(store: Store, once=False, *, drain=False, scheduled=True):
    previous_term = None
    if threading.current_thread() is threading.main_thread():
        previous_term = signal.getsignal(signal.SIGTERM)
        def shutdown(*_):
            raise WorkerShutdown()
        signal.signal(signal.SIGTERM, shutdown)
    try:
        with WorkerLock(store) as fd:
            store.recover()
            _cleanup_task_details(store)
            worker_id = f"worker-{os.getpid()}-{uuid.uuid4().hex}"
            status = {"status": "running", "worker_id": worker_id, "pid": os.getpid(), "started_at": utcnow()}
            store.set_meta("worker_status", status)
            code = None
            schedule_stop = threading.Event()
            from .v04_scheduler import start_monitor
            schedule_thread = start_monitor(store, schedule_stop) if scheduled and not once else None
            try:
                code = _work_loop(store, fd, worker_id, once=once, drain=drain)
                return code
            finally:
                schedule_stop.set()
                if schedule_thread is not None:
                    schedule_thread.join(timeout=1)
                # Publish before releasing ownership, so a finishing process
                # cannot overwrite the running state of its replacement.
                store.set_meta("worker_status", {**status, "status": "stopped", "stopped_at": utcnow(),
                                                 "exit_code": code if code is not None else 130})
    except WorkerBusy:
        return 2
    except (WorkerShutdown, KeyboardInterrupt):
        return 130
    finally:
        if previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)
