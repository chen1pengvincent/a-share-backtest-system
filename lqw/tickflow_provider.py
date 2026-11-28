"""Explicit TickFlow access. Credentials never enter URLs, receipts or logs.

The public and authenticated services are selected explicitly. Raw prices are
requested for daily observations; financial and event replies remain original
evidence until their units and historical visibility have been qualified.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

import httpx

from .data import canonical, _decode, DataError

PUBLIC_URL = "https://free-api.tickflow.org"
AUTH_URL = "https://api.tickflow.org"
ENDPOINTS = {
    "/v1/klines", "/v1/klines/batch", "/v1/klines/ex-factors",
    "/v1/instruments", "/v1/universes", "/v1/universes/CN_Equity_A",
    "/v1/universes/CN_Equity_A_Expired", "/v1/financials/shares",
    "/v1/financials/income", "/v1/financials/balance-sheet",
    "/v1/financials/cash-flow", "/v1/financials/metrics",
}
MAX_BODY = 32 * 1024 * 1024
SHANGHAI = ZoneInfo("Asia/Shanghai")


def midnight_ms(day):
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("日期必须使用 YYYY-MM-DD")
    return int(datetime.fromisoformat(day).replace(tzinfo=SHANGHAI).timestamp() * 1000)


class TickFlowClient:
    def __init__(self, api_key=None, *, transport=None, min_interval=1.25, sleep=time.sleep):
        if api_key is not None and (not isinstance(api_key, str) or not 8 <= len(api_key) <= 512
                                   or any(c.isspace() or ord(c) < 32 for c in api_key)):
            raise ValueError("TickFlow 密钥格式不正确")
        self.base_url = AUTH_URL if api_key is not None else PUBLIC_URL
        self._key = api_key
        self._client = httpx.Client(transport=transport, follow_redirects=False, trust_env=False,
                                    timeout=httpx.Timeout(30, connect=10))
        self._interval, self._sleep, self._last = min_interval, sleep, None

    def __repr__(self):
        return f"TickFlowClient(base_url={self.base_url!r}, credentials='<redacted>')"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._client.close()

    def request(self, path, params=None, *, output_dir=None):
        params = {} if params is None else dict(params)
        if path not in ENDPOINTS or any(str(k).lower() in {"token", "api_key", "x-api-key", "authorization"} for k in params):
            raise ValueError("不支持的 TickFlow 请求")
        encoded = canonical(params)
        if self._key and self._key.encode() in encoded:
            raise ValueError("请求参数不能包含密钥")
        if self._last is not None:
            self._sleep(max(0, self._interval - (time.monotonic() - self._last)))
        self._last = time.monotonic()
        receipt = {"provider": "tickflow", "base_url": self.base_url, "path": path,
                   "params": params, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                   "accepted": False, "status": "not_sent", "data": None}
        headers = {"x-api-key": self._key} if self._key else {}
        try:
            with self._client.stream("GET", self.base_url + path, params=params, headers=headers) as response:
                receipt["http_status"] = response.status_code
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_BODY:
                        raise DataError("RESPONSE_TOO_LARGE")
                    chunks.append(chunk)
                raw = b"".join(chunks)
            if self._key and self._key.encode() in raw:
                raise DataError("CREDENTIAL_REFLECTION")
            value = _decode(raw)
            if self._key and self._key.encode() in canonical(value):
                raise DataError("CREDENTIAL_REFLECTION")
            code = receipt["http_status"]
            if code == 200:
                if not isinstance(value, dict) or "data" not in value or value["data"] is None:
                    raise DataError("RESPONSE_SCHEMA")
                receipt.update(status="accepted", accepted=True, data=value["data"])
            else:
                receipt["status"] = {401: "credential_invalid", 403: "permission_denied",
                                     404: "not_found", 429: "rate_limited"}.get(code, "http_error")
                # Fixed diagnostics only. Vendor text may echo request credentials.
                if isinstance(value, dict) and isinstance(value.get("code"), str) and re.fullmatch(r"[A-Z0-9_]{1,80}", value["code"]):
                    receipt["provider_code"] = value["code"]
            receipt["body_sha256"] = hashlib.sha256(raw).hexdigest()
            if output_dir is not None:
                root = Path(output_dir)
                root.mkdir(parents=True, exist_ok=True)
                target = root / (receipt["body_sha256"] + ".json")
                if not target.exists():
                    target.write_bytes(raw)
                receipt["body_file"] = str(target.resolve())
        except httpx.HTTPError as exc:
            receipt["status"] = "network_timeout" if isinstance(exc, httpx.TimeoutException) else "network_error"
        except (DataError, ValueError, TypeError) as exc:
            receipt.update(status="response_unrecognized", accepted=False, data=None)
            if isinstance(exc, DataError):
                receipt["diagnostic"] = str(exc)
        receipt["elapsed_seconds"] = round(time.monotonic() - self._last, 3)
        return receipt

    def daily(self, symbol, start, end, *, count=10000, output_dir=None):
        if not re.fullmatch(r"\d{6}\.(SH|SZ)", symbol) or type(count) is not int or not 1 <= count <= 10000:
            raise ValueError("日线查询需要沪深证券代码及 1—10000 的数量")
        lo, hi = midnight_ms(start), midnight_ms(end)
        if lo > hi:
            raise ValueError("起始日期晚于结束日期")
        return self.request("/v1/klines", {"symbol": symbol, "period": "1d", "adjust": "none",
                            "count": count, "start_time": lo, "end_time": hi + 86_400_000 - 1}, output_dir=output_dir)


def daily_rows(receipt):
    """Only unadjusted OHLC enters this view. Volume keeps the supplier's unit.

    Coverage, suspension and historical market status require other evidence;
    no missing row is fabricated. The returned prices are not a tradability claim.
    """
    p = receipt.get("params", {})
    if not receipt.get("accepted") or receipt.get("path") != "/v1/klines" or p.get("period") != "1d" or p.get("adjust") != "none":
        raise ValueError("只允许已取得的未复权日线")
    data = receipt["data"]
    required = ("timestamp", "open", "high", "low", "close", "volume", "amount")
    if not isinstance(data, dict) or any(not isinstance(data.get(k), list) for k in required):
        raise ValueError("日线列不完整")
    n = len(data["timestamp"])
    if any(len(data[k]) != n for k in required) or n > p["count"]:
        raise ValueError("日线列长度不一致")
    rows, previous = [], None
    for i, stamp in enumerate(data["timestamp"]):
        if type(stamp) is not int:
            raise ValueError("日线时间戳不正确")
        day = datetime.fromtimestamp(stamp / 1000, SHANGHAI).date().isoformat()
        if previous is not None and day <= previous:
            raise ValueError("日线日期重复或未按日期递增")
        if not p["start_time"] <= stamp <= p["end_time"]:
            raise ValueError("返回日期超出请求区间")
        values = {k: data[k][i] for k in required if k != "timestamp"}
        if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values.values()):
            raise ValueError("日线数值不正确")
        row = {"security_id": p["symbol"], "date": day, **values,
               "price_basis": "raw", "volume_unit": "provider_unspecified",
               "amount_unit": "provider_unspecified", "source_sha256": receipt["body_sha256"]}
        rows.append(row)
        previous = day
    return {"rows": rows, "at_limit": n == p["count"], "coverage_verified": False}
