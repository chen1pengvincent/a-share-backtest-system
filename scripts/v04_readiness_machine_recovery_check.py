#!/usr/bin/env python3
"""Read-only before/after evidence for explicitly authorized Mac sleep/reboot.

This command never sleeps/reboots the Mac, starts/stops jobs, runs a scheduling
tick, creates a Store, changes a task, reads credentials, or contacts a network.
Only its explicitly named new evidence file is written.
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import sqlite3
import subprocess
import sys

SCHEMA = "v04-machine-recovery-check-1"
SAFE_META = ("schema_version", "instance_id", "worker_status", "v04_scheduler_monitor_status", "v04_launchd_registration")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def hash_file(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def run(command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=15, check=False)
    return result.returncode, result.stdout


def clocks():
    library = ctypes.CDLL(None)
    class Timebase(ctypes.Structure):
        _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]
    value = Timebase()
    library.mach_timebase_info.argtypes = [ctypes.POINTER(Timebase)]
    library.mach_timebase_info.restype = ctypes.c_int
    if library.mach_timebase_info(ctypes.byref(value)) != 0 or not value.numer or not value.denom:
        raise RuntimeError("Mac clock unavailable")
    ratio = value.numer / value.denom / 1_000_000_000
    result = {"observed_at":datetime.now(timezone.utc).isoformat(), "local_time":datetime.now().astimezone().isoformat()}
    for name in ("mach_absolute_time", "mach_continuous_time"):
        function = getattr(library, name)
        function.argtypes = []
        function.restype = ctypes.c_uint64
        result[name] = function() * ratio
    code, text = run(["/usr/sbin/sysctl", "-n", "kern.boottime"])
    match = re.search(r"sec\s*=\s*(\d+),\s*usec\s*=\s*(\d+)", text)
    if code or not match:
        raise RuntimeError("Mac boot identity unavailable")
    result["boot_time"] = {"seconds":int(match[1]), "microseconds":int(match[2])}
    return result


def launch_agent(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("launch-agent plist must be a real file")
    content = plistlib.loads(path.read_bytes())
    label = content.get("Label")
    if not isinstance(label, str) or not label.startswith("local.quant.workbench."):
        raise ValueError("launch-agent label is outside this app")
    code, text = run(["/bin/launchctl", "print", f"gui/{os.getuid()}/" + label])
    state = {"loaded":code == 0, "command_exit_code":code}
    for name in ("state", "pid", "runs", "last exit code", "run interval"):
        found = re.search(r"^\s*" + re.escape(name) + r"\s*=\s*(.+)$", text, flags=re.MULTILINE)
        if found:
            state[name.replace(" ", "_")] = int(found[1]) if found[1].isdigit() else found[1].strip()
    return {"path":str(path),"sha256":hash_file(path),
        "definition":{key:content.get(key) for key in ("Label","ProgramArguments","WorkingDirectory","RunAtLoad","StartInterval","StartCalendarInterval","ThrottleInterval","ProcessType")},
        "current":state}


def fixed_runtime(agent):
    args = agent["definition"].get("ProgramArguments") or []
    entry_names = [item for item in args if isinstance(item,str) and Path(item).name == "runtime-entry.py"]
    if len(entry_names) != 1:
        return {"verified":False,"reason":"installed_job_does_not_use_fixed_runtime_entry"}
    entry = Path(entry_names[0]).expanduser()
    if not entry.is_absolute() or entry.is_symlink() or not entry.is_file():
        return {"verified":False,"reason":"entry_path_invalid"}
    root = entry.parent.resolve()
    manifest_path = root / "runtime-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size > 10 * 1024**2:
        return {"verified":False,"reason":"manifest_path_invalid"}
    manifest = json.loads(manifest_path.read_bytes())
    if manifest.get("schema_version") != "v04-local-runtime-1":
        return {"verified":False,"reason":"manifest_schema_invalid"}
    expected = {}
    for record in manifest["runtime_files"]:
        relative = Path(record["path"])
        if relative.is_absolute() or ".." in relative.parts or str(relative) in expected:
            return {"verified":False,"reason":"manifest_member_invalid"}
        file = root / relative
        if (file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(root)
                or file.stat().st_size != record["bytes"] or hash_file(file) != record["sha256"]):
            return {"verified":False,"reason":"runtime_file_changed","file":str(relative)}
        expected[str(relative)] = record["sha256"]
    actual = set()
    for file in root.rglob("*"):
        if file.is_symlink():
            return {"verified":False,"reason":"runtime_contains_symlink","file":str(file.relative_to(root))}
        if file.is_file() and file.name != ".DS_Store":
            actual.add(str(file.relative_to(root)))
    if actual != set(expected) | {"runtime-manifest.json"}:
        return {"verified":False,"reason":"runtime_contains_unregistered_files"}
    return {"verified":True,"root":str(root),"manifest_sha256":hash_file(manifest_path),
        "source_sha256":manifest["build_identity"]["source_sha256"],"files":len(expected),
        "verification":"all runtime file bytes and complete file set; interpreter dependencies not rehashed"}


def task_row(row):
    item = dict(row)
    payload = json.loads(item.pop("payload"))
    error = json.loads(item.pop("error")) if item.get("error") else None
    result = json.loads(item.pop("result")) if item.get("result") else None
    item["error_code"] = error.get("code") if isinstance(error,dict) else None
    item["result_id"] = result.get("id") if isinstance(result,dict) else None
    item["request_sha256"] = digest(payload)
    item["business_request_sha256"] = digest({key:value for key,value in payload.items() if key not in {"root_task_id","technical_retry_of"}})
    item["request_references"] = {key:payload[key] for key in ("dataset_id","strategy_id","account_id","config_id","date","type","root_task_id","technical_retry_of") if key in payload}
    return item


def database_snapshot(workspace, target_task):
    path = workspace / "workspace.sqlite3"
    if path.is_symlink() or not path.is_file():
        raise ValueError("workspace database must be an existing real file")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        metadata = {row["key"]:json.loads(row["value"]) for row in db.execute(
            "SELECT key,value FROM meta WHERE key IN (" + ",".join("?" for _ in SAFE_META) + ")", SAFE_META)}
        integrity = [row[0] for row in db.execute("PRAGMA quick_check")]
        columns = "rowid AS ledger_order,id,kind,payload,status,progress,created_at,updated_at,started_at,heartbeat,worker_id,cancel_requested,result,error"
        all_tasks = [task_row(row) for row in db.execute("SELECT " + columns + " FROM tasks ORDER BY rowid")]
        target = next((row for row in all_tasks if row["id"] == target_task), None) if target_task else None
        lineage = []
        if target:
            root_id = target["request_references"].get("root_task_id",target["id"])
            original = next(row for row in all_tasks if row["id"] == root_id)
            valid = {root_id:original}
            lineage.append(original)
            for row in all_tasks:
                parent = valid.get(row["request_references"].get("technical_retry_of"))
                if (parent and parent["status"] in {"interrupted","failed","cancelled","blocked"}
                        and row["request_references"].get("root_task_id") == root_id
                        and row["ledger_order"] > parent["ledger_order"] and row["kind"] == original["kind"]
                        and row["business_request_sha256"] == original["business_request_sha256"]):
                    valid[row["id"]] = row;lineage.append(row)
        catalog = {}
        for row in db.execute("SELECT id,kind,payload,payload_sha256 FROM documents"):
            observed = hashlib.sha256(row["payload"].encode()).hexdigest()
            catalog[row["id"]] = {"kind":row["kind"],"sha256":observed,
                "registered_sha256":row["payload_sha256"],"hash_matches":observed==row["payload_sha256"]}
        files = {row["path"]:{"owner_id":row["owner_id"],"bytes":row["size"],"sha256":row["sha256"]} for row in db.execute("SELECT path,owner_id,size,sha256 FROM files")}
        schedule = []
        daily = []
        notifications = []
        for row in db.execute("SELECT id,kind,payload FROM documents WHERE kind IN ('v04_schedule','v04_schedule_dispatch','v04_schedule_alert','v04_notification_attempt','v04_daily')"):
            payload = json.loads(row["payload"])
            fields = ("account_id","date","schedule_id","sequence","enabled","start_date","task_kind","task_key","selected_at","code","status","alert_id","delivery_confirmed","recorded_at")
            small = {"id":row["id"],"kind":row["kind"],**{key:payload[key] for key in fields if key in payload}}
            if row["kind"] == "v04_daily":
                small.update(publication_status=(payload.get("publication") or {}).get("status"),
                    plan_id=(payload.get("publication") or {}).get("plan_id"), computed_at=payload.get("computed_at"))
                daily.append(small)
            elif row["kind"] == "v04_notification_attempt":
                notifications.append(small)
            else:
                schedule.append(small)
        progress = {}
        if lineage:
            root = lineage[0]["id"]
            sql = """SELECT id,kind,payload_sha256 FROM documents WHERE
                (kind='v04_factor_step' AND json_extract(payload,'$.signature.checkpoint_id')=?) OR
                (kind IN ('v04_backtest_step','v04_backtest_report_step','v04_layer_step') AND
                 COALESCE(json_extract(payload,'$.session_id'),json_extract(payload,'$.signature.checkpoint_id')) IN
                 (SELECT id FROM documents WHERE kind='v04_backtest_session' AND
                  (json_extract(payload,'$.account_id')=? OR json_extract(payload,'$.account_id') LIKE ?)))"""
            progress = {row["id"]:{"kind":row["kind"],"sha256":row["payload_sha256"]} for row in db.execute(sql,(root,"v04-research-"+root,"v04-compare-"+root+"-%"))}
        return {"instance_id":metadata.get("instance_id"),"integrity":integrity,"metadata":metadata,
            "all_document_hashes_valid":all(row["hash_matches"] for row in catalog.values()),
            "active_tasks":[row for row in all_tasks if row["status"] in {"queued","running"}],
            "task_count":len(all_tasks),"target_task":target,"verified_retry_lineage":lineage,
            "target_checkpoints":progress,"documents":catalog,"file_catalog":files,
            "schedule_records":schedule,"daily_records":daily,"notification_records":notifications,
            "file_verification_scope":"registered file catalog only; large data contents are not rehashed by this recovery check"}


def related_processes(database, agent):
    seeds = set()
    worker = database["metadata"].get("worker_status",{})
    if type(worker.get("pid")) is int:
        seeds.add(worker["pid"])
    if type(agent["current"].get("pid")) is int:
        seeds.add(agent["current"]["pid"])
    for task in database["active_tasks"]:
        match = re.match(r"worker-(\d+)-", task.get("worker_id") or "")
        if match:
            seeds.add(int(match[1]))
    _, text = run(["/bin/ps","-axo","pid=,ppid=,pgid=,state=,lstart="])
    rows = {}
    for line in text.splitlines():
        fields = line.split(None,4)
        if len(fields)==5:
            rows[int(fields[0])] = {"pid":int(fields[0]),"ppid":int(fields[1]),"pgid":int(fields[2]),"state":fields[3],"started":fields[4].strip()}
    selected = set(seeds)
    while True:
        more = {pid for pid,row in rows.items() if row["ppid"] in selected} - selected
        if not more:
            break
        selected.update(more)
    return [rows[pid] for pid in sorted(selected) if pid in rows]


def readiness(snapshot):
    errors = []
    database, agent = snapshot["database"], snapshot["launch_agent"]
    if database["integrity"] != ["ok"]:
        errors.append("database_quick_check_failed")
    if not database["all_document_hashes_valid"]:
        errors.append("document_payload_hash_mismatch")
    if not agent["current"]["loaded"]:
        errors.append("launch_agent_not_loaded_for_current_login")
    if not snapshot["runtime"]["verified"]:
        errors.append(snapshot["runtime"]["reason"])
    if agent["definition"].get("RunAtLoad") is not True or agent["definition"].get("StartInterval") != 30:
        errors.append("launch_agent_recovery_contract_changed")
    expected_label = "local.quant.workbench.v04." + str(database["instance_id"])
    if agent["definition"]["Label"] != expected_label:
        errors.append("launch_agent_workspace_identity_mismatch")
    if any(task["kind"] != "v04_research" for task in database["active_tasks"]):
        errors.append("other_active_work_must_finish_before_machine_test")
    target = database["target_task"]
    if not target or target["kind"] != "v04_research" or target["status"] != "running":
        errors.append("explicit_active_research_task_required")
    if target and target["status"]=="running" and not database["target_checkpoints"]:
        errors.append("wait_for_at_least_one_durable_research_checkpoint")
    return errors


def comparison(before, after, mode):
    if before["workspace"] != after["workspace"] or before["database"]["instance_id"] != after["database"]["instance_id"]:
        raise ValueError("before/after workspace identity differs")
    if before["mode"] != mode or after["mode"] != mode:
        raise ValueError("before/after transition mode differs")
    old, new = before["database"], after["database"]
    changed = lambda key: [identity for identity,value in old[key].items() if new[key].get(identity) != value]
    same_boot = before["clocks"]["boot_time"] == after["clocks"]["boot_time"]
    asleep = None
    if same_boot:
        asleep = ((after["clocks"]["mach_continuous_time"] - before["clocks"]["mach_continuous_time"])
                  - (after["clocks"]["mach_absolute_time"] - before["clocks"]["mach_absolute_time"]))
    checks = {"checker_source_unchanged":before.get("script_sha256")==after.get("script_sha256"),
        "database_ok":new["integrity"]==["ok"] and new["all_document_hashes_valid"],
        "old_documents_preserved":not changed("documents"),"old_file_catalog_preserved":not changed("file_catalog"),
        "old_checkpoints_preserved":not changed("target_checkpoints"),
        "installed_plist_unchanged":before["launch_agent"]["sha256"]==after["launch_agent"]["sha256"],
        "fixed_runtime_unchanged":before["runtime"]["verified"] and after["runtime"]["verified"]
            and before["runtime"]["manifest_sha256"]==after["runtime"]["manifest_sha256"],
        "launch_agent_loaded_after":after["launch_agent"]["current"]["loaded"],
        "real_machine_transition_observed":(not same_boot) if mode=="reboot" else (same_boot and asleep is not None and asleep>=5)}
    monitor = new["metadata"].get("v04_scheduler_monitor_status",{})
    try:
        checks["background_check_after_baseline"] = datetime.fromisoformat(monitor["checked_at"]) > datetime.fromisoformat(before["clocks"]["observed_at"])
    except (KeyError,ValueError):
        checks["background_check_after_baseline"] = False
    def daily_dispatch_counts(value):
        result = {}
        for row in value["schedule_records"]:
            if row["kind"] == "v04_schedule_dispatch" and row.get("task_kind") == "v04_daily":
                key = row["schedule_id"] + ":" + row["date"]
                result[key] = result.get(key,0)+1
        return result
    old_counts, new_counts = daily_dispatch_counts(old), daily_dispatch_counts(new)
    checks["no_new_duplicate_daily_dispatch"] = all(count <= max(1,old_counts.get(key,0)) for key,count in new_counts.items())
    latest = new["verified_retry_lineage"][-1] if new["verified_retry_lineage"] else None
    needs_retry = bool(latest and latest["status"] == "interrupted")
    progress = len(new["target_checkpoints"])-len(old["target_checkpoints"])
    state = "needs_manual_retry" if all(checks.values()) and needs_retry else "passed" if all(checks.values()) and latest and (latest["status"]=="succeeded" or progress>0) else "incomplete_or_failed"
    return {"status":state,"checks":checks,"same_boot":same_boot,"observed_suspended_seconds":asleep,
        "new_completed_checkpoint_count":progress,"latest_verified_task":latest,"manual_retry_required":needs_retry,
        "changed_old_documents":changed("documents"),"changed_old_file_catalog":changed("file_catalog"),
        "changed_old_checkpoints":changed("target_checkpoints"),
        "notification_visibility_requires_user_observation":True,"outside_workspace_processes_checked":False,
        "interpretation":"A new OS boot requires the same user to log in. Interrupted research remains preserved and may require the existing Retry action; this script never submits it."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace",required=True,type=Path)
    parser.add_argument("--launch-agent",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--phase",choices=("inspect","before","after"),default="inspect")
    parser.add_argument("--mode",choices=("sleep","reboot"),default="sleep")
    parser.add_argument("--target-task")
    parser.add_argument("--baseline",type=Path)
    args = parser.parse_args()
    workspace, output = args.workspace.expanduser().resolve(strict=True), args.output.expanduser().absolute()
    if output.resolve().is_relative_to(workspace) or output.exists() or output.is_symlink():
        parser.error("evidence output must be a new file outside the inspected workspace")
    before = json.loads(args.baseline.read_bytes()) if args.baseline else None
    if args.phase=="after" and (not before or before.get("schema_version")!=SCHEMA or before.get("phase")!="before" or before.get("status")!="ready"):
        parser.error("after requires a ready before snapshot from this script")
    target = args.target_task or (before.get("target_task_id") if before else None)
    agent = launch_agent(args.launch_agent.expanduser().absolute())
    snapshot = {"schema_version":SCHEMA,"phase":args.phase,"mode":args.mode,"workspace":str(workspace),
        "target_task_id":target,"script_sha256":hash_file(Path(__file__)),"clocks":clocks(),
        "launch_agent":agent,"runtime":fixed_runtime(agent),"database":database_snapshot(workspace,target),
        "read_only":True,"sleep_or_reboot_performed":False,"credentials_read":False,"network_used":False}
    if snapshot["runtime"].get("root") and output.resolve().is_relative_to(Path(snapshot["runtime"]["root"])):
        parser.error("evidence output cannot be placed inside the fixed runtime")
    snapshot["outside_workspace_processes_checked"] = False
    snapshot["operator_prerequisite"] = "确认其他工作区的联网采集、导入和安装已结束；本脚本只读指定工作区。"
    snapshot["related_processes"] = related_processes(snapshot["database"],agent)
    snapshot["preflight_blockers"] = readiness(snapshot) if args.phase != "after" else []
    if args.phase == "after":
        snapshot["comparison"] = comparison(before,snapshot,args.mode)
        snapshot["status"] = snapshot["comparison"]["status"]
    else:
        snapshot["status"] = "inspection_only" if args.phase=="inspect" else "not_ready" if snapshot["preflight_blockers"] else "ready"
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open("x",encoding="utf-8") as stream:
        json.dump(snapshot,stream,ensure_ascii=False,sort_keys=True,indent=2)
        stream.write("\n")
    print(json.dumps({"status":snapshot["status"],"output":str(output),"preflight_blockers":snapshot["preflight_blockers"]},ensure_ascii=False))
    return 0 if snapshot["status"] in {"inspection_only","ready","passed","needs_manual_retry"} else 2


if __name__=="__main__":
    raise SystemExit(main())
