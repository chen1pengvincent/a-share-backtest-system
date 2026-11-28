"""Real macOS process ownership; never stop a process outside this test's tree."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from lqw import v04_python as runner
from lqw.contracts import ResearchBlocked
from lqw.v04_immutable import FrozenDict, FrozenList, freeze_json


pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS kernel lifecycle guard")
ROOT = Path(__file__).resolve().parents[1]
BLOCKED = '''def evaluate(c,p,s):
    trusted = __builtins__["__import__"].__globals__
    trusted["select"].select([], [], [], 30)
    return {"finished": True}
'''
C_CODE = '''def evaluate(c,p,s):
    import math
    math.factorial(3000000)
    return {"finished": True}
'''


def processes():
    result = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,pgid=,state="], text=True, capture_output=True, check=True)
    rows = {}
    for line in result.stdout.splitlines():
        pid, ppid, pgid, state = line.split()
        rows[int(pid)] = {"pid": int(pid), "ppid": int(ppid), "pgid": int(pgid), "state": state}
    return rows


def until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("process condition did not arrive")


def no_live(pids):
    current = processes()
    return all(pid not in current or current[pid]["state"].startswith("Z") for pid in pids)


def capture(monkeypatch):
    captured = {}
    original_spawn, original_ready = runner.subprocess.Popen, runner._guarded_pid
    def spawned(*args, **kwargs):
        child = original_spawn(*args, **kwargs)
        if "--supervised" in args[0]:
            captured.update(guardian_pid=child.pid, scratch=kwargs["cwd"])
        return child
    def ready(child, descriptor, deadline):
        pid = original_ready(child, descriptor, deadline)
        captured["executor_pid"] = pid
        captured["before_execution"] = {key: value for key, value in processes().items() if key in (child.pid, pid)}
        return pid
    monkeypatch.setattr(runner.subprocess, "Popen", spawned)
    monkeypatch.setattr(runner, "_guarded_pid", ready)
    return captured


@pytest.mark.parametrize("source,timeout", [(BLOCKED, 0.5), (C_CODE, 0.5)])
def test_blocked_and_gil_held_executor_timeout_is_reaped(tmp_path, monkeypatch, source, timeout):
    captured = capture(monkeypatch)
    with pytest.raises(ResearchBlocked) as failure:
        runner.run_python(source, {}, timeout_seconds=timeout)
    assert failure.value.code == "python_timeout"
    until(lambda: no_live((captured["guardian_pid"], captured["executor_pid"])))
    assert not Path(captured["scratch"]).exists()
    (tmp_path / "result.json").write_text(json.dumps({"status": "passed", "case": "blocked_or_gil_held_timeout", **captured}))


def test_success_keeps_callers_group_and_reaps_both_processes(tmp_path, monkeypatch):
    captured = capture(monkeypatch)
    original_group = os.getpgrp()
    result = runner.run_python("def evaluate(c,p,s): return {'exact': c['value']}", {"value": [1, 2, "完整"]})
    assert result["output"] == {"exact": [1, 2, "完整"]}
    assert os.getpgrp() == original_group
    assert result["provenance"]["process_group"] == "private_helper_group"
    assert captured["before_execution"][captured["guardian_pid"]]["pgid"] != original_group
    until(lambda: no_live((captured["guardian_pid"], captured["executor_pid"])))
    assert not Path(captured["scratch"]).exists()
    (tmp_path / "result.json").write_text(json.dumps({"status": "passed", "case": "success_private_group", **captured}))


DRIVER = r'''
import json, os, signal, sys, time
from pathlib import Path
from lqw import v04_python as runner
record = Path(sys.argv[1])
source = Path(sys.argv[2]).read_text()
phase = sys.argv[3]
sys.argv.append('--task')  # this independent process is its own session leader
metadata = {'owner_pid': os.getpid(), 'owner_pgid': os.getpgrp(), 'phase': phase}
original_spawn, original_ready = runner.subprocess.Popen, runner._guarded_pid
def spawned(*args, **kwargs):
    child = original_spawn(*args, **kwargs)
    metadata.update(guardian_pid=child.pid, scratch=kwargs['cwd'])
    record.write_text(json.dumps(metadata))
    return child
def ready(child, descriptor, deadline):
    if phase == 'before_ready':
        os.kill(os.getpid(), signal.SIGKILL)
    pid = original_ready(child, descriptor, deadline)
    metadata['executor_pid'] = pid
    record.write_text(json.dumps(metadata))
    return pid
runner.subprocess.Popen = spawned
runner._guarded_pid = ready
runner.run_python(source, {}, timeout_seconds=30)
'''


@pytest.mark.parametrize("phase,source", [("before_ready", BLOCKED), ("blocked", BLOCKED), ("gil_held", C_CODE),
    ("term", BLOCKED.replace('trusted["select"].select', 'trusted["signal"].signal(trusted["signal"].SIGTERM, trusted["signal"].SIG_IGN)\n    trusted["signal"].setitimer(trusted["signal"].ITIMER_REAL, 0)\n    trusted["select"].select'))])
def test_owner_sigkill_before_ready_or_during_execution_leaves_no_process(tmp_path, phase, source):
    record, source_path = tmp_path / "processes.json", tmp_path / "source.py"
    source_path.write_text(source)
    owner = subprocess.Popen([sys.executable, "-c", DRIVER, str(record), str(source_path), phase], cwd=ROOT,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
    metadata = {}
    started = time.monotonic()
    try:
        def metadata_ready():
            try:
                value = json.loads(record.read_text())
                return value if phase == "before_ready" or "executor_pid" in value else None
            except (FileNotFoundError, ValueError):
                return None
        metadata = until(metadata_ready)
        if phase != "before_ready":
            time.sleep(0.3)
            before = processes()
            assert before[metadata["guardian_pid"]]["pgid"] == owner.pid
            assert before[metadata["executor_pid"]]["pgid"] == owner.pid
            assert owner.poll() is None
            owner.terminate() if phase == "term" else owner.kill()
        owner.wait(timeout=5)
        killed_at = time.monotonic()
        assert owner.returncode == (128 + signal.SIGTERM if phase == "term" else -signal.SIGKILL)
        if phase == "term":
            # The task cannot exit normally from cancellation before its
            # guardian has reaped even an executor that ignores TERM/alarm.
            assert no_live((metadata["guardian_pid"], metadata["executor_pid"]))
        def no_group():
            return not [row for row in processes().values() if row["pgid"] == owner.pid and not row["state"].startswith("Z")]
        until(no_group, timeout=2)
        assert not Path(metadata["scratch"]).exists()
        (tmp_path / "result.json").write_text(json.dumps({"status": "passed", **metadata,
            "seconds_until_no_live_descendants": time.monotonic() - killed_at,
            "elapsed_seconds": time.monotonic() - started}))
    finally:
        # This session was created by this test; no production process shares it.
        if owner.poll() is None:
            os.killpg(owner.pid, signal.SIGKILL)
            owner.wait(timeout=5)
        if owner.stderr:
            owner.stderr.close()


def test_guardian_exit_before_identity_does_not_send_source(monkeypatch):
    read_fd, write_fd = os.pipe()
    os.close(write_fd)
    class Exited:
        pid = 9999999
        def poll(self):
            return 125
    try:
        with pytest.raises(ResearchBlocked) as failure:
            runner._guarded_pid(Exited(), read_fd, runner.continuous_seconds() + 1)
        assert failure.value.code == "python_monitor_unavailable"
    finally:
        os.close(read_fd)


def test_internal_readonly_rows_keep_exact_input_hash_and_plain_child_json():
    from copy import deepcopy
    normal = {"history":{"A":[{"close":"1.23","proof":{"sources":["完整",None]}}]},"current":{"A":{"close":"1.23"}}}
    immutable = {key:freeze_json(value) for key,value in normal.items()}
    source = '''def evaluate(c,p,s):
    assert type(c["history"]) is dict
    assert type(c["history"]["A"]) is list
    assert type(c["history"]["A"][0]) is dict
    assert type(c["history"]["A"][0]["proof"]["sources"]) is list
    c["history"]["A"][0]["close"] = "edited-in-child"
    return {"context":c}
'''
    before = deepcopy(normal)
    plain = runner.run_python(source, normal)
    frozen = runner.run_python(source, immutable)
    assert plain["output"] == frozen["output"]
    assert plain["provenance"]["input_sha256"] == frozen["provenance"]["input_sha256"]
    assert plain["provenance"]["input_bytes"] == frozen["provenance"]["input_bytes"]
    assert normal == before and immutable["history"]["A"][0]["close"] == "1.23"
    with pytest.raises(ResearchBlocked):
        runner._json_bytes(FrozenDict({"x":FrozenList([1])}), code="python_output")
    with pytest.raises(ResearchBlocked):
        runner._json_bytes({"ordinary_tuple":(1,2)}, allow_frozen=True)
