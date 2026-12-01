"""Double-click launcher, explicit worker entry and offline diagnostics."""
from __future__ import annotations

import argparse
import ctypes
from . import _filelock as fcntl
import importlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from .store import Store, MIN_SQLITE, canonical


def default_workspace():
    return Path.home() / "Library/Application Support/LocalQuantWorkbench/workspaces/default"


def environment_report(root, *, imports=True):
    root = Path(root).expanduser().resolve()
    checks = []
    def check(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
    check("原生 Apple Silicon", platform.system() == "Darwin" and platform.machine() == "arm64", platform.platform())
    os_version = platform.mac_ver()[0]
    check("macOS 13 或更新", bool(os_version) and int(os_version.split(".")[0]) >= 13, os_version)
    check("CPython 3.14.8 常规 GIL", sys.version_info[:3] == (3, 14, 8) and not bool(__import__("sysconfig").get_config_var("Py_GIL_DISABLED")), platform.python_version())
    check("SQLite WAL 修复版本", sqlite3.sqlite_version_info >= MIN_SQLITE, sqlite3.sqlite_version)
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    check("Chrome", chrome.is_file(), str(chrome))
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryFile(dir=root) as stream:
            stream.write(b"write-check")
        check("工作区可写", True, str(root))
    except OSError:
        check("工作区可写", False, str(root))
    disk = shutil.disk_usage(root if root.exists() else root.parent)
    check("可用磁盘至少 1 GiB", disk.free >= 1024**3, f"{disk.free // 1024**3} GiB；真实全历史所需空间另验")
    if imports:
        for module in ("ssl", "sqlite3", "fastapi", "pydantic", "polars", "pyarrow", "numpy", "scipy", "arch", "statsmodels", "httpx", "akshare"):
            try:
                loaded = importlib.import_module(module)
                detail = getattr(loaded, "__version__", getattr(loaded, "OPENSSL_VERSION", "ok"))
                check(module, True, detail)
            except Exception:
                check(module, False, "核心库导入失败")
    return {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "platform": platform.platform(), "arch": platform.machine(), "packaged": bool(getattr(sys, "frozen", False)), "checks": checks, "startup_ok": all(x["ok"] for x in checks), "tested_macos": os_version, "macos13_physical_test": False, "second_mac_physical_test": False}


def command(*args):
    from .runtime_command import command as runtime_command
    return runtime_command(*args)


def _sqlite_diagnostic(error):
    """Keep SQLite's code and our call sites, excluding SQL and arbitrary error text."""
    if not isinstance(error, sqlite3.Error):
        return None
    code = getattr(error, "sqlite_errorcode", None)
    code = code if type(code) is int and 0 <= code < 2**31 else None
    name = getattr(error, "sqlite_errorname", None)
    name = name if isinstance(name, str) and name.startswith("SQLITE_") and all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789" for c in name) else None
    frames = []
    frame = error.__traceback__
    package = Path(__file__).resolve().parent
    while frame is not None:
        path = Path(frame.tb_frame.f_code.co_filename)
        if path.suffix == ".py" and path.resolve().parent == package:
            frames.append({"file": path.name, "line": frame.tb_lineno, "function": frame.tb_frame.f_code.co_name})
        frame = frame.tb_next
    return {"schema": "sqlite-failure-1", "observed_at_unix": time.time(),
            "sqlite_errorcode": code, "sqlite_errorname": name, "application_frames": frames}


def offline_error(root, message, *, show=False, diagnostic=None):
    root = Path(root)
    try:
        directory = root / "diagnostics"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "startup-error.txt"
        path.write_text("本地量化工作台未能启动\n" + message + "\n请保留本文件。原研究记录未被覆盖。\n")
        if diagnostic is not None:
            (directory / "sqlite-error.json").write_text(canonical(diagnostic))
        notice = message + "\n诊断文件：" + str(path)
    except OSError:
        notice = message
    if show and platform.system() == "Darwin":
        # No browser dependency. Dialog text passes through argv, never AppleScript code.
        script = 'on run argv\ndisplay dialog (item 1 of argv) with title "本地量化工作台" buttons {"知道了"} default button 1\nend run'
        try:
            subprocess.run(["/usr/bin/osascript", "-e", script, notice], timeout=30, capture_output=True)
        except Exception:
            pass
    print(notice, file=sys.stderr)


def _write_service(path, value):
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _open_chrome(url):
    subprocess.Popen(["/usr/bin/open", "-a", "Google Chrome", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def serve(root, *, port=0, no_browser=False, web_environment=None, browser_opener=None):
    import uvicorn
    from .app import create_app
    from .security import SessionGuard

    report = web_environment if web_environment is not None else environment_report(root)
    open_page = browser_opener or _open_chrome
    if not report["startup_ok"]:
        failed = "；".join(x["name"] + ": " + str(x["detail"]) for x in report["checks"] if not x["ok"])
        raise RuntimeError(failed)
    store = Store(root)
    fd = os.open(store.root / ".service.lock", os.O_CREAT | os.O_RDWR, 0o600)
    service_path = store.root / ".service.json"
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        try:
            existing = json.loads(service_path.read_text())
            host = existing["host"]
            if not host.startswith("127.0.0.1:") or not host.split(":")[-1].isdigit():
                raise ValueError()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open("http://" + host + "/health", timeout=3) as response:
                health = json.load(response)
            if health.get("instance_id") != store.meta("instance_id"):
                raise ValueError()
            # Ask the already running process to mint a fresh one-use launch nonce.
            request_path = store.root / ".reopen-request"
            request_path.touch(mode=0o600)
            previous = existing.get("nonce")
            for _ in range(60):
                time.sleep(0.05)
                existing = json.loads(service_path.read_text())
                if existing.get("nonce") != previous:
                    break
            else:
                raise RuntimeError("正在运行的服务未响应重新打开请求。")
            if not no_browser:
                open_page("http://" + host + "/#nonce=" + existing["nonce"])
            print(json.dumps({"status": "already_running", "host": host}, ensure_ascii=False))
            return
        except Exception:
            raise RuntimeError("同一工作区已有服务，但无法确认健康状态。未启动重复 worker。") from None
    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    worker = None
    thread = None
    stop = threading.Event()
    original_handlers = {}
    try:
        if threading.current_thread() is threading.main_thread():
            # Uvicorn restores and re-raises the signal after closing HTTP.
            # Convert that re-raise into Python unwinding so our outer finally
            # can stop the worker (and its task child) before this process exits.
            def exit_after_cleanup(sig, _frame):
                raise SystemExit(128 + sig)
            for sig in (signal.SIGTERM, signal.SIGINT):
                original_handlers[sig] = signal.signal(sig, exit_after_cleanup)
        server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_socket.bind(("127.0.0.1", port))
        server_socket.listen(128)
        actual_port = server_socket.getsockname()[1]
        host = f"127.0.0.1:{actual_port}"
        guard = SessionGuard(host)
        static = Path(sys._MEIPASS) / "web" if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1] / "web/dist"
        app = create_app(store, guard, static_dir=static, environment=report)
        service = {"host": host, "pid": os.getpid(), "instance_id": store.meta("instance_id"), "nonce": guard.bootstrap_nonce}
        _write_service(service_path, service)
        worker_command = command("--workspace", store.root, "--worker")
        if web_environment is not None:
            store.hold_previous_web_queue()
            print(f"[ashare] 本地 Web 工作台已启动: http://{host}/#nonce={guard.bootstrap_nonce}", flush=True)
        worker = subprocess.Popen(worker_command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def watch():
            nonlocal worker
            opened = False
            restart_count = 0
            next_restart = None
            while not stop.wait(0.3):
                if not opened:
                    try:
                        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                        with opener.open("http://" + host + "/health", timeout=0.5):
                            pass
                        opened = True
                        if not no_browser:
                            open_page("http://" + host + "/#nonce=" + guard.bootstrap_nonce)
                    except Exception:
                        pass
                request = store.root / ".reopen-request"
                if request.exists():
                    request.unlink(missing_ok=True)
                    service["nonce"] = guard.renew_bootstrap()
                    _write_service(service_path, service)
                if worker.poll() is not None:
                    # A stopped worker must never disable the reopen channel.
                    store.set_meta("worker_status", {"status": "stopped", "exit_code": worker.returncode, "restart_attempts": restart_count, "message": "后台进程退出；已完成结果仍可查看。"})
                    restart_request = store.root / ".worker-restart-request"
                    if restart_request.exists():
                        restart_request.unlink(missing_ok=True)
                        restart_count, next_restart = 0, time.monotonic()
                    if next_restart is None:
                        next_restart = time.monotonic() + 2 ** restart_count
                    if restart_count < 3 and time.monotonic() >= next_restart and not stop.is_set():
                        worker = subprocess.Popen(worker_command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        restart_count += 1
                        next_restart = None
                else:
                    next_restart = None
        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        # The process holding WorkerLock owns the periodic v0.4 account checks.
        if web_environment is None:
            from .scheduler import enqueue_daily
            enqueue_daily(store)
        # Opening a local workspace must not implicitly spend provider requests.
        # Historical collection is an explicit, budgeted update operation.
        print(json.dumps({"status": "listening", "host": host, "workspace": str(store.root)}, ensure_ascii=False), flush=True)
        config = uvicorn.Config(app, host="127.0.0.1", port=actual_port, access_log=False, log_level="critical", server_header=False, proxy_headers=False)
        server = uvicorn.Server(config)
        server.run(sockets=[server_socket])
    finally:
        stop.set()
        try:
            # Finish the watcher before inspecting worker: it may have been
            # replacing a crashed worker when termination was requested.
            if thread is not None:
                thread.join(timeout=3)
            if worker and worker.poll() is None:
                worker.terminate()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=5)
            service_path.unlink(missing_ok=True)
            server_socket.close()
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        finally:
            for sig, handler in original_handlers.items():
                signal.signal(sig, handler)


def main():
    parser = argparse.ArgumentParser(description="本地量化工作台")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--historical-data-mode", action="store_true", help="本期历史资料工作区：联网只使用已登记更新流程")
    parser.add_argument("--doctor", action="store_true")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--research-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--task")
    parser.add_argument("--worker-lock-fd", type=int)
    parser.add_argument("--task-deadline", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--daily", action="store_true")
    parser.add_argument("--v04-tick", action="store_true", help="按已明确启用的v0.4账户检查本机资料并处理到期任务")
    parser.add_argument("--ai-vault-helper", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--ai-amend-request-limit", help="按明确授权追加本轮请求次数，保留费用与历史")
    parser.add_argument("--capacity-check", choices=("account", "labels"), help="使用固定合成输入离线复测容量")
    parser.add_argument("--capacity-input", type=Path, help="验证包内 pilot 或 full 输入目录；不会生成或修改输入")
    args = parser.parse_args()
    if args.ai_amend_request_limit:
        if any((args.workspace, args.port, args.doctor, args.worker, args.once, args.task,
                args.daily, args.v04_tick, args.ai_vault_helper, args.capacity_check, args.capacity_input)):
            parser.error("授权调整须单独执行，不能同时启动工作区或任务。")
        from .ai_budget import AIError, Budget
        try:
            result = Budget().amend_request_limit(args.ai_amend_request_limit)
            print(json.dumps({key: result[key] for key in ("campaign", "request_count", "request_limit",
                "budget_cny", "charged_upper_bound_cny", "remaining_cny", "closed")}, ensure_ascii=False))
        except AIError as exc:
            print(json.dumps({"status": "blocked", "code": exc.code, "message": str(exc)}, ensure_ascii=False))
            raise SystemExit(2)
        return
    if bool(args.capacity_check) != bool(args.capacity_input):
        parser.error("--capacity-check 与 --capacity-input 必须同时提供。")
    if args.capacity_check and args.workspace is None:
        parser.error("容量复测必须通过 --workspace 明确指定独立输出目录。")
    if args.capacity_check and (args.doctor or args.worker or args.task or args.daily or args.v04_tick or args.ai_vault_helper):
        parser.error("容量复测不能与其他执行模式同时运行。")
    if args.ai_vault_helper:
        from .ai_budget import vault_helper
        vault_helper()
        return
    root = (args.workspace or default_workspace()).expanduser().resolve()
    try:
        if args.historical_data_mode:
            Store(root).set_meta('historical_data_mode',True)
        if args.capacity_check:
            from .capacity import run_capacity
            report = run_capacity(args.capacity_check, args.capacity_input, root)
            raise SystemExit(0 if report["status"] == "completed" else 1)
        if args.doctor:
            report = environment_report(root)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            sys.exit(0 if report["startup_ok"] else 2)
        if args.worker or args.task or args.daily or args.v04_tick:
            from .worker import run_worker, execute_task
            store = Store(root)
            if args.task:
                code = execute_task(store, args.task, lock_fd=args.worker_lock_fd, deadline=args.task_deadline)
            elif args.v04_tick:
                from .v04_scheduler import tick
                result = tick(store)
                print(json.dumps(result, ensure_ascii=False))
                code = run_worker(store, drain=True, scheduled=False)
            elif args.daily:
                from .scheduler import enqueue_daily
                result = enqueue_daily(store)
                print(json.dumps(result, ensure_ascii=False))
                code = run_worker(store, drain=True)
            else:
                code = run_worker(store, once=args.once, scheduled=not args.research_only)
            raise SystemExit(code or 0)
        serve(root, port=args.port, no_browser=args.no_browser)
    except Exception as exc:
        # Do not print arbitrary exception text from data/credentials/user code.
        diagnostic = _sqlite_diagnostic(exc)
        safe = str(exc) if isinstance(exc, (RuntimeError, PermissionError)) else "启动未完成（" + type(exc).__name__ + "）。请保留工作区并运行 --doctor 检查环境。"
        if diagnostic is not None:
            safe = "数据库操作失败（" + str(diagnostic["sqlite_errorname"] or "SQLite") + "，代码 " + str(diagnostic["sqlite_errorcode"]) + "）。请保留诊断文件。"
        offline_error(root, safe, show=bool(getattr(sys, "frozen", False)) and not args.no_browser, diagnostic=diagnostic)
        sys.exit(1)
