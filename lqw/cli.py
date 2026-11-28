"""Unified cross-platform CLI entry point for A-share Backtest System V0.1.0.

Commands:
  ashare doctor    — Check Python environment, curated_facts SHA-256, and Tushare permissions
  ashare setup     — Zero-to-ready pipeline: Tushare fetch -> curated facts merge -> precision build -> verify
  ashare update    — Incrementally update the active local panel to the latest trading day
  ashare verify    — Independently verify panel hashes, negative controls, PB coverage, and backtest smoke
  ashare backtest  — Run any strategy JSON against the active precision panel
  ashare web       — Launch the local FastAPI + Web workbench bound to the active precision panel
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import webbrowser
from typing import Any

from . import __version__
from .curated_facts import resolve_repo_root, verify_curated_facts
from .precision_bootstrap import (
    default_end_date,
    resolve_current_panel,
    setup_workspace,
    update_workspace,
    verify_panel,
)
from .store import MIN_SQLITE, MIN_STANDARD_SQLITE
from .tushare_client import TushareClient, TushareError, resolve_token, save_local_token


REPO_ROOT = resolve_repo_root()
DEFAULT_WORK_DIR = REPO_ROOT / "local-data"


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_doctor(args: argparse.Namespace) -> int:
    import sqlite3

    work_dir = Path(args.work).expanduser().resolve()
    sqlite_ver = sqlite3.sqlite_version_info
    if sqlite_ver >= MIN_SQLITE:
        sqlite_mode = "WAL"
        sqlite_ok = True
        sqlite_fallback = False
    elif sqlite_ver >= MIN_STANDARD_SQLITE:
        sqlite_mode = "DELETE"
        sqlite_ok = True
        sqlite_fallback = True
    else:
        sqlite_mode = "UNSUPPORTED"
        sqlite_ok = False
        sqlite_fallback = False

    checks: dict[str, Any] = {
        "version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "repo_root": str(resolve_repo_root()),
        "work_dir": str(work_dir),
        "sqlite": {
            "version": sqlite3.sqlite_version,
            "ok": sqlite_ok,
            "journal_mode": sqlite_mode,
            "standard_fallback": sqlite_fallback,
        },
    }

    modules = {}
    for mod in ("numpy", "scipy", "sqlite3", "ssl", "fastapi", "uvicorn", "pydantic"):
        try:
            loaded = importlib.import_module(mod)
            modules[mod] = {"ok": True, "version": getattr(loaded, "__version__", "stdlib")}
        except Exception:
            modules[mod] = {"ok": False, "version": None}
    checks["modules"] = modules
    checks["core_cli_ready"] = (
        modules["numpy"]["ok"]
        and modules["scipy"]["ok"]
        and modules["sqlite3"]["ok"]
        and modules["ssl"]["ok"]
        and sqlite_ok
    )
    checks["web_ready"] = (
        checks["core_cli_ready"]
        and modules["fastapi"]["ok"]
        and modules["uvicorn"]["ok"]
        and modules["pydantic"]["ok"]
    )

    try:
        curated = verify_curated_facts()
        checks["curated_facts"] = {
            "ok": True,
            "files_verified": curated["files_verified"],
            "manifest_sha256": curated["manifest_sha256"],
        }
    except Exception as exc:
        checks["curated_facts"] = {"ok": False, "error": str(exc)}

    current = resolve_current_panel(work_dir)
    checks["active_panel"] = str(current) if current else None

    if args.skip_network:
        checks["tushare"] = {"skipped": True}
    else:
        try:
            token, source = resolve_token(
                token_arg=args.token,
                work_dir=work_dir,
                interactive=False,
                save_if_prompted=False,
            )
            client = TushareClient(token)
            probe = client.probe_permissions()
            checks["tushare"] = {"configured": True, "token_source": source, **probe}
        except TushareError as exc:
            checks["tushare"] = {"configured": False, "error": str(exc)}

    _print_json(checks)
    ok = checks["core_cli_ready"] and checks["curated_facts"].get("ok", False)
    return 0 if ok else 1


def _cmd_setup(args: argparse.Namespace) -> int:
    os.environ.setdefault("LQW_ALLOW_STANDARD_SQLITE", "1")
    work_dir = Path(args.work).expanduser().resolve()
    token, source = resolve_token(
        token_arg=args.token,
        work_dir=work_dir,
        interactive=not args.non_interactive,
        save_if_prompted=not args.no_save_token,
    )
    if args.token and args.save_token:
        save_local_token(token, work_dir)
    client = TushareClient(token, min_interval=args.min_interval)
    if not args.quiet:
        print(f"[ashare] Token 来源: {source} | 工作目录: {work_dir} | 模式: {args.profile}", flush=True)

    codes: list[str] | None = None
    if args.codes_file:
        codes = [
            line.strip()
            for line in Path(args.codes_file).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
    elif args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]

    result = setup_workspace(
        client,
        work_dir,
        profile="custom" if codes else args.profile,
        start=args.start,
        end=args.end or default_end_date(),
        codes=codes,
        force=args.force,
        verify=not args.skip_verify,
        bind_repo_config=not args.no_bind_web,
        quiet=args.quiet,
    )
    _print_json(result)
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    os.environ.setdefault("LQW_ALLOW_STANDARD_SQLITE", "1")
    work_dir = Path(args.work).expanduser().resolve()
    token, source = resolve_token(
        token_arg=args.token,
        work_dir=work_dir,
        interactive=not args.non_interactive,
        save_if_prompted=not args.no_save_token,
    )
    if args.token and args.save_token:
        save_local_token(token, work_dir)
    client = TushareClient(token, min_interval=args.min_interval)
    if not args.quiet:
        print(f"[ashare] Token 来源: {source} | 增量更新目录: {work_dir}", flush=True)
    result = update_workspace(
        client,
        work_dir,
        end=args.end or default_end_date(),
        refresh_financials=args.refresh_financials,
        verify=not args.skip_verify,
        bind_repo_config=not args.no_bind_web,
        quiet=args.quiet,
    )
    _print_json(result)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    os.environ.setdefault("LQW_ALLOW_STANDARD_SQLITE", "1")
    panel_dir = Path(args.data).expanduser().resolve() if args.data else resolve_current_panel(args.work)
    if panel_dir is None:
        raise SystemExit(f"未找到可用面板（请指定 --data 或先运行 ashare setup --work {args.work}）")
    result = verify_panel(
        panel_dir,
        run_backtest_smoke=not args.skip_smoke,
        strategy_path=args.strategy,
        quiet=args.quiet,
    )
    _print_json(result)
    return 0


def _cmd_backtest(args: argparse.Namespace) -> int:
    os.environ.setdefault("LQW_ALLOW_STANDARD_SQLITE", "1")
    panel_dir = Path(args.data).expanduser().resolve() if args.data else resolve_current_panel(args.work)
    if panel_dir is None:
        raise SystemExit(f"未找到可用面板（请指定 --data 或先运行 ashare setup --work {args.work}）")
    runner = resolve_repo_root() / "audit/rebuild/run_backtest.py"
    cmd = [
        sys.executable,
        str(runner),
        "--data",
        str(panel_dir),
        "--strategy",
        str(Path(args.strategy).expanduser().resolve()),
        "--start",
        args.start,
        "--end",
        args.end,
        "--cash",
        str(args.cash),
        "--out",
        str(Path(args.out).expanduser().resolve()),
        "--tag",
        args.tag,
        "--quantity-mode",
        args.quantity_mode,
    ]
    if args.jq_parity:
        cmd.append("--jq-parity")
    if args.zero_costs:
        cmd.append("--zero-costs")
    if args.codes_file:
        cmd.extend(["--codes-file", str(Path(args.codes_file).expanduser().resolve())])
    if args.rebalance_at_open:
        cmd.append("--rebalance-at-open")
    proc = subprocess.run(cmd, check=False, env={**os.environ, "LQW_ALLOW_STANDARD_SQLITE": "1"})
    return proc.returncode


def _cmd_web(args: argparse.Namespace) -> int:
    os.environ.setdefault("LQW_ALLOW_STANDARD_SQLITE", "1")
    work_dir = Path(args.work).expanduser().resolve()
    panel_dir = Path(args.data).expanduser().resolve() if args.data else resolve_current_panel(work_dir)
    if panel_dir is not None:
        os.environ["LQW_DAILY_DATA"] = str(panel_dir)
        print(f"[ashare] Web 工作台绑定精度底座: {panel_dir}", flush=True)
    else:
        print("[ashare] 提示: 尚未检测到已建精度底座，可先运行 `ashare setup --profile smoke30` 或 `ashare setup`。", flush=True)

    try:
        import uvicorn
        from .app import create_app
        from .security import SessionGuard
        from .store import Store
    except ImportError as exc:
        raise SystemExit(f'启动 Web 工作台需要安装 Web 依赖（pip install -e ".[web]"）: {exc}') from exc

    ws_root = Path(args.workspace).expanduser().resolve() if args.workspace else (work_dir / "web-workspace")
    ws_root.mkdir(parents=True, exist_ok=True)
    store = Store(ws_root, allow_standard_sqlite=True)
    host = f"127.0.0.1:{args.port}"
    guard = SessionGuard(host)
    static = resolve_repo_root() / "web/dist"
    env_info = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "arch": platform.machine(),
        "startup_ok": True,
        "active_panel": str(panel_dir) if panel_dir else None,
        "checks": [],
    }
    app = create_app(store, guard, static_dir=static, environment=env_info)
    url = f"http://{host}/#nonce={guard.bootstrap_nonce}"
    print(f"[ashare] 本地 Web 工作台已启动: {url}", flush=True)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning", server_header=False)
    uvicorn.Server(config).run()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ashare",
        description="A 股回测系统 V0.1.0 — 填入个人 Tushare Token 即可从零构建全市场精度底座并运行回测",
    )
    parser.add_argument("--version", action="version", version=f"a-share-backtest-system {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # doctor
    p_doc = sub.add_parser("doctor", help="检查 Python 环境、内置核验事实包完整性与 Tushare 接口权限")
    p_doc.add_argument("--work", type=Path, default=DEFAULT_WORK_DIR)
    p_doc.add_argument("--token", default=None, help="可选，优先推荐通过环境变量 TUSHARE_TOKEN 传入")
    p_doc.add_argument("--skip-network", action="store_true", help="跳过 Tushare 联网权限探测")
    p_doc.set_defaults(func=_cmd_doctor)

    # setup
    p_setup = sub.add_parser("setup", help="一键从零拉取 Tushare 数据、合并内置核验事实并构建精度底座")
    p_setup.add_argument("--profile", choices=("full", "smoke30"), default="full", help="full=沪深全市场(默认)；smoke30=30股快速验收")
    p_setup.add_argument("--start", default="2010-11-01", help="拉取起始日 YYYY-MM-DD（默认 2010-11-01，为 2012 回测留足回看窗）")
    p_setup.add_argument("--end", default=None, help="拉取截止日 YYYY-MM-DD（默认最近收盘日）")
    p_setup.add_argument("--work", type=Path, default=DEFAULT_WORK_DIR, help="本地数据与版本工作目录（默认 ./local-data）")
    p_setup.add_argument("--token", default=None, help="可选；也可设置环境变量 TUSHARE_TOKEN 或交互输入")
    p_setup.add_argument("--codes", default=None, help="自定义股票池（逗号分隔，如 600519.SH,000001.SZ）")
    p_setup.add_argument("--codes-file", type=Path, default=None, help="自定义股票池文件路径（每行一只 ts_code）")
    p_setup.add_argument("--min-interval", type=float, default=0.14, help="两次 Tushare 请求最小间隔秒数（默认 0.14）")
    p_setup.add_argument("--force", action="store_true", help="忽略本地原始分区缓存重新拉取")
    p_setup.add_argument("--skip-verify", action="store_true", help="构建完成后跳过烟雾回测验证")
    p_setup.add_argument("--no-bind-web", action="store_true", help="不自动更新根目录 .daily-research.json")
    p_setup.add_argument("--save-token", action="store_true", help="通过 --token 传入时同时将 Token 保存至工作目录 .tushare_token（默认不落盘）")
    p_setup.add_argument("--no-save-token", action="store_true", help="交互输入 Token 后不保存到工作目录")
    p_setup.add_argument("--non-interactive", action="store_true", help="禁用交互式 Token 提示")
    p_setup.add_argument("--quiet", action="store_true", help="减少进度日志输出")
    p_setup.set_defaults(func=_cmd_setup)

    # update
    p_upd = sub.add_parser("update", help="增量更新当前本地精度底座至最新交易日")
    p_upd.add_argument("--end", default=None, help="截至日期 YYYY-MM-DD（默认最近收盘日）")
    p_upd.add_argument("--work", type=Path, default=DEFAULT_WORK_DIR)
    p_upd.add_argument("--token", default=None)
    p_upd.add_argument("--min-interval", type=float, default=0.14)
    p_upd.add_argument("--refresh-financials", action="store_true", help="全量重拉全部历史季度财报与 BPS 分区（用于捕获跨年追溯修订）")
    p_upd.add_argument("--skip-verify", action="store_true")
    p_upd.add_argument("--no-bind-web", action="store_true")
    p_upd.add_argument("--save-token", action="store_true", help="通过 --token 传入时同时将 Token 保存至工作目录 .tushare_token（默认不落盘）")
    p_upd.add_argument("--no-save-token", action="store_true", help="交互输入 Token 后不保存到工作目录")
    p_upd.add_argument("--non-interactive", action="store_true")
    p_upd.add_argument("--quiet", action="store_true")
    p_upd.set_defaults(func=_cmd_update)

    # verify
    p_ver = sub.add_parser("verify", help="独立校验精度面板 SHA-256、负控红线、PB 覆盖率与烟雾回测")
    p_ver.add_argument("--data", type=Path, default=None, help="面板目录（默认自动取 --work/current）")
    p_ver.add_argument("--work", type=Path, default=DEFAULT_WORK_DIR)
    p_ver.add_argument("--strategy", type=Path, default=None, help="烟雾回测策略 JSON（默认 F01_BP.json）")
    p_ver.add_argument("--skip-smoke", action="store_true", help="仅校验摘要、负控与 PB 覆盖率，不跑烟雾回测")
    p_ver.add_argument("--quiet", action="store_true")
    p_ver.set_defaults(func=_cmd_verify)

    # backtest
    p_bt = sub.add_parser("backtest", help="使用本地精度底座运行策略回测")
    p_bt.add_argument("--strategy", type=Path, required=True, help="策略 JSON 路径（如 示例策略_18策略对照/S01_DMA.json）")
    p_bt.add_argument("--data", type=Path, default=None, help="面板目录（默认自动取 --work/current）")
    p_bt.add_argument("--work", type=Path, default=DEFAULT_WORK_DIR)
    p_bt.add_argument("--start", default="2012-01-04")
    p_bt.add_argument("--end", default="2026-10-08")
    p_bt.add_argument("--cash", default="1000000")
    p_bt.add_argument("--out", type=Path, default=REPO_ROOT / "local-data/backtest-out")
    p_bt.add_argument("--tag", default="run")
    p_bt.add_argument("--jq-parity", action="store_true", help="启用聚宽对齐交易费用与分红税口径")
    p_bt.add_argument("--zero-costs", action="store_true")
    p_bt.add_argument("--quantity-mode", choices=("native", "jq_100"), default="jq_100")
    p_bt.add_argument("--codes-file", type=Path, default=None)
    p_bt.add_argument("--rebalance-at-open", action="store_true")
    p_bt.set_defaults(func=_cmd_backtest)

    # web
    p_web = sub.add_parser("web", help="跨平台启动本地 Web 量化工作台并自动绑定当前精度底座")
    p_web.add_argument("--work", type=Path, default=DEFAULT_WORK_DIR)
    p_web.add_argument("--data", type=Path, default=None)
    p_web.add_argument("--workspace", type=Path, default=None)
    p_web.add_argument("--port", type=int, default=8765)
    p_web.add_argument("--no-browser", action="store_true")
    p_web.set_defaults(func=_cmd_web)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except TushareError as exc:
        print(f"[ashare] 错误: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n[ashare] 已中断（已完成的原始分区已自动保存，重跑相同命令可断点续传）。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
