"""Cross-platform pure-stdlib Tushare Pro client and secure token resolver.

Never prints, logs, or embeds plaintext tokens in receipts or exceptions.
"""
from __future__ import annotations

import getpass
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.request


from . import __version__


DEFAULT_API_URL = "https://api.tushare.pro"
TOKEN_ENV = "TUSHARE_TOKEN"
LOCAL_TOKEN_FILENAME = ".tushare_token"


class TushareError(RuntimeError):
    """Structured Tushare API or permission error (token-redacted)."""

    def __init__(self, message: str, *, code: int | None = None, api: str | None = None):
        super().__init__(message)
        self.code = code
        self.api = api


def redact_token(text: str, token: str | None) -> str:
    if not token:
        return text
    return text.replace(token, "***REDACTED***")


def _clean_token(raw: str | None) -> str | None:
    if not raw:
        return None
    token = raw.strip()
    if not token or len(token) < 16 or any(ch.isspace() for ch in token):
        return None
    return token


def _read_token_file(path: Path) -> str | None:
    try:
        if path.is_file():
            return _clean_token(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    return None


def _read_macos_keychain() -> str | None:
    if platform.system() != "Darwin":
        return None
    for service in ("com.localquantworkbench.tushare", "lqw-tushare-token", "tushare"):
        try:
            proc = subprocess.run(
                ["security", "find-generic-password", "-s", service, "-w"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0:
                token = _clean_token(proc.stdout)
                if token:
                    return token
        except Exception:
            continue
    return None


def save_local_token(token: str, work_dir: Path) -> Path:
    """Persist token to work_dir/.tushare_token with owner-only permissions."""
    cleaned = _clean_token(token)
    if not cleaned:
        raise TushareError("无效的 Tushare Token 格式")
    work_dir.mkdir(parents=True, exist_ok=True)
    target = work_dir / LOCAL_TOKEN_FILENAME
    target.write_text(cleaned + "\n", encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def resolve_token(
    *,
    token_arg: str | None = None,
    work_dir: str | Path | None = None,
    interactive: bool = True,
    save_if_prompted: bool = True,
) -> tuple[str, str]:
    """Resolve a Tushare token from CLI arg, env var, local files, Keychain, or prompt.

    Returns ``(token, source_label)``. Never exposes the token string in source_label.
    """
    if token_arg:
        cleaned = _clean_token(token_arg)
        if not cleaned:
            raise TushareError("传入的 --token 格式无效（应为不含空白字符的 Tushare Pro Token）")
        return cleaned, "cli_arg"

    env_val = _clean_token(os.environ.get(TOKEN_ENV))
    if env_val:
        return env_val, f"env:{TOKEN_ENV}"

    candidates: list[tuple[Path, str]] = []
    if work_dir is not None:
        candidates.append((Path(work_dir).expanduser() / LOCAL_TOKEN_FILENAME, "work_dir:.tushare_token"))
    candidates.append((Path.cwd() / LOCAL_TOKEN_FILENAME, "cwd:.tushare_token"))
    candidates.append((Path.home() / LOCAL_TOKEN_FILENAME, "home:.tushare_token"))
    for path, label in candidates:
        found = _read_token_file(path)
        if found:
            return found, label

    kc = _read_macos_keychain()
    if kc:
        return kc, "macos_keychain"

    if interactive and sys.stdin.isatty():
        entered = _clean_token(getpass.getpass("请输入您的 Tushare Pro Token（输入不可见）: "))
        if not entered:
            raise TushareError("未输入有效的 Tushare Pro Token")
        if save_if_prompted and work_dir is not None:
            save_local_token(entered, Path(work_dir).expanduser())
        return entered, "interactive_prompt"

    raise TushareError(
        "未检测到 Tushare Token。请设置环境变量 TUSHARE_TOKEN，或将 Token 写入工作目录 .tushare_token，"
        "或在交互式终端中运行并按提示输入。"
    )


class TushareClient:
    """Rate-limited, retrying HTTPS client for Tushare Pro."""

    def __init__(
        self,
        token: str,
        *,
        api_url: str | None = None,
        min_interval: float = 0.14,
        max_retries: int = 6,
        timeout: float = 30.0,
    ):
        cleaned = _clean_token(token)
        if not cleaned:
            raise TushareError("Tushare Token 格式无效")
        self._token = cleaned
        self.api_url = (api_url or os.environ.get("TUSHARE_API_URL") or DEFAULT_API_URL).strip()
        self.min_interval = max(0.0, float(min_interval))
        self.max_retries = max(1, int(max_retries))
        self.timeout = float(timeout)
        self._last_request_at = 0.0
        self.request_count = 0

    def _redact(self, text: str) -> str:
        return text.replace(self._token, "***REDACTED***") if self._token in text else text

    # Conservative per-endpoint server row caps verified against Tushare Pro.
    API_PAGE_LIMITS: dict[str, int] = {
        "balancesheet_vip": 2000,
        "balancesheet": 2000,
        "fina_indicator_vip": 2000,
        "fina_indicator": 2000,
        "dividend": 2000,
        "namechange": 1000,
        "suspend_d": 5000,
        "daily": 6000,
        "adj_factor": 6000,
        "daily_basic": 6000,
        "stk_limit": 5800,
        "stock_st": 1000,
        "bak_basic": 5000,
        "index_daily": 8000,
        "stock_basic": 6000,
    }

    def query_page(
        self,
        api_name: str,
        params: dict[str, Any] | None = None,
        fields: str | list[str] | tuple[str, ...] | None = None,
    ) -> tuple[list[dict[str, Any]], bool | None]:
        """Execute a single Tushare API call and return ``(rows, has_more)``.

        Preserves the server ``data.has_more`` flag so callers never silently
        truncate when the server enforces a smaller page cap than requested.
        """
        payload_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        field_str = ",".join(fields) if isinstance(fields, (list, tuple)) else (fields or "")
        body = json.dumps(
            {
                "api_name": api_name,
                "token": self._token,
                "params": payload_params,
                "fields": field_str,
            },
            ensure_ascii=False,
        ).encode("utf-8")

        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            wait = self.min_interval - (time.monotonic() - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
            req = urllib.request.Request(
                self.api_url,
                data=body,
                headers={"Content-Type": "application/json", "User-Agent": f"a-share-backtest-system/{__version__}"},
                method="POST",
            )
            self._last_request_at = time.monotonic()
            self.request_count += 1
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                parsed = json.loads(raw.decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_err = exc
                backoff = min(20.0, (1.5 ** attempt) + 0.5)
                time.sleep(backoff)
                continue

            code = parsed.get("code")
            msg = self._redact(str(parsed.get("msg") or ""))
            if code == 0:
                data = parsed.get("data") or {}
                cols = data.get("fields") or []
                items = data.get("items") or []
                has_more = data.get("has_more")
                if has_more is not None:
                    has_more = bool(has_more)
                return [dict(zip(cols, row)) for row in items], has_more

            # Rate-limit / frequency throttle: sleep and retry
            lower_msg = msg.lower()
            if code == 40203 or "每分钟最多访问" in msg or "频繁" in msg or "rate" in lower_msg or "too many" in lower_msg:
                backoff = min(62.0, 5.0 * (attempt + 1))
                time.sleep(backoff)
                last_err = TushareError(f"{api_name} 触发频控 ({code}): {msg}", code=code, api=api_name)
                continue

            # Permission / invalid token: fail immediately without retrying
            raise TushareError(f"Tushare 接口 {api_name} 调用失败 (code={code}): {msg}", code=code, api=api_name)

        raise TushareError(
            f"Tushare 接口 {api_name} 在重试 {self.max_retries} 次后失败: {self._redact(str(last_err))}",
            api=api_name,
        )

    def query(
        self,
        api_name: str,
        params: dict[str, Any] | None = None,
        fields: str | list[str] | tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a single Tushare API call and return rows as list[dict]."""
        rows, _ = self.query_page(api_name, params, fields)
        return rows

    def query_all(
        self,
        api_name: str,
        params: dict[str, Any] | None = None,
        fields: str | list[str] | tuple[str, ...] | None = None,
        *,
        page_size: int | None = None,
    ) -> list[dict[str, Any]]:
        """Paginate automatically using server caps and ``has_more`` without silent truncation."""
        server_cap = self.API_PAGE_LIMITS.get(api_name, 5000)
        effective_limit = min(int(page_size), server_cap) if page_size is not None else server_cap
        effective_limit = max(1, effective_limit)
        base_params = dict(params or {})
        all_rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            page_params = {**base_params, "limit": effective_limit, "offset": offset}
            rows, has_more = self.query_page(api_name, page_params, fields)
            if not rows:
                break
            all_rows.extend(rows)
            offset += len(rows)
            if has_more is True:
                pass
            elif has_more is False:
                break
            elif len(rows) < effective_limit:
                break
            if offset > 500000:
                raise TushareError(f"Tushare 接口 {api_name} 分页超过安全上限", api=api_name)
        return all_rows

    def probe_permissions(self) -> dict[str, Any]:
        """Probe required Tushare endpoints and classify permission tier."""
        probes = [
            ("trade_cal", {"exchange": "SSE", "start_date": "20240102", "end_date": "20240105"}, "cal_date,is_open"),
            ("stock_basic", {"exchange": "SSE", "list_status": "L", "limit": 5}, "ts_code,name,list_date"),
            ("daily", {"ts_code": "600519.SH", "start_date": "20240102", "end_date": "20240105"}, "ts_code,trade_date,close"),
            ("adj_factor", {"ts_code": "600519.SH", "start_date": "20240102", "end_date": "20240105"}, "ts_code,trade_date,adj_factor"),
            ("daily_basic", {"ts_code": "600519.SH", "start_date": "20240102", "end_date": "20240105"}, "ts_code,trade_date,total_mv,total_share"),
            ("stk_limit", {"ts_code": "600519.SH", "start_date": "20240102", "end_date": "20240105"}, "ts_code,trade_date,up_limit,down_limit"),
            ("dividend", {"ts_code": "600519.SH"}, "ts_code,end_date,ex_date,cash_div_tax"),
            ("suspend_d", {"ts_code": "600519.SH", "start_date": "20240102", "end_date": "20240105"}, "ts_code,trade_date,suspend_type"),
            ("namechange", {"ts_code": "600519.SH"}, "ts_code,name,start_date,end_date"),
            ("index_daily", {"ts_code": "000300.SH", "start_date": "20240102", "end_date": "20240105"}, "ts_code,trade_date,close"),
            ("balancesheet", {"ts_code": "600519.SH", "period": "20231231"}, "ts_code,ann_date,end_date,total_hldr_eqy_exc_min_int"),
            ("fina_indicator", {"ts_code": "600519.SH", "period": "20231231"}, "ts_code,ann_date,end_date,bps"),
            ("balancesheet_vip", {"period": "20231231", "limit": 5}, "ts_code,ann_date,end_date,total_hldr_eqy_exc_min_int"),
            ("fina_indicator_vip", {"period": "20231231", "limit": 5}, "ts_code,ann_date,end_date,bps"),
        ]
        results: dict[str, dict[str, Any]] = {}
        for api, params, fields in probes:
            try:
                rows = self.query(api, params, fields)
                results[api] = {"ok": True, "sample_rows": len(rows)}
            except TushareError as exc:
                results[api] = {"ok": False, "code": exc.code, "error": str(exc)}
        core_required = ("trade_cal", "stock_basic", "daily", "adj_factor", "daily_basic", "dividend", "suspend_d", "index_daily")
        vip_required = ("balancesheet_vip", "fina_indicator_vip")
        core_ok = all(results[k]["ok"] for k in core_required)
        vip_ok = all(results[k]["ok"] for k in vip_required)
        single_fin_ok = results["balancesheet"]["ok"] and results["fina_indicator"]["ok"]
        return {
            "core_ok": core_ok,
            "vip_financial_ok": vip_ok,
            "single_financial_ok": single_fin_ok,
            "full_market_ready": core_ok and vip_ok,
            "smoke30_ready": core_ok and (vip_ok or single_fin_ok),
            "endpoints": results,
        }
