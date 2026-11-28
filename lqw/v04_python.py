"""Bounded JSON execution for v0.4 user Python on macOS.

The child receives no Store, workspace, account handle or inherited descriptor.
Seatbelt is an OS boundary for files/network/processes, not a complete hostile
Python sandbox. Memory is supervised by RSS sampling, not a kernel hard cap.
"""
from __future__ import annotations

import ctypes
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import select
import selectors
import signal
import subprocess
import sys
import sysconfig
import tempfile
import threading

from .contracts import ResearchBlocked
from .timing import clock_info, continuous_seconds
from .v04_immutable import FrozenDict, FrozenList, canonical_row_chunks, cached_row_json_metrics
from . import v04_python_wire as market_wire


PROTOCOL_VERSION = "lqw-python-json-v1"
PROFILE_VERSION = "macos-seatbelt-stdlib-v1"
MAX_SOURCE_BYTES = 1_000_000
MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_JSON_DEPTH = 48
MAX_JSON_ITEMS = 1_000_000
RESOURCE_PROFILES = {
    "standard": {"version": "standard-v1", "input_bytes": MAX_INPUT_BYTES,
                 "json_items": MAX_JSON_ITEMS, "memory_mb": 256, "timeout_seconds": 5},
    # Actual rule-rich 5562-security x 80-bar input: 1.157 GB / 32.875M
    # nodes before complete next-session coverage. Logical limits are separate
    # from bounded compressed wire, and never replace the unchanged RSS/time.
    # No securities, fields or history are silently dropped to fit this budget.
    "market": {"version": "market-framed-v2", "input_bytes": 3 * 1024**3,
               "json_items": 64_000_000, "memory_mb": 4096, "timeout_seconds": 90},
}
LOG_BYTES = 64 * 1024
ENVELOPE_BYTES = 64 * 1024
RSS_POLL_SECONDS = 0.02
ALLOWED_IMPORTS = (
    "bisect", "collections", "decimal", "functools", "heapq", "itertools",
    "math", "operator", "random", "statistics",
)

ERROR_MESSAGES = {
    "python_data_requirement": "Python 访问了本次预检未声明的字段；请使用明确字段名并重新检查。",
    "python_input": "Python 输入必须是大小受限的有限 JSON；未执行代码。",
    "python_limits": "Python 的时间、内存或输出上限不合法；未执行代码。",
    "python_syntax": "Python 语法错误，请检查代码中的行号和缩进。",
    "python_dependency": "Python 使用了未开放的依赖；本版仅支持已列出的标准库。",
    "python_interface": "Python 必须定义 evaluate(context, parameters, state) 并返回 JSON 对象。",
    "python_permission": "Python 尝试访问未授权的文件、网络、进程或系统服务，运行已拒绝。",
    "python_runtime": "Python 执行发生错误；未产生可提交结果。",
    "python_output": "Python 输出不是有效的有限 JSON 对象；未产生可提交结果。",
    "python_output_limit": "Python 输出或日志超过限制，子进程已终止。",
    "python_timeout": "Python 超过运行时限，子进程已终止。",
    "python_memory": "Python 超过配置的内存监督阈值，子进程已终止。",
    "python_sandbox_unavailable": "Python 的操作系统保护未通过自检，本次没有退回不受保护的运行。",
    "python_runtime_unavailable": "当前运行方式没有可核验的独立 Python 解释器，受控 Python 暂不可运行。",
    "python_monitor_unavailable": "Python 资源监督不可用，本次未继续执行。",
}


def _blocked(code):
    return ResearchBlocked(code, ERROR_MESSAGES[code])


def _string_json_size(value, remaining, code, deadline):
    if len(value) + 2 > remaining:
        raise _blocked(code)
    if len(value) <= 65536:
        try:
            size = len(json.encoder.encode_basestring(value).encode("utf-8"))
        except UnicodeError:
            raise _blocked(code) from None
        if size > remaining:
            raise _blocked(code)
        return size
    size = 2
    # Bound the temporary allocation even for a giant string whose control
    # characters expand sixfold. Normal short market fields take one chunk.
    for offset in range(0, len(value), 65536):
        if deadline is not None and continuous_seconds() > deadline:
            raise _blocked("python_timeout")
        try:
            size += len(json.encoder.encode_basestring(value[offset:offset + 65536]).encode("utf-8")) - 2
        except UnicodeError:
            raise _blocked(code) from None
        if size > remaining:
            raise _blocked(code)
    return size


def _json_bytes(value, *, maximum=MAX_INPUT_BYTES, max_items=MAX_JSON_ITEMS,
                code="python_input", deadline=None, statistics=None, allow_frozen=False):
    """Reject coercions, custom objects and huge/deep trees before encoding."""
    # Iterator frames use memory proportional to depth, not the width of a
    # market-sized list/dict. Active ancestors also reject cycles immediately.
    stack = [(iter((value,)), 0, None)]
    ancestors = set()
    count = 0
    encoded_size = 0
    while stack:
        iterator, depth, identity = stack[-1]
        try:
            item = next(iterator)
        except StopIteration:
            stack.pop()
            if identity is not None:
                ancestors.remove(identity)
            continue
        count += 1
        if count > max_items or depth > MAX_JSON_DEPTH:
            raise _blocked(code)
        if deadline is not None and count % 4096 == 0 and continuous_seconds() > deadline:
            raise _blocked("python_timeout")
        kind = type(item)
        if kind is dict or (allow_frozen and kind is FrozenDict):
            if len(item) > max_items - count or id(item) in ancestors:
                raise _blocked(code)
            encoded_size += 2 + max(0, len(item) - 1)  # braces and commas
            for index, key in enumerate(item):
                if type(key) is not str:
                    raise _blocked(code)
                encoded_size += _string_json_size(key, maximum - encoded_size - 1, code, deadline) + 1
                if encoded_size > maximum:
                    raise _blocked(code)
                if deadline is not None and index % 4096 == 0 and continuous_seconds() > deadline:
                    raise _blocked("python_timeout")
            ancestors.add(id(item))
            stack.append((iter(item.values()), depth + 1, id(item)))
        elif kind is list or (allow_frozen and kind is FrozenList):
            if len(item) > max_items - count or id(item) in ancestors:
                raise _blocked(code)
            encoded_size += 2 + max(0, len(item) - 1)
            ancestors.add(id(item))
            stack.append((iter(item), depth + 1, id(item)))
        elif kind is str:
            encoded_size += _string_json_size(item, maximum - encoded_size, code, deadline)
        elif kind is float:
            if not math.isfinite(item):
                raise _blocked(code)
            encoded_size += len(repr(item))
        elif kind is int:
            if item.bit_length() > 1024:
                raise _blocked(code)
            encoded_size += len(str(item))
        elif kind is bool:
            encoded_size += 4 if item else 5
        elif item is None:
            encoded_size += 4
        else:
            raise _blocked(code)
        # Include escaping, numeric spellings and structure before allocating
        # the final JSON string; a wide numeric/control-character payload must
        # not grow far beyond the input budget in the host encoder.
        if encoded_size > maximum:
            raise _blocked(code)
    try:
        def immutable_container(item):
            # Encode one internal container at a time, without materializing a
            # second full market window.  Arbitrary mappings/tuples stay invalid.
            if allow_frozen and type(item) is FrozenDict:
                return dict(item.items())
            if allow_frozen and type(item) is FrozenList:
                return list(item)
            raise TypeError("unsupported JSON object")
        data = json.dumps(value, ensure_ascii=False, allow_nan=False,
                          sort_keys=True, separators=(",", ":"),
                          default=immutable_container if allow_frozen else None).encode("utf-8")
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise _blocked(code) from None
    if len(data) > maximum:
        raise _blocked(code)
    if deadline is not None and continuous_seconds() > deadline:
        raise _blocked("python_timeout")
    if statistics is not None:
        statistics.update(json_items=count, input_bytes=len(data))
    return data


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _profile(stdlib):
    # JSON string quoting is also valid for these Scheme string literals.
    path = json.dumps(str(stdlib), ensure_ascii=True)
    return ("(version 1)\n(deny default)\n(allow file-read-metadata)\n"
            f"(allow file-read* (subpath {path}) "
            '(subpath "/System/Library") (subpath "/usr/lib") '
            '(literal "/dev/null") (literal "/dev/urandom"))\n'
            "(allow sysctl-read)\n")


class _RusageInfoV0(ctypes.Structure):
    # macOS SDK sys/resource.h: struct rusage_info_v0.
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64) for name in (
            "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups",
            "pageins", "wired_size", "resident_size", "phys_footprint",
            "proc_start_abstime", "proc_exit_abstime",
        )
    ]


def _rss_reader():
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        query = lib.proc_pid_rusage
        query.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        query.restype = ctypes.c_int

        def read(pid):
            info = _RusageInfoV0()
            if query(pid, 0, ctypes.byref(info)) != 0:
                raise OSError(ctypes.get_errno(), "RSS query failed")
            return int(info.resident_size)

        if read(os.getpid()) <= 0:
            raise ValueError("RSS unavailable")
        return read
    except (AttributeError, OSError, ValueError):
        raise _blocked("python_monitor_unavailable") from None


def _terminate(child):
    if child.poll() is None:
        try:
            # Give the trusted guardian a chance to reap its executor.  It has
            # no user code and checks this signal at most every 50 milliseconds.
            # In task mode the process group is the caller's, never our target.
            child.terminate()
        except ProcessLookupError:
            pass
    try:
        child.wait(timeout=2)
    except subprocess.TimeoutExpired:
        raise _blocked("python_monitor_unavailable") from None


@contextmanager
def _task_termination_cleanup(enabled):
    """A worker's normal TERM waits for helper cleanup before the task exits."""
    installed = enabled and threading.current_thread() is threading.main_thread() and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    if installed:
        def interrupted(signum, _frame):
            raise SystemExit(128 + signum)
        signal.signal(signal.SIGTERM, interrupted)
    try:
        yield
    finally:
        if installed:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _guarded_pid(child, descriptor, deadline):
    """No request bytes are sent until kernel lifecycle watches are ready."""
    value = bytearray()
    with selectors.DefaultSelector() as selector:
        os.set_blocking(descriptor, False)
        selector.register(descriptor, selectors.EVENT_READ)
        while b"\n" not in value:
            if continuous_seconds() >= deadline:
                raise _blocked("python_timeout")
            for _, _ in selector.select(RSS_POLL_SECONDS):
                part = os.read(descriptor, 32)
                if not part or len(value) + len(part) > 32:
                    raise _blocked("python_monitor_unavailable")
                value.extend(part)
            if child.poll() is not None and b"\n" not in value:
                raise _blocked("python_monitor_unavailable")
    try:
        text = value.decode("ascii")
        pid = int(text[:-1])
        if not text.endswith("\n") or not text[:-1].isdigit() or pid <= 1 or pid in (child.pid, os.getpid()):
            raise ValueError("invalid evaluator identity")
        return pid
    except (ValueError, UnicodeError):
        raise _blocked("python_monitor_unavailable") from None


@contextmanager
def _evaluator_rss_reader(evaluator_pid, read_rss):
    """Distinguish an exited evaluator from an unavailable live-process RSS.

    Register before sending input, while the evaluator is waiting for it.
    The kernel event remains bound to that process even after its guardian
    reaps it; a reused PID cannot be mistaken for the original evaluator.
    """
    try:
        with closing(select.kqueue()) as queue:
            queue.control([select.kevent(evaluator_pid, filter=select.KQ_FILTER_PROC,
                flags=select.KQ_EV_ADD | select.KQ_EV_ENABLE | select.KQ_EV_ONESHOT,
                fflags=select.KQ_NOTE_EXIT)], 0, 0)
            exited = False

            def read(_guardian_pid):
                nonlocal exited
                if exited:
                    return 0
                try:
                    return read_rss(evaluator_pid)
                except OSError:
                    events = queue.control(None, 1, 0)
                    if any(event.ident == evaluator_pid and event.fflags & select.KQ_NOTE_EXIT
                           for event in events):
                        exited = True
                        return 0
                    raise

            yield read
    except OSError:
        raise _blocked("python_monitor_unavailable") from None


def _exchange(child, request, *, deadline, memory_bytes, output_bytes, read_rss):
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    capacities = {"stdout": output_bytes + ENVELOPE_BYTES, "stderr": LOG_BYTES}
    # The header and the already encoded input are separate views. Joining them
    # would needlessly allocate another complete market-sized byte string.
    parts = tuple(memoryview(part) for part in request)
    part_index, cursor = 0, 0
    peak_rss = 0
    with selectors.DefaultSelector() as selector:
        for stream, label, event in (
            (child.stdin, "stdin", selectors.EVENT_WRITE),
            (child.stdout, "stdout", selectors.EVENT_READ),
            (child.stderr, "stderr", selectors.EVENT_READ),
        ):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, event, label)
        while selector.get_map():
            if continuous_seconds() > deadline:
                raise _blocked("python_timeout")
            if child.poll() is None:
                try:
                    rss = read_rss(child.pid)
                    peak_rss = max(peak_rss, rss)
                    if rss > memory_bytes:
                        raise _blocked("python_memory")
                except OSError:
                    if child.poll() is None:
                        raise _blocked("python_monitor_unavailable") from None
            for key, _ in selector.select(RSS_POLL_SECONDS):
                stream, label = key.fileobj, key.data
                if label == "stdin":
                    try:
                        part = parts[part_index]
                        cursor += os.write(stream.fileno(), part[cursor:cursor + 65536])
                        if cursor >= len(part):
                            part_index += 1
                            cursor = 0
                    except BlockingIOError:
                        continue
                    except (BrokenPipeError, OSError):
                        part_index = len(parts)
                    if part_index >= len(parts):
                        selector.unregister(stream)
                        stream.close()
                else:
                    try:
                        chunk = os.read(stream.fileno(), 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(stream)
                        stream.close()
                        continue
                    buffers[label].extend(chunk)
                    if len(buffers[label]) > capacities[label]:
                        raise _blocked("python_output_limit")
        # A user can close both outputs and keep running. EOF is not completion.
        while child.poll() is None:
            if continuous_seconds() > deadline:
                raise _blocked("python_timeout")
            try:
                rss = read_rss(child.pid)
                peak_rss = max(peak_rss, rss)
                if rss > memory_bytes:
                    raise _blocked("python_memory")
            except OSError:
                if child.poll() is None:
                    raise _blocked("python_monitor_unavailable") from None
            try:
                child.wait(timeout=RSS_POLL_SECONDS)
            except subprocess.TimeoutExpired:
                pass
    return buffers, peak_rss


def run_python(source, context, parameters=None, state=None, *, timeout_seconds=None,
               memory_mb=None, output_bytes=1_000_000, operation="evaluate", resource_profile="standard"):
    """Evaluate one registered time slice in a fresh, restricted child.

    Business dates, securities, lots and target bounds are validated by the
    common v0.4 engine. This boundary validates JSON and enforces OS/limits.
    """
    if type(resource_profile) is not str or resource_profile not in RESOURCE_PROFILES:
        raise _blocked("python_limits")
    limits = RESOURCE_PROFILES[resource_profile]
    timeout_seconds = limits["timeout_seconds"] if timeout_seconds is None else timeout_seconds
    memory_mb = limits["memory_mb"] if memory_mb is None else memory_mb
    if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
            or not 0.05 <= timeout_seconds <= 600
            or type(memory_mb) is not int or not 32 <= memory_mb <= 8192
            or type(output_bytes) is not int or not 1024 <= output_bytes <= 16 * 1024 * 1024):
        raise _blocked("python_limits")
    if type(operation) is not str or operation not in {"evaluate", "validate"}:
        raise _blocked("python_input")
    if type(source) is not str or not source.strip() or type(context) is not dict:
        raise _blocked("python_input")
    try:
        source_bytes = source.encode("utf-8")
    except UnicodeError:
        raise _blocked("python_input") from None
    if len(source_bytes) > MAX_SOURCE_BYTES:
        raise _blocked("python_input")
    parameters = {} if parameters is None else parameters
    state = {} if state is None else state
    if type(parameters) is not dict or type(state) is not dict:
        raise _blocked("python_input")
    started_at = datetime.now(timezone.utc).isoformat()
    started = continuous_seconds()
    deadline = started + timeout_seconds
    input_statistics = {}
    input_value = {"context": context, "parameters": parameters, "state": state}
    protocol = market_wire.PROTOCOL if resource_profile == "market" else PROTOCOL_VERSION
    wire_limits = None
    def check_deadline():
        if continuous_seconds() > deadline:
            raise _blocked("python_timeout")
    if resource_profile == "market":
        wire_limits = {"logical_bytes": limits["input_bytes"], "json_items": limits["json_items"],
                       "wire_bytes": market_wire.WIRE_LIMIT, "frame_bytes": market_wire.FRAME_LIMIT,
                       "depth": MAX_JSON_DEPTH}
        try:
            def cached_row(value):
                if type(value) is not FrozenDict:
                    return None
                metrics = cached_row_json_metrics(value)
                if metrics is None:
                    return None
                return canonical_row_chunks(value), metrics
            wire_parts, input_statistics = market_wire.prepare(input_value, wire_limits,
                dict_types=(dict, FrozenDict), list_types=(list, FrozenList), check=check_deadline, cached=cached_row)
        except ResearchBlocked:
            raise
        except (market_wire.WireError, ValueError, TypeError, UnicodeError):
            raise _blocked("python_input") from None
        input_hash = input_statistics["input_sha256"]
    else:
        input_data = _json_bytes(input_value, maximum=limits["input_bytes"], max_items=limits["json_items"],
                                 deadline=deadline, statistics=input_statistics, allow_frozen=True)
        input_hash = hashlib.sha256(input_data).hexdigest()
    # Even compilation of user-controlled source belongs behind the OS/limits
    # boundary: pathological syntax trees must not consume the host's resources.
    if sys.platform != "darwin" or getattr(sys, "frozen", False):
        raise _blocked("python_runtime_unavailable")
    if not clock_info()["includes_suspend"]:
        raise _blocked("python_monitor_unavailable")
    executable = Path(sys.executable).resolve()
    child_path = Path(__file__).with_name("v04_python_child.py").resolve()
    stdlib = Path(sysconfig.get_path("stdlib")).resolve()
    if (not executable.is_file() or not child_path.is_file() or not stdlib.is_dir()
            or stdlib in (Path("/"), Path.home(), Path(__file__).resolve().parent)):
        raise _blocked("python_runtime_unavailable")
    profile = _profile(stdlib)
    helper_hash = hashlib.sha256(child_path.read_bytes()).hexdigest()
    wire_path = child_path.with_name("v04_python_wire.py")
    wire_helper_hash = hashlib.sha256(wire_path.read_bytes()).hexdigest()
    header = _json_bytes({
        "protocol": protocol, "operation": operation, "source": source, "profile": profile,
        "limits": {"cpu_seconds": math.ceil(timeout_seconds) + 1,
                   "output_bytes": output_bytes, "input_bytes": limits["input_bytes"]},
        **({"wire_limits": wire_limits, "wire_expected": input_statistics} if wire_limits else {}),
    }, deadline=deadline)
    if wire_limits:
        if len(header) > market_wire.HEADER_LIMIT:
            raise _blocked("python_input")
        request = (market_wire.MAGIC, len(header).to_bytes(4, "big"), header, *wire_parts)
    else:
        request = (memoryview(header)[:-1], b",", memoryview(input_data)[1:])
    request_bytes = sum(len(part) for part in request)
    if not wire_limits and request_bytes > limits["input_bytes"]:
        raise _blocked("python_input")
    read_rss = _rss_reader()
    preparation_seconds = continuous_seconds() - started
    if continuous_seconds() > deadline:
        raise _blocked("python_timeout")
    child = None
    buffers = None
    ready_read = ready_write = None
    inherits_task_group = "--task" in sys.argv and os.getpgrp() == os.getpid()
    try:
        with _task_termination_cleanup(inherits_task_group), tempfile.TemporaryDirectory(prefix="lqw-v04-python-") as scratch:
            ready_read, ready_write = os.pipe()
            child = subprocess.Popen(
                [str(executable), "-I", "-S", "-B", str(child_path), "--supervised",
                 str(os.getpid()), repr(deadline), str(ready_write)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=scratch, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TZ": "UTC"},
                close_fds=True, pass_fds=(ready_write,), start_new_session=not inherits_task_group,
            )
            child._lqw_inherits_task_group = inherits_task_group
            os.close(ready_write); ready_write = None
            evaluator_pid = _guarded_pid(child, ready_read, deadline)
            os.close(ready_read); ready_read = None
            with _evaluator_rss_reader(evaluator_pid, read_rss) as evaluator_rss:
                buffers, peak_rss = _exchange(
                    child, request, deadline=deadline,
                    memory_bytes=memory_mb * 1024 * 1024, output_bytes=output_bytes,
                    read_rss=evaluator_rss,
                )
            returncode = child.returncode
    except ResearchBlocked:
        raise
    except (OSError, ValueError, subprocess.SubprocessError):
        raise _blocked("python_runtime_unavailable") from None
    finally:
        for descriptor in (ready_read, ready_write):
            if descriptor is not None:
                os.close(descriptor)
        if child is not None:
            _terminate(child)
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
    if returncode != 0:
        if returncode in (-signal.SIGXCPU, -signal.SIGKILL, -signal.SIGALRM, 124,
                          128 + signal.SIGXCPU, 128 + signal.SIGKILL, 128 + signal.SIGALRM):
            raise _blocked("python_timeout")
        raise _blocked("python_runtime")
    if (hashlib.sha256(child_path.read_bytes()).hexdigest() != helper_hash
            or hashlib.sha256(wire_path.read_bytes()).hexdigest() != wire_helper_hash):
        raise _blocked("python_runtime_unavailable")
    try:
        envelope = json.loads(bytes(buffers["stdout"]).decode("utf-8"),
                              object_pairs_hook=_unique_object,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _blocked("python_output") from None
    if type(envelope) is not dict or envelope.get("protocol") != protocol:
        raise _blocked("python_output")
    if envelope.get("status") == "error":
        code = envelope.get("code")
        raise _blocked(code if code in ERROR_MESSAGES else "python_runtime")
    if (set(envelope) != {"protocol", "status", "output", "protection"}
            or envelope.get("status") != "ok" or type(envelope.get("output")) is not dict
            or envelope.get("protection") != "seatbelt_active_selfcheck_passed"):
        raise _blocked("python_output")
    output_data = _json_bytes(envelope["output"], maximum=output_bytes, code="python_output")
    return {
        "output": envelope["output"],
        "logs": bytes(buffers["stderr"]).decode("utf-8", errors="replace"),
        "provenance": {
            "protocol": protocol,
            "operation": operation,
            "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
            "input_sha256": input_hash,
            "output_sha256": hashlib.sha256(output_data).hexdigest(),
            "helper_sha256": helper_hash,
            "wire_helper_sha256": wire_helper_hash,
            "python": platform.python_version(),
            "executable": str(executable),
            "os": platform.platform(),
            "architecture": platform.machine(),
            "dependencies": {"stdlib": platform.python_version()},
            "allowed_imports": list(ALLOWED_IMPORTS),
            "lifecycle_guard": "macos_kqueue_owner_exit_and_continuous_deadline",
            "process_group": "inherited_task_group" if inherits_task_group else "private_helper_group",
            "executor_wall_alarm": True,
            "profile_version": PROFILE_VERSION,
            "profile_sha256": hashlib.sha256(profile.encode()).hexdigest(),
            "sandbox": "macOS Seatbelt; deprecated API; per-run selfcheck",
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_seconds": continuous_seconds() - started,
            "input_preparation_seconds": preparation_seconds,
            "resource_profile": resource_profile,
            "resource_profile_version": limits["version"],
            "input_bytes": input_statistics["input_bytes"],
            "input_json_items": input_statistics["json_items"],
            "request_bytes": request_bytes,
            "input_bytes_limit": limits["input_bytes"],
            "input_json_items_limit": limits["json_items"],
            **({"wire_sha256": input_statistics["wire_sha256"],
                "wire_bytes": input_statistics["wire_bytes"], "wire_frames": input_statistics["wire_frames"],
                "wire_expanded_bytes": input_statistics["wire_expanded_bytes"],
                "wire_expanded_bytes_limit": limits["input_bytes"] + market_wire.FRAME_OVERHEAD_LIMIT,
                "wire_bytes_limit": market_wire.WIRE_LIMIT, "wire_frame_bytes_limit": market_wire.FRAME_LIMIT,
                "wire_codec": "zlib-independent-canonical-json-frames-v2",
                "mutable_containers": "independent plain dict/list; bounded immutable str pooling"} if wire_limits else {}),
            "peak_rss_sampled_bytes": peak_rss,
            "memory_limit_mb": memory_mb,
            "memory_enforcement": "parent RSS sampling; not an instantaneous kernel limit",
            "rss_poll_seconds": RSS_POLL_SECONDS,
            "timeout_seconds": timeout_seconds,
            "timeout_scope": ("bounded input validation/encoding frames plus child; deadline checked between frames and by guardian"
                              if wire_limits else "input validation/encoding plus child; encoding is checked before/after, child every poll"),
            "elapsed_clock": clock_info(),
            "output_bytes_limit": output_bytes,
            "log_bytes_limit": LOG_BYTES,
            "cwd": "per-invocation empty temporary directory; no file writes allowed",
            "working_directory": scratch,
            "environment_keys": ["LANG", "PATH", "TZ"],
            "extra_fds_inherited": False,
            "default_random_seed": 0,
            "wall_clock_hidden": False,
            "malicious_python_safety_guaranteed": False,
        },
    }


def check_python_source(source, *, timeout_seconds=5, memory_mb=256):
    """Compile and inspect an entrypoint in the same protected child.

    Imports, decorators, assignments and all other user top-level statements
    remain unexecuted. This is not a business-result or dependency validation.
    """
    return run_python(source, {}, timeout_seconds=timeout_seconds,
                      memory_mb=memory_mb, operation="validate")
