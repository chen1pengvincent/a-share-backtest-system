"""Open the manual daily research page without starting legacy schedules."""
from __future__ import annotations

import argparse
from . import _filelock as fcntl
import json
import os
from pathlib import Path
import platform
import socket
import threading
import webbrowser

from .app import create_app
from .daily_backtests import SOURCE, configured_data
from .security import SessionGuard
from .store import Store


def main(argv=None):
    parser = argparse.ArgumentParser(description="打开本地日线回测工作台")
    parser.add_argument("--workspace", type=Path, default=SOURCE / "workspaces/daily-research-20261106")
    parser.add_argument("--data", type=Path, default=configured_data())
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("端口必须在0到65535之间")
    root = args.workspace.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock = (root / ".daily-service.lock").open("a+")
    reopen = root / ".daily-reopen-request"
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        reopen.write_text("quiet" if args.no_browser else "open")
        print("已通知运行中的工作台重新打开页面。", flush=True)
        return
    import uvicorn
    store = Store(root)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", args.port))
    port = sock.getsockname()[1]
    guard = SessionGuard(f"127.0.0.1:{port}")
    app = create_app(store, guard, daily_data=args.data,
                     environment={"mode": "daily_research", "python": platform.python_version(),
                                  "checks": [], "data_path": str(args.data)})
    service_path = root / ".daily-service.json"
    def launch(renew=False, open_browser=None):
        if renew:
            guard.renew_bootstrap()
        url = f"{guard.origin}/?page=daily-backtests#nonce={guard.bootstrap_nonce}"
        service_path.write_text(json.dumps({"host": guard.host, "pid": os.getpid(), "url": url}))
        os.chmod(service_path, 0o600)
        should_open = not args.no_browser if open_browser is None else open_browser
        if should_open:
            webbrowser.open(url)
    stop = threading.Event()
    def watch_reopen():
        while not stop.wait(0.5):
            if reopen.exists():
                requested_browser = reopen.read_text().strip() == "open"
                reopen.unlink(missing_ok=True)
                launch(renew=True, open_browser=requested_browser)
    reopen.unlink(missing_ok=True)
    threading.Thread(target=watch_reopen, daemon=True).start()
    launch()
    print(f"日线回测工作台：{guard.origin}；结果目录：{root / 'daily-backtests'}", flush=True)
    try:
        uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")).run(sockets=[sock])
    finally:
        stop.set()
        app.state.daily_backtests.close()
        service_path.unlink(missing_ok=True)
        sock.close()
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


if __name__ == "__main__":
    main()
