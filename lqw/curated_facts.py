"""Self-contained loader and SHA-256 verifier for bundled curated public facts.

All curated facts live inside the repository under ``curated_facts/`` so that
any user cloning the repository can reproduce the signed precision baseline
using only their own Tushare token, with zero external private files.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import json
import os
from pathlib import Path
from typing import Any

from .data_integrity import sha256


_VERIFIED_CACHE: dict[tuple[str, int], dict[str, Any]] = {}


def resolve_repo_root() -> Path:
    """Locate repository root cleanly for both editable installs and cwd invocations."""
    env_root = os.environ.get("ASHARE_REPO_ROOT")
    candidates = []
    if env_root:
        candidates.append(Path(env_root).expanduser().resolve())
    candidates.append(Path(__file__).resolve().parents[1])
    candidates.append(Path.cwd().resolve())
    for cand in candidates:
        if (cand / "curated_facts" / "curated_manifest.json").is_file():
            return cand
    return Path(__file__).resolve().parents[1]


def curated_root(base: str | Path | None = None) -> Path:
    if base is not None:
        return Path(base).expanduser().resolve()
    return resolve_repo_root() / "curated_facts"


def verify_curated_facts(base: str | Path | None = None, *, use_cache: bool = True) -> dict[str, Any]:
    """Verify every bundled curated fact file against curated_manifest.json."""
    root = curated_root(base)
    manifest_path = root / "curated_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"缺少内置核验事实清单: {manifest_path}。"
            "请在项目根目录使用 `pip install -e .` 安装，或设置环境变量 ASHARE_REPO_ROOT 指向项目目录。"
        )
    manifest_stat = manifest_path.stat()
    cache_key = (str(root), manifest_stat.st_mtime_ns)
    if use_cache and cache_key in _VERIFIED_CACHE:
        cached = _VERIFIED_CACHE[cache_key]
        # Re-check file mtimes quickly so tampering after first read is still caught
        if all(
            (root / name).is_file() and (root / name).stat().st_mtime_ns == mtime_ns
            for name, mtime_ns in cached["_mtimes"].items()
        ):
            return cached["result"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files") or {}
    if not files:
        raise ValueError("curated_manifest.json 中缺少 files 字段")
    verified = {}
    mtimes: dict[str, int] = {}
    for name, info in files.items():
        path = root / name
        if not path.is_file():
            raise FileNotFoundError(f"内置核验事实文件缺失: {path}")
        actual = sha256(path)
        expected = info.get("sha256")
        if actual != expected:
            raise ValueError(f"内置核验事实文件摘要不匹配: {name} (expected={expected}, actual={actual})")
        verified[name] = actual
        mtimes[name] = path.stat().st_mtime_ns
    result = {
        "root": str(root),
        "manifest_sha256": sha256(manifest_path),
        "files_verified": len(verified),
        "files": verified,
        "manifest": manifest,
    }
    _VERIFIED_CACHE[cache_key] = {"_mtimes": mtimes, "result": result}
    return result


def _read_verified(name: str, base: str | Path | None = None) -> tuple[Any, str]:
    info = verify_curated_facts(base)
    path = Path(info["root"]) / name
    return json.loads(path.read_text(encoding="utf-8")), info["files"][name]


def load_issuer_equity_supplements(base: str | Path | None = None) -> tuple[dict[str, list[dict]], dict[str, Any]]:
    """Return issuer-verified ordinary equity events in precision_equity.py format."""
    payload, digest = _read_verified("issuer_equity_supplements.json", base)
    blocks = payload.get("blocks") or []
    rows: dict[str, list[dict]] = defaultdict(list)
    source_counts: dict[str, int] = {}
    seen: set[tuple[str, str, str]] = set()
    for block in blocks:
        source_counts[block["facts_sha256"]] = len(block.get("versions") or [])
        for v in block.get("versions") or []:
            code, end, pub = v["code"], v["period"], v["published"]
            key = (code, end, pub)
            if key in seen or pub < end or not v.get("primary_rows_matched") or len(v.get("source_sha256", "")) != 64:
                raise ValueError(f"无效发行人核定版本: {key}")
            seen.add(key)
            parent = Decimal(str(v["parent_equity_yuan"]))
            other = Decimal(str(v["other_equity_instruments_yuan"]))
            status = (
                "verified_zero_other_equity_supplement"
                if other == 0
                else "verified_other_equity_supplement"
            )
            rows[code].append(
                {
                    "ts_code": code,
                    "end_date": end,
                    "ann_date": pub,
                    "f_ann_date": pub,
                    "report_type": "1",
                    "update_flag": "2",
                    "total_hldr_eqy_exc_min_int": parent,
                    "oth_eqt_tools": other,
                    "source_sha256": v["source_sha256"],
                    "issuer_status": status,
                }
            )
    meta = {
        "curated_sha256": digest,
        "blocks": source_counts,
        "versions": len(seen),
        "raw_blocks": blocks,
    }
    return dict(rows), meta


def load_corporate_curated_facts(base: str | Path | None = None) -> tuple[dict[str, Any], str]:
    return _read_verified("corporate_curated_facts.json", base)


def load_historical_rule_catalog(base: str | Path | None = None) -> tuple[dict[str, Any], str]:
    payload, digest = _read_verified("historical_rule_catalog.json", base)
    return payload.get("historical_rule_catalog") or {}, digest


def load_security_aliases(base: str | Path | None = None) -> tuple[dict[str, list[dict]], str]:
    payload, digest = _read_verified("security_aliases.json", base)
    by_code: dict[str, list[dict]] = {}
    for sec in payload.get("securities") or []:
        by_code[sec["code"]] = sec.get("provider_addresses") or []
    return by_code, digest


def load_canonical_security_ids(base: str | Path | None = None) -> dict[str, str]:
    payload, _ = _read_verified("security_aliases.json", base)
    return dict(payload.get("canonical_security_ids") or {})


def load_delisted_share_facts(base: str | Path | None = None) -> tuple[dict[str, list[dict]], str]:
    return _read_verified("delisted_share_facts.json", base)


def load_smoke30_codes(base: str | Path | None = None) -> tuple[list[str], list[str], str]:
    payload, digest = _read_verified("smoke30_codes.json", base)
    return list(payload.get("codes") or []), list(payload.get("all_codes") or []), digest
