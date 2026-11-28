"""Real macOS OS-boundary tests, without reading any actual credential.

Introspection in the probes deliberately bypasses the friendly import allowlist:
the expected protection must come from the kernel or parent supervisor.
"""
import hashlib
import os
from pathlib import Path
import sys

import pytest

from lqw.contracts import ResearchBlocked
from lqw import v04_python as runner


MAC = pytest.mark.skipif(sys.platform != "darwin", reason="real macOS Seatbelt required")


@MAC
def test_validation_compiles_without_top_level_execution(tmp_path):
    sentinel = tmp_path / "untouched.txt"
    sentinel.write_text("original")
    source = f'''import os
open({str(sentinel)!r}, "w").write("changed")
raise RuntimeError("top level must never run")
def evaluate(context, parameters, state):
    return {{"state": state}}
'''
    result = runner.check_python_source(source)
    assert result["output"] == {"validation": "syntax_and_entrypoint_definition", "entrypoint": "evaluate",
                                "entrypoint_line": 4, "top_level_executed": False}
    assert result["logs"] == ""
    assert result["provenance"]["operation"] == "validate"
    assert sentinel.read_text() == "original"


@MAC
@pytest.mark.parametrize("source,code", [
    ("def evaluate(:", "python_syntax"),
    ("def other(c,p,s): return {}", "python_interface"),
    ("def evaluate(c,p): return {}", "python_interface"),
    ("async def evaluate(c,p,s): return {}", "python_interface"),
    ("def evaluate(c,p,s,*,required): return {}", "python_interface"),
])
def test_validation_rejects_invalid_entrypoint(source, code):
    with pytest.raises(ResearchBlocked) as error:
        runner.check_python_source(source)
    assert error.value.code == code


def blocked(source, code, context=None, **options):
    with pytest.raises(ResearchBlocked) as error:
        runner.run_python(source, {} if context is None else context, **options)
    assert error.value.code == code


@MAC
def test_real_factor_state_logs_and_replay():
    source = '''import statistics
def evaluate(context, parameters, state):
    print("已计算")
    value = statistics.mean(row["close"] for row in context["history"]["X"])
    return {"factors":{"X":{"value":value,"status":"known"}},
            "state":{"n":state.get("n",0)+1}, "date":context["date"]}
'''
    context = {"date": "2026-10-22", "history": {"X": [{"close": 2}, {"close": 4}]}}
    result = runner.run_python(source, context, state={"n": 2})
    again = runner.run_python(source, context, state={"n": 2})
    assert result["output"] == {"factors": {"X": {"value": 3, "status": "known"}},
                                "state": {"n": 3}, "date": "2026-10-22"}
    assert result["output"] == again["output"]
    assert result["provenance"]["output_sha256"] == again["provenance"]["output_sha256"]
    assert result["logs"] == "已计算\n"
    assert result["provenance"]["peak_rss_sampled_bytes"] > 0
    assert result["provenance"]["wall_clock_hidden"] is False
    assert result["provenance"]["malicious_python_safety_guaranteed"] is False


@MAC
def test_strategy_json_and_no_hidden_state_or_parent_mutation():
    source = '''counter=0
def evaluate(context, parameters, state):
    global counter
    counter+=1
    context["cash"]=0
    return {"candidates":[{"security_id":"X","target_weight":"0.2"}],
            "exits":[{"lot_id":"L1","quantity":100,"reason":"test"}],
            "state":{"counter":counter}}
'''
    context = {"cash": "10000"}
    first = runner.run_python(source, context)
    second = runner.run_python(source, context)
    assert context == {"cash": "10000"}
    assert first["output"] == second["output"]
    assert first["output"]["state"] == {"counter": 1}


@pytest.mark.parametrize("source,code", [
    ("def evaluate(:", "python_syntax"),
    ("", "python_input"),
])
def test_before_execution_errors(source, code):
    blocked(source, code)


@pytest.mark.parametrize("context", [{"bad": float("nan")}, {1: "key"}, {"x": object()},
                                     {"\ud800": 1}, {"x": "\ud800"}])
def test_non_json_input(context):
    blocked("def evaluate(c,p,s): return {}", "python_input", context)


def test_cyclic_input_and_invalid_limits():
    cyclic = {}; cyclic["self"] = cyclic
    blocked("def evaluate(c,p,s): return {}", "python_input", cyclic)
    for options in ({"timeout_seconds": float("nan")}, {"memory_mb": True}, {"output_bytes": 0},
                    {"resource_profile": "unbounded"}, {"resource_profile": []}):
        blocked("def evaluate(c,p,s): return {}", "python_limits", **options)


@MAC
def test_market_profile_retains_complete_input_and_original_input_hash(monkeypatch):
    import json
    standard = dict(runner.RESOURCE_PROFILES["standard"], json_items=50)
    monkeypatch.setitem(runner.RESOURCE_PROFILES, "standard", standard)
    context = {"securities": [f"S{i:03}" for i in range(70)], "history": {"X": [{"close": i} for i in range(80)]}}
    source = "def evaluate(c,p,s): return {'securities':c['securities'],'bars':len(c['history']['X']),'last':c['history']['X'][-1]['close']}"
    blocked(source, "python_input", context)
    actual = runner.run_python(source, context, resource_profile="market")
    assert actual["output"] == {"securities": context["securities"], "bars": 80, "last": 79}
    expected = json.dumps({"context": context, "parameters": {}, "state": {}}, ensure_ascii=False,
                          allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    assert actual["provenance"]["input_sha256"] == hashlib.sha256(expected).hexdigest()
    assert actual["provenance"]["input_bytes"] == len(expected)
    assert actual["provenance"]["resource_profile"] == "market"
    assert actual["provenance"]["input_json_items_limit"] == 64_000_000
    assert actual["provenance"]["protocol"] == "lqw-python-framed-json-v2"
    assert actual["provenance"]["resource_profile_version"] == "market-framed-v2"
    assert actual["provenance"]["input_bytes_limit"] == 3 * 1024**3
    assert actual["provenance"]["memory_limit_mb"] == 4096
    assert actual["provenance"]["timeout_seconds"] == 90


def test_input_preparation_counts_toward_timeout(monkeypatch):
    moments = iter((0.0, 1.0))
    monkeypatch.setattr(runner, "continuous_seconds", lambda: next(moments))
    blocked("def evaluate(c,p,s): return {}", "python_timeout", {"x": 1}, timeout_seconds=0.5)


def test_json_alias_is_not_mistaken_for_a_cycle():
    shared = {"close": 1}
    assert runner._json_bytes({"history": [shared, shared]}) == b'{"history":[{"close":1},{"close":1}]}'


@pytest.mark.parametrize("value", [
    {"numbers": [10 ** 300] * 10},
    {"escaped": "\x00" * 100},
    {"tiny": [None] * 100},
    {"\x00" * 100: 0},
])
def test_encoded_size_is_rejected_before_host_json_allocation(monkeypatch, value):
    def must_not_encode(*args, **kwargs):
        raise AssertionError("oversized JSON reached host encoder")
    monkeypatch.setattr(runner.json, "dumps", must_not_encode)
    with pytest.raises(ResearchBlocked) as error:
        runner._json_bytes(value, maximum=200)
    assert error.value.code == "python_input"


def test_exact_json_byte_boundary_with_escapes_and_numbers():
    import json
    value = {"中文\n": [None, True, False, 1.0, -0.0, 1e-200, 10 ** 300, '"\\\x00']}
    actual = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    assert runner._json_bytes(value, maximum=len(actual)) == actual
    with pytest.raises(ResearchBlocked):
        runner._json_bytes(value, maximum=len(actual) - 1)


@MAC
@pytest.mark.parametrize("source,code", [
    ("import os\ndef evaluate(c,p,s): return {}", "python_dependency"),
    ("import numpy\ndef evaluate(c,p,s): return {}", "python_dependency"),
    ("def other(c,p,s): return {}", "python_interface"),
    ("def evaluate(c,p,s): return []", "python_interface"),
    ("def evaluate(c,p,s): return {'n':float('nan')}", "python_output"),
    ("def evaluate(c,p,s): return {'n':float('inf')}", "python_output"),
    ("def evaluate(c,p,s): return {1:'bad'}", "python_output"),
    ("def evaluate(c,p,s): return {'n':object()}", "python_output"),
    ("def evaluate(c,p,s): return {'n':'\\ud800'}", "python_output"),
    ("def evaluate(c,p,s): raise ValueError('user code failed')", "python_runtime"),
    ("def evaluate(c,p,s): return {'n':1+'bad'}", "python_runtime"),
    ("def evaluate(c,p,s): return c['future_prices']", "python_runtime"),
    ("def evaluate(c,p,s): raise SystemExit(0)", "python_runtime"),
])
def test_runtime_errors_have_no_result(source, code):
    blocked(source, code)


@MAC
def test_formal_write_future_read_and_symlink_denied(tmp_path):
    formal = tmp_path / "formal.json"
    future = tmp_path / "unregistered-future.json"
    formal.write_text('{"cash":"1000"}')
    future.write_text('{"future":"synthetic-only"}')
    link = tmp_path / "future-link"
    link.symlink_to(future)
    before = hashlib.sha256(formal.read_bytes()).hexdigest()
    blocked(f"def evaluate(c,p,s):\n    open({str(formal)!r},'w').write('changed')\n    return {{}}", "python_permission")
    for path in (future, link):
        blocked(f"def evaluate(c,p,s):\n    return {{'data':open({str(path)!r}).read()}}", "python_permission")
    assert hashlib.sha256(formal.read_bytes()).hexdigest() == before
    assert future.read_text() == '{"future":"synthetic-only"}'


@MAC
def test_real_network_process_ipc_and_write_protection_beyond_import_filter():
    source = '''def evaluate(c,p,s):
    g=__builtins__["__import__"].__globals__
    os=g["os"]; socket=g["socket"]; ctypes=g["ctypes"]
    result={}
    for name,fn in [
      ("network",lambda:socket.create_connection(("127.0.0.1",9),timeout=.1)),
      ("fork",lambda:os.fork()),
      ("exec",lambda:os.execv("/usr/bin/true",["true"])),
      ("scratch_write",lambda:open("scratch.txt","w"))]:
        try: fn(); result[name]="UNEXPECTED_ALLOWED"
        except PermissionError: result[name]="denied"
    lib=ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    f=lib.bootstrap_look_up
    f.argtypes=[ctypes.c_uint32,ctypes.c_char_p,ctypes.POINTER(ctypes.c_uint32)]
    f.restype=ctypes.c_int
    port=ctypes.c_uint32()
    bp=ctypes.c_uint32.in_dll(lib,"bootstrap_port").value
    result["credential_service"]=f(bp,b"com.apple.securityd",ctypes.byref(port))
    return result
'''
    output = runner.run_python(source, {})["output"]
    assert output == {"network": "denied", "fork": "denied", "exec": "denied",
                      "scratch_write": "denied", "credential_service": 1100}


@MAC
def test_no_inherited_environment_or_fd_and_separate_cwd(tmp_path, monkeypatch):
    path = tmp_path / "synthetic-secret"
    path.write_text("test-only")
    fd = os.open(path, os.O_RDONLY)
    os.set_inheritable(fd, True)
    monkeypatch.setenv("LQW_SYNTHETIC_CREDENTIAL", "must-not-be-inherited")
    try:
        source = '''def evaluate(c,p,s):
    g=__builtins__["__import__"].__globals__; os=g["os"]
    try: os.read(p["fd"],1); fd_status="LEAKED"
    except OSError as e: fd_status=e.errno
    return {"environment":dict(os.environ),"fd":fd_status}
'''
        result = runner.run_python(source, {}, parameters={"fd": fd})
        output = result["output"]
        assert "LQW_SYNTHETIC_CREDENTIAL" not in output["environment"]
        assert output["fd"] == 9  # EBADF
        cwd = result["provenance"]["working_directory"]
        assert Path(cwd).name.startswith("lqw-v04-python-")
        assert not Path(cwd).exists()
        assert os.read(fd, 4) == b"test"
    finally:
        os.close(fd)


@MAC
def test_timeout_including_closed_pipes():
    for source in (
        "def evaluate(c,p,s):\n    while True: pass",
        '''def evaluate(c,p,s):
    g=__builtins__["__import__"].__globals__
    g["os"].close(1);g["os"].close(2)
    while True: pass
''',
    ):
        blocked(source, "python_timeout", timeout_seconds=0.5)


@MAC
def test_output_and_log_limits():
    blocked("def evaluate(c,p,s): return {'huge':'x'*10000}", "python_output_limit", output_bytes=1024)
    blocked("def evaluate(c,p,s):\n    print('x'*100000)\n    return {}", "python_output_limit")


@MAC
def test_memory_is_actually_supervised():
    source = '''def evaluate(c,p,s):
    g=__builtins__["__import__"].__globals__
    sleep=g["ctypes"].CDLL(None).usleep
    blocks=[]
    while True:
        blocks.append(bytearray(2*1024*1024))
        sleep(10000)
'''
    blocked(source, "python_memory", memory_mb=40)


@MAC
def test_loosened_profile_fails_selfcheck_before_user_execution(monkeypatch):
    monkeypatch.setattr(runner, "_profile", lambda _: "(version 1)(allow default)")
    blocked("raise Exception('user code must not run')", "python_sandbox_unavailable")


def test_frozen_mode_rejects_without_runtime(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    blocked("def evaluate(c,p,s): return {}", "python_runtime_unavailable")
