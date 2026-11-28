"""Trusted, standalone helper. It must never import the lqw application.

Start with an isolated interpreter; warm up approved stdlib modules; set limits
and Seatbelt before compiling or evaluating any user-controlled Python source.
"""
from __future__ import annotations

import ast
import bisect
import builtins
import collections
import collections.abc
import ctypes
import decimal
import errno
try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]
import functools
import hashlib
import heapq
import itertools
import importlib.util
import json
import math
import operator
import os
import random
try:
    import resource
except ImportError:
    resource = None  # type: ignore[assignment]
import select
import signal
import socket
import statistics
import sys

# Loaded only from the adjacent trusted application file, before Seatbelt.
# The caller records and rechecks this file's digest alongside this helper.
_wire_spec = importlib.util.spec_from_file_location("_lqw_trusted_wire", os.path.join(os.path.dirname(__file__), "v04_python_wire.py"))
_wire = importlib.util.module_from_spec(_wire_spec)
_wire_spec.loader.exec_module(_wire)


PROTOCOL = "lqw-python-json-v1"
MAX_INPUT = 768 * 1024 * 1024
MAX_DEPTH = 48
MAX_ITEMS = 1_000_000
ALLOWED = {
    "bisect", "collections", "collections.abc", "decimal", "functools",
    "heapq", "itertools", "math", "operator", "random", "statistics",
}
_original_import = builtins.__import__
_protocol_stdout = sys.stdout


def _continuous_clock():
    """Same suspend-aware clock as the caller, without importing the app."""
    library = ctypes.CDLL(None)
    class Timebase(ctypes.Structure):
        _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]
    info = Timebase()
    library.mach_timebase_info.argtypes = [ctypes.POINTER(Timebase)]
    library.mach_timebase_info.restype = ctypes.c_int
    function = library.mach_continuous_time
    function.argtypes = []
    function.restype = ctypes.c_uint64
    if library.mach_timebase_info(ctypes.byref(info)) != 0 or not info.numer or not info.denom:
        raise ValueError("continuous clock unavailable")
    ratio = info.numer / info.denom / 1_000_000_000
    return lambda: function() * ratio


def _emit_response():
    response = _run()
    _protocol_stdout.write(json.dumps(response, ensure_ascii=False, allow_nan=False,
                                     sort_keys=True, separators=(",", ":")))
    _protocol_stdout.flush()


def _supervised(owner, deadline, ready_fd):
    """Trusted guardian, never an executor of user code.

    The direct child owns the original input/output pipes.  A kernel exit
    event or continuous deadline makes this guardian kill and reap that child,
    even when user code holds the GIL or blocks without consuming CPU.  The
    child PID cannot be recycled before this guardian reaps it.
    """
    child = None
    queue = None
    stopped = False
    def stop(*_):
        nonlocal stopped
        stopped = True
    try:
        clock = _continuous_clock()
        if (owner <= 1 or owner != os.getppid() or ready_fd < 3
                or not math.isfinite(deadline) or not 0 < deadline - clock() <= 602):
            raise ValueError("invalid lifecycle contract")
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        queue = select.kqueue()
        queue.control([select.kevent(owner, filter=select.KQ_FILTER_PROC,
            flags=select.KQ_EV_ADD | select.KQ_EV_ENABLE | select.KQ_EV_ONESHOT,
            fflags=select.KQ_NOTE_EXIT)], 0, 0)
        # The owner may disappear between interpreter startup and registration.
        if stopped or os.getppid() != owner:
            raise ValueError("owner exited")
        child = os.fork()
        if child == 0:
            queue.close()
            os.close(ready_fd)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline - clock()))
            try:
                _emit_response()
            finally:
                os._exit(0)
        queue.control([select.kevent(child, filter=select.KQ_FILTER_PROC,
            flags=select.KQ_EV_ADD | select.KQ_EV_ENABLE | select.KQ_EV_ONESHOT,
            fflags=select.KQ_NOTE_EXIT)], 0, 0)
        os.write(ready_fd, (str(child) + "\n").encode("ascii"))
        os.close(ready_fd); ready_fd = -1
        # Only the executor retains pipes, so EOF remains meaningful.
        for descriptor in (0, 1, 2):
            os.close(descriptor)
        while True:
            ended, status = os.waitpid(child, os.WNOHANG)
            if ended:
                child = None
                if os.WIFEXITED(status):
                    return os.WEXITSTATUS(status)
                if os.WIFSIGNALED(status):
                    return 128 + os.WTERMSIG(status)
                return 1
            remaining = deadline - clock()
            if stopped or remaining <= 0:
                break
            events = queue.control(None, 2, min(0.05, remaining))
            if any(event.ident == owner and event.fflags & select.KQ_NOTE_EXIT for event in events):
                break
        return 124
    except BaseException:
        return 125
    finally:
        if child not in (None, 0):
            # Even an already exited child is still our unreaped process here.
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                os.waitpid(child, 0)
            except ChildProcessError:
                pass
        if ready_fd >= 3:
            os.close(ready_fd)
        if queue is not None:
            queue.close()
        # The creating process may be dying concurrently and cannot reliably
        # run TemporaryDirectory.__exit__.  User execution could not write
        # here; remove only our empty, specifically named scratch directory.
        try:
            scratch = os.getcwd()
            if os.path.basename(scratch).startswith("lqw-v04-python-"):
                os.rmdir(scratch)
        except OSError:
            pass


class HelperError(Exception):
    def __init__(self, code):
        self.code = code


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    if level != 0 or name not in ALLOWED:
        raise HelperError("python_dependency")
    return _original_import(name, globals, locals, fromlist, level)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


def _strict_bytes(value, limit):
    stack = [(value, 0)]
    count = 0
    estimated = 0
    while stack:
        item, depth = stack.pop()
        count += 1
        if count > MAX_ITEMS or depth > MAX_DEPTH:
            raise HelperError("python_output")
        kind = type(item)
        if kind is dict:
            if len(item) > MAX_ITEMS - count:
                raise HelperError("python_output")
            for key, child in item.items():
                if type(key) is not str:
                    raise HelperError("python_output")
                estimated += len(key.encode("utf-8"))
                stack.append((child, depth + 1))
        elif kind is list:
            if len(item) > MAX_ITEMS - count:
                raise HelperError("python_output")
            stack.extend((child, depth + 1) for child in item)
        elif kind is str:
            estimated += len(item.encode("utf-8"))
        elif kind is float:
            if not math.isfinite(item):
                raise HelperError("python_output")
        elif kind is int:
            if item.bit_length() > 1024:
                raise HelperError("python_output")
        elif item is not None and kind is not bool:
            raise HelperError("python_output")
        if estimated > limit:
            raise HelperError("python_output_limit")
    data = json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(data) > limit:
        raise HelperError("python_output_limit")
    return data


def _apply_limits(limits):
    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY or soft > 1_048_576:
        soft = 1_048_576
    os.closerange(3, int(soft))
    for category, value in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_CPU, int(limits["cpu_seconds"])),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_NOFILE, 32),
    ):
        resource.setrlimit(category, (value, value))
    for fd in range(3, 32):
        try:
            fcntl.fcntl(fd, fcntl.F_GETFD)
        except OSError as exc:
            if exc.errno == errno.EBADF:
                continue
            raise
        raise HelperError("python_sandbox_unavailable")


def _must_deny(operation):
    try:
        value = operation()
    except PermissionError:
        return
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EACCES):
            return
        raise HelperError("python_sandbox_unavailable") from None
    if hasattr(value, "close"):
        value.close()
    elif type(value) is int:
        os.close(value)
    raise HelperError("python_sandbox_unavailable")


def _sandbox(profile):
    # All dynamic library loading needed by the trusted probes precedes lockdown.
    library = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
    initialize = library.sandbox_init
    initialize.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p)]
    initialize.restype = ctypes.c_int
    system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    lookup = system.bootstrap_look_up
    lookup.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32)]
    lookup.restype = ctypes.c_int
    bootstrap_port = ctypes.c_uint32.in_dll(system, "bootstrap_port").value
    error = ctypes.c_char_p()
    if initialize(profile.encode("utf-8"), 0, ctypes.byref(error)) != 0:
        raise HelperError("python_sandbox_unavailable")
    _must_deny(lambda: open("/etc/passwd", "rb"))
    # Open-only test; no write/create/truncate, even if a faulty profile allows it.
    _must_deny(lambda: os.open(__file__, os.O_WRONLY))
    _must_deny(lambda: socket.create_connection(("127.0.0.1", 9), timeout=0.1))
    try:
        pid = os.fork()
    except PermissionError:
        pass
    else:
        if pid == 0:
            os._exit(91)
        os.waitpid(pid, 0)
        raise HelperError("python_sandbox_unavailable")
    # Service-name lookup does not query or reveal any keychain item.
    for service in (b"com.apple.securityd", b"com.apple.SecurityServer"):
        port = ctypes.c_uint32()
        # BOOTSTRAP_NOT_PRIVILEGED (1100), not merely an unknown service (1102).
        if lookup(bootstrap_port, service, ctypes.byref(port)) != 1100:
            raise HelperError("python_sandbox_unavailable")


class _CheckedFields(dict):
    def __init__(self, value, area, allowed):
        super().__init__(value)
        self.area, self.allowed = area, allowed

    def _check(self, key):
        if self.area + '.' + str(key) not in self.allowed:
            raise HelperError('python_data_requirement')

    def __getitem__(self, key):
        self._check(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        self._check(key)
        return super().get(key, default)

    def __contains__(self, key):
        self._check(key)
        return super().__contains__(key)


def _checked_context(context):
    fields = context.pop('_lqw_allowed_fields', None)
    if fields is None:
        return context
    allowed = frozenset(fields)
    for area in ('current', 'membership', 'security_metadata', 'history'):
        for sid, value in context.get(area, {}).items():
            context[area][sid] = ([_CheckedFields(row, area, allowed) for row in value] if area == 'history'
                                  else _CheckedFields(value, area, allowed) if value is not None else None)
    return context


def _run():
    protocol = PROTOCOL
    try:
        prefix = _wire.read_exact(sys.stdin.buffer, len(_wire.MAGIC))
        if prefix == _wire.MAGIC:
            protocol = _wire.PROTOCOL
            header_size = int.from_bytes(_wire.read_exact(sys.stdin.buffer, 4), "big")
            if not 0 < header_size <= _wire.HEADER_LIMIT:
                raise _wire.WireError("header limit")
            request = json.loads(_wire.read_exact(sys.stdin.buffer, header_size), object_pairs_hook=_object,
                parse_constant=lambda _: (_ for _ in ()).throw(_wire.WireError("nonfinite")))
            if (type(request) is not dict or set(request) != {"protocol", "operation", "source", "profile", "limits", "wire_limits", "wire_expected"}
                    or request["protocol"] != protocol
                    or request["limits"]["input_bytes"] != request["wire_limits"]["logical_bytes"]):
                raise _wire.WireError("invalid header")
            _wire._limits(request["wire_limits"])
            _apply_limits(request["limits"])
            _sandbox(request["profile"])
            payload = _wire.decode(sys.stdin.buffer, request["wire_limits"], request["wire_expected"])
            if (type(payload) is not dict or set(payload) != {"context", "parameters", "state"}
                    or any(type(value) is not dict for value in payload.values())):
                raise _wire.WireError("invalid input envelope")
            request.update(payload)
            del payload
        else:
            raw = prefix + sys.stdin.buffer.read(MAX_INPUT + 1 - len(prefix))
            if len(raw) > MAX_INPUT:
                raise HelperError("python_input")
            request = json.loads(raw, object_pairs_hook=_object,
                                 parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
            raw_size = len(raw)
            del raw  # A decoded standard input does not retain its raw copy.
            if (request.get("protocol") != PROTOCOL
                    or raw_size > request["limits"]["input_bytes"]
                    or request["limits"]["input_bytes"] > MAX_INPUT):
                raise HelperError("python_input")
            _apply_limits(request["limits"])
            _sandbox(request["profile"])
    except _wire.WireError:
        return {"protocol": protocol, "status": "error", "code": "python_input"}
    except BaseException:
        # No user source has been compiled/executed on this path.
        return {"protocol": protocol, "status": "error", "code": "python_sandbox_unavailable"}
    try:
        code = compile(request["source"], "<registered-v04-python>", "exec", dont_inherit=True)
        if request.get("operation") == "validate":
            tree = ast.parse(request["source"], filename="<registered-v04-python>", mode="exec")
            definitions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "evaluate"]
            if len(definitions) != 1:
                raise HelperError("python_interface")
            entry = definitions[0]
            positional = len(entry.args.posonlyargs) + len(entry.args.args)
            required = positional - len(entry.args.defaults)
            if (required > 3 or (positional < 3 and entry.args.vararg is None)
                    or any(default is None for default in entry.args.kw_defaults)):
                raise HelperError("python_interface")
            return {"protocol": protocol, "status": "ok",
                    "output": {"validation": "syntax_and_entrypoint_definition", "entrypoint": "evaluate",
                               "entrypoint_line": entry.lineno, "top_level_executed": False},
                    "protection": "seatbelt_active_selfcheck_passed"}
        random.seed(0)
        user_builtins = dict(vars(builtins))
        user_builtins["__import__"] = _import
        namespace = {"__builtins__": user_builtins, "__name__": "registered_user_code"}
        sys.stdout = sys.stderr
        exec(code, namespace)
        evaluate = namespace.get("evaluate")
        if not callable(evaluate):
            raise HelperError("python_interface")
        result = evaluate(_checked_context(request["context"]), request["parameters"], request["state"])
        if type(result) is not dict:
            raise HelperError("python_interface")
        try:
            _strict_bytes(result, request["limits"]["output_bytes"])
        except (ValueError, TypeError, OverflowError, RecursionError, UnicodeError):
            raise HelperError("python_output") from None
        return {"protocol": protocol, "status": "ok", "output": result,
                "protection": "seatbelt_active_selfcheck_passed"}
    except HelperError as exc:
        code = exc.code
    except (SyntaxError, IndentationError):
        code = "python_syntax"
    except (ImportError, ModuleNotFoundError):
        code = "python_dependency"
    except PermissionError:
        code = "python_permission"
    except MemoryError:
        code = "python_memory"
    except BaseException:
        code = "python_runtime"
    return {"protocol": protocol, "status": "error", "code": code}


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--supervised":
        os._exit(_supervised(int(sys.argv[2]), float(sys.argv[3]), int(sys.argv[4])))
    # No user source is accepted without the guardian lifecycle contract.
    os._exit(125)
