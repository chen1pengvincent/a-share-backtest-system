"""Tests for the self-contained V0.1.0 bootstrap, curated_facts, Tushare client, and CLI."""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import pytest

from lqw import cli
from lqw.curated_facts import (
    load_corporate_curated_facts,
    load_delisted_share_facts,
    load_historical_rule_catalog,
    load_issuer_equity_supplements,
    load_security_aliases,
    load_smoke30_codes,
    verify_curated_facts,
)
from lqw.precision_bootstrap import (
    activate_panel,
    build_panel_from_raw,
    resolve_current_panel,
    verify_panel,
)
from lqw.tushare_client import TushareError, redact_token, resolve_token, save_local_token


def test_curated_facts_manifest_and_loaders():
    verified = verify_curated_facts()
    assert verified["files_verified"] == 6
    assert len(verified["manifest_sha256"]) == 64

    issuer_by_code, issuer_info = load_issuer_equity_supplements()
    assert len(issuer_info["blocks"]) == 8
    assert issuer_info["versions"] == 1302
    assert "002142.SZ" in issuer_by_code
    assert len(issuer_by_code["002142.SZ"]) > 0

    corp, corp_sha = load_corporate_curated_facts()
    assert len(corp_sha) == 64
    assert len(corp["share_exchanges"]) >= 3
    assert len(corp["share_transfers"]) >= 1
    assert len(corp["corporate_price_reviews"]) >= 11

    catalog, rules_sha = load_historical_rule_catalog()
    assert len(rules_sha) == 64
    assert isinstance(catalog, dict) and catalog

    aliases, _ = load_security_aliases()
    assert len(aliases) >= 4

    delisted, _ = load_delisted_share_facts()
    assert isinstance(delisted, dict)

    codes, all_codes, _ = load_smoke30_codes()
    assert len(codes) == 30
    assert len(all_codes) >= 30
    assert "000001.SZ" in codes
    assert "002142.SZ" in codes


def test_token_redaction_and_local_storage(tmp_path, monkeypatch):
    secret = "abcdef1234567890secretTOKEN"
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("TUSHARE_PRO_TOKEN", raising=False)

    assert secret not in redact_token(f"request failed with token={secret}", secret)
    assert "***REDACTED***" in redact_token(f"token={secret}", secret)

    saved = save_local_token(secret, tmp_path)
    assert saved.is_file()
    token, source = resolve_token(work_dir=tmp_path, interactive=False)
    assert token == secret
    assert source == "work_dir:.tushare_token"

    monkeypatch.setenv("TUSHARE_TOKEN", "env_token_1234567890")
    token2, source2 = resolve_token(work_dir=tmp_path, interactive=False)
    assert token2 == "env_token_1234567890"
    assert source2 == "env:TUSHARE_TOKEN"

    with pytest.raises(TushareError):
        resolve_token(token_arg="short", work_dir=tmp_path, interactive=False)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_synthetic_end_to_end_panel_build_and_verify(tmp_path):
    raw_dir = tmp_path / "raw" / "custom"
    cal = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    _write_json(raw_dir / "meta" / "trade_cal.json", {"start": cal[0], "end": cal[-1], "calendar": cal, "rows": []})
    _write_json(
        raw_dir / "meta" / "stock_basic.json",
        {
            "end": cal[-1],
            "securities": [
                {
                    "ts_code": "600519.SH",
                    "symbol": "600519",
                    "name": "贵州茅台",
                    "market": "主板",
                    "exchange": "SSE",
                    "list_status": "L",
                    "list_date": "20010827",
                    "delist_date": None,
                }
            ],
        },
    )
    _write_json(
        raw_dir / "benchmarks" / "CSI300.json",
        {
            "name": "CSI300",
            "ts_code": "000300.SH",
            "end": cal[-1],
            "rows": [{"ts_code": "000300.SH", "trade_date": d.replace("-", ""), "close": 3400.0 + i} for i, d in enumerate(cal)],
        },
    )
    _write_json(raw_dir / "namechange" / "600519.SH.json", {"ts_code": "600519.SH", "rows": []})
    _write_json(
        raw_dir / "daily" / "600519.SH.json",
        {
            "ts_code": "600519.SH",
            "rows": [
                {
                    "ts_code": "600519.SH",
                    "trade_date": d.replace("-", ""),
                    "open": 1700.0,
                    "high": 1710.0,
                    "low": 1690.0,
                    "close": 1705.0 + i,
                    "pre_close": 1700.0,
                    "vol": 10000.0,
                    "amount": 1700000.0,
                }
                for i, d in enumerate(cal)
            ],
        },
    )
    _write_json(
        raw_dir / "adj_factor" / "600519.SH.json",
        {
            "ts_code": "600519.SH",
            "rows": [{"ts_code": "600519.SH", "trade_date": d.replace("-", ""), "adj_factor": 8.1234} for d in cal],
        },
    )
    _write_json(
        raw_dir / "daily_basic" / "600519.SH.json",
        {
            "ts_code": "600519.SH",
            "rows": [
                {
                    "ts_code": "600519.SH",
                    "trade_date": d.replace("-", ""),
                    "turnover_rate": 0.2,
                    "turnover_rate_f": 0.4,
                    "volume_ratio": 1.1,
                    "pe": 30.0,
                    "pe_ttm": 29.5,
                    "pb": 10.0,
                    "ps": 15.0,
                    "ps_ttm": 14.5,
                    "dv_ratio": 1.8,
                    "dv_ttm": 1.8,
                    "total_share": 125619.78,
                    "float_share": 125619.78,
                    "free_share": 50000.0,
                    "total_mv": 214000000.0,
                    "circ_mv": 214000000.0,
                }
                for d in cal
            ],
        },
    )
    _write_json(raw_dir / "suspend_d" / "600519.SH.json", {"ts_code": "600519.SH", "rows": []})
    _write_json(raw_dir / "dividend" / "600519.SH.json", {"ts_code": "600519.SH", "rows": []})
    _write_json(
        raw_dir / "balancesheet" / "code_600519.SH.json",
        {
            "ts_code": "600519.SH",
            "rows": [
                # Reconciled blank oth_eqt_tools row (total = sum of components)
                {
                    "ts_code": "600519.SH",
                    "ann_date": "20231021",
                    "f_ann_date": "20231021",
                    "end_date": "20230930",
                    "report_type": "1",
                    "comp_type": "1",
                    "update_flag": "1",
                    "total_hldr_eqy_exc_min_int": 210000000000.0,
                    "oth_eqt_tools": None,
                    "oth_eqt_tools_p_shr": None,
                    "oth_eq_ppbond": None,
                    "total_share": 1256197800.0,
                    "cap_rese": 1374964415.72,
                    "surplus_rese": 628098900.0,
                    "undistr_porfit": 206740738884.28,
                    "special_rese": 0.0,
                    "oth_comp_income": 0.0,
                    "forex_differ": 0.0,
                    "ordin_risk_reser": 0.0,
                    "treasury_share": 0.0,
                    "invest_loss_unconf": 0.0,
                    "total_assets": 250000000000.0,
                    "total_liab": 40000000000.0,
                },
                # Known positive oth_eqt_tools row for negative-control verification (must NOT be zeroed when masked)
                {
                    "ts_code": "600519.SH",
                    "ann_date": "20230426",
                    "f_ann_date": "20230426",
                    "end_date": "20230331",
                    "report_type": "1",
                    "comp_type": "1",
                    "update_flag": "1",
                    "total_hldr_eqy_exc_min_int": 205000000000.0,
                    "oth_eqt_tools": 5000000000.0,
                    "oth_eqt_tools_p_shr": 5000000000.0,
                    "oth_eq_ppbond": None,
                    "total_share": 1256197800.0,
                    "cap_rese": 1374964415.72,
                    "surplus_rese": 628098900.0,
                    "undistr_porfit": 196740738884.28,
                    "special_rese": 0.0,
                    "oth_comp_income": 0.0,
                    "forex_differ": 0.0,
                    "ordin_risk_reser": 0.0,
                    "treasury_share": 0.0,
                    "invest_loss_unconf": 0.0,
                    "total_assets": 245000000000.0,
                    "total_liab": 40000000000.0,
                },
            ],
        },
    )
    _write_json(raw_dir / "bps" / "code_600519.SH.json", {"ts_code": "600519.SH", "rows": []})
    _write_json(
        raw_dir / "collection-summary.json",
        {
            "schema": "ashare-raw-collection-v1",
            "profile": "custom",
            "start": cal[0],
            "end": cal[-1],
            "target_codes": ["600519.SH"],
            "query_codes": ["600519.SH"],
        },
    )

    panel_dir = tmp_path / "releases" / "custom-test"
    built = build_panel_from_raw(raw_dir, panel_dir, quiet=True)
    assert built["negative_controls"]["known_positive"] == 1
    assert built["negative_controls"]["accepted_false_positives"] == 0
    assert built["coverage"]["backtest_2012_traded"]["positive_equity_coverage_pct"] == 100.0

    activate_panel(tmp_path, panel_dir, bind_repo_config=False)
    assert resolve_current_panel(tmp_path) == panel_dir.resolve()

    verified = verify_panel(panel_dir, run_backtest_smoke=False, quiet=True)
    assert verified["status"] == "PASS"
    assert verified["recomputed_2012_positive_equity_pb_coverage_pct"] == 100.0
    assert verified["recomputed_2012_adj_factor_missing_rows"] == 0


def test_cli_doctor_offline(tmp_path, capsys):
    rc = cli.main(["doctor", "--work", str(tmp_path), "--skip-network"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["curated_facts"]["ok"] is True
    assert out["curated_facts"]["files_verified"] == 6
    assert out["modules"]["scipy"]["ok"] is True
    assert out["sqlite"]["ok"] is True
    assert out["sqlite"]["journal_mode"] in ("WAL", "DELETE")


def test_curated_manifest_total_bytes_exact():
    verified = verify_curated_facts()
    manifest = verified["manifest"]
    expected_total = sum(info["bytes"] for info in manifest["files"].values())
    assert manifest["total_bytes"] == expected_total


def test_tushare_query_all_honors_has_more_and_server_caps():
    from lqw.tushare_client import TushareClient

    client = TushareClient("mock_token_1234567890", min_interval=0.0)
    calls: list[tuple[str, dict]] = []

    def fake_query_page(api_name, params=None, fields=None):
        calls.append((api_name, dict(params or {})))
        offset = int((params or {}).get("offset", 0))
        # Simulate Tushare balancesheet_vip server cap at 2000 rows even when caller passes page_size=5000
        if offset == 0:
            return ([{"id": i} for i in range(2000)], True)
        if offset == 2000:
            return ([{"id": i} for i in range(2000, 3500)], False)
        return ([], False)

    client.query_page = fake_query_page  # type: ignore[method-assign]
    rows = client.query_all("balancesheet_vip", {"period": "20241231"}, page_size=5000)
    assert len(rows) == 3500
    assert len(calls) == 2
    assert calls[0][1]["limit"] == TushareClient.API_PAGE_LIMITS["balancesheet_vip"] == 2000
    assert calls[1][1]["offset"] == 2000

    # Also test server cap smaller than limit when has_more=True
    calls2: list[dict] = []

    def fake_short_has_more(api_name, params=None, fields=None):
        calls2.append(dict(params or {}))
        offset = int((params or {}).get("offset", 0))
        if offset == 0:
            return ([{"id": i} for i in range(500)], True)
        return ([{"id": i} for i in range(500, 800)], False)

    client.query_page = fake_short_has_more  # type: ignore[method-assign]
    rows2 = client.query_all("namechange", {"start_date": "20240101"}, page_size=5000)
    assert len(rows2) == 800
    assert calls2[0]["limit"] == 1000
    assert calls2[1]["offset"] == 500


def test_dividends_normalization_exclusions_price_reviews_and_quarantine(tmp_path):
    from lqw.precision_bootstrap import _extract_nested_sids, _is_a_share_code, _normalize_dividends

    assert _is_a_share_code("600519.SH") is True
    assert _is_a_share_code("688001.SH") is True
    assert _is_a_share_code("000001.SZ") is True
    assert _is_a_share_code("300750.SZ") is True
    assert _is_a_share_code("900901.SH") is False  # B-share excluded
    assert _is_a_share_code("200002.SZ") is False  # B-share excluded
    assert _is_a_share_code("430047.BJ") is False  # BSE excluded

    corp_curated, _ = load_corporate_curated_facts()
    # Verify nested sid extraction catches exclusions & price reviews
    ex0_sids: set[str] = set()
    _extract_nested_sids(corp_curated["reviewed_distribution_exclusions"][0], ex0_sids)
    assert "VENDOR_IDENTITY_SZSE_002142_20070719" in ex0_sids
    pr0_sids: set[str] = set()
    _extract_nested_sids(corp_curated["corporate_price_reviews"][0], pr0_sids)
    assert "VENDOR_IDENTITY_SSE_600089_19970618" in pr0_sids

    raw_dir = tmp_path / "raw"
    cal = ["2017-11-15", "2017-11-16", "2023-07-17", "2023-07-18", "2024-05-09", "2024-05-10", "2024-06-03", "2024-06-04"]
    _write_json(
        raw_dir / "dividend" / "batch.json",
        {
            "rows": [
                # 1) Ningbo Bank 2017-11-16 preferred-share misattributed dividend -> MUST be excluded!
                {
                    "ts_code": "002142.SZ",
                    "div_proc": "实施",
                    "ex_date": "20171116",
                    "record_date": "20171115",
                    "imp_ann_date": "20171110",
                    "pay_date": "20171116",
                    "cash_div_tax": 4.6,
                    "stk_div": 0.0,
                },
                # 2) TBEA 2023-07-18 -> MUST apply corporate_price_reviews override (1.12 cash, 0.3 bonus)
                {
                    "ts_code": "600089.SH",
                    "div_proc": "实施",
                    "ex_date": "20230718",
                    "record_date": "20230717",
                    "imp_ann_date": "20230712",
                    "pay_date": "20230718",
                    "cash_div_tax": 1.11,
                    "stk_div": 0.29,
                },
                # 3) Missing record_date (repaired to prev trading day 2024-05-09) & valid imp_ann_date
                {
                    "ts_code": "600519.SH",
                    "div_proc": "实施",
                    "ex_date": "20240510",
                    "record_date": None,
                    "imp_ann_date": "20240508",
                    "pay_date": "20240510",
                    "cash_div_tax": 10.0,
                    "stk_div": 0.0,
                },
                # 4) Dirty row: inverted imp_ann_date > ex_date -> MUST quarantine to issues
                {
                    "ts_code": "600519.SH",
                    "div_proc": "实施",
                    "ex_date": "20240604",
                    "record_date": "20240603",
                    "imp_ann_date": "20240610",
                    "pay_date": "20240604",
                    "cash_div_tax": 5.0,
                    "stk_div": 0.0,
                },
                # 5) Dirty row: negative cash -> MUST quarantine to issues
                {
                    "ts_code": "600519.SH",
                    "div_proc": "实施",
                    "ex_date": "20240510",
                    "record_date": "20240509",
                    "imp_ann_date": "20240501",
                    "cash_div_tax": -1.5,
                    "stk_div": 0.0,
                },
            ]
        },
    )
    sec_by_code = {
        "002142.SZ": {"security_id": "VENDOR_IDENTITY_SZSE_002142_20070719", "code": "002142.SZ"},
        "600089.SH": {"security_id": "VENDOR_IDENTITY_SSE_600089_19970618", "code": "600089.SH"},
        "600519.SH": {"security_id": "VENDOR_IDENTITY_SSE_600519_20010827", "code": "600519.SH"},
    }
    dists, _, issues = _normalize_dividends(
        raw_dir,
        sec_by_code,
        corp_curated,
        calendar=cal,
        start_iso="2017-01-01",
        end_iso="2024-12-31",
    )
    # Preferred share dividend excluded
    assert not any(d["security_id"] == "VENDOR_IDENTITY_SZSE_002142_20070719" and d["ex_date"] == "2017-11-16" for d in dists)
    # Price review applied to 600089.SH
    tbea = [d for d in dists if d["security_id"] == "VENDOR_IDENTITY_SSE_600089_19970618" and d["ex_date"] == "2023-07-18"]
    assert len(tbea) == 1
    assert tbea[0]["cash_gross_per_share"] == "1.12"
    assert tbea[0]["bonus_ratio"] == "0.3"
    # Missing record_date row repaired to previous trading day 2024-05-09
    mt = [d for d in dists if d["security_id"] == "VENDOR_IDENTITY_SSE_600519_20010827" and d["ex_date"] == "2024-05-10"]
    assert len(mt) == 1
    assert mt[0]["record_date"] == "2024-05-09"
    # Inverted imp_ann_date & negative cash rows quarantined to issues
    reasons = {i["reason"] for i in issues}
    assert "negative_cash_or_bonus" in reasons
    assert "implementation_announcement_after_ex_date" in reasons


def test_store_standard_sqlite_fallback_and_circ_mv_unit_none(tmp_path, monkeypatch):
    import numpy as np
    from lqw import store as store_mod

    # Simulate standard Python 3.11-3.13 SQLite 3.45.0
    monkeypatch.setattr(store_mod.sqlite3, "sqlite_version_info", (3, 45, 0))
    # Default Store still enforces strict 3.51.3
    with pytest.raises(store_mod.StoreError):
        store_mod.Store(tmp_path / "strict-ws")
    # Standard-SQLite mode succeeds cleanly using DELETE journal mode
    st = store_mod.Store(tmp_path / "compat-ws", allow_standard_sqlite=True)
    assert st._journal_mode == "DELETE"
    with st.connect() as db:
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert row is not None

    # Verify missing circ_mv_unit uses 3 ("none") and delisting flag works
    raw_dir = tmp_path / "raw" / "custom"
    cal = ["2024-01-02", "2024-01-03"]
    _write_json(raw_dir / "meta" / "trade_cal.json", {"start": cal[0], "end": cal[-1], "calendar": cal, "rows": []})
    _write_json(
        raw_dir / "meta" / "stock_basic.json",
        {
            "end": cal[-1],
            "securities": [
                {
                    "ts_code": "600999.SH",
                    "symbol": "600999",
                    "name": "测试退",
                    "market": "主板",
                    "exchange": "SSE",
                    "list_status": "D",
                    "list_date": "20100101",
                    "delist_date": "20240103",
                }
            ],
        },
    )
    _write_json(raw_dir / "benchmarks" / "CSI300.json", {"rows": []})
    _write_json(raw_dir / "namechange" / "600999.SH.json", {"rows": [{"ts_code": "600999.SH", "name": "测试退", "start_date": "20240102", "end_date": "20240103"}]})
    _write_json(
        raw_dir / "daily" / "600999.SH.json",
        {"rows": [{"ts_code": "600999.SH", "trade_date": "20240102", "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "pre_close": 1.0, "vol": 100.0, "amount": 10.0}]},
    )
    _write_json(raw_dir / "adj_factor" / "600999.SH.json", {"rows": [{"ts_code": "600999.SH", "trade_date": "20240102", "adj_factor": 1.0}]})
    _write_json(raw_dir / "daily_basic" / "600999.SH.json", {"rows": []})
    _write_json(raw_dir / "suspend_d" / "600999.SH.json", {"rows": []})
    _write_json(raw_dir / "dividend" / "600999.SH.json", {"rows": []})
    _write_json(raw_dir / "balancesheet" / "code_600999.SH.json", {"rows": []})
    _write_json(raw_dir / "bps" / "code_600999.SH.json", {"rows": []})
    _write_json(raw_dir / "collection-summary.json", {"profile": "custom", "start": cal[0], "end": cal[-1], "target_codes": ["600999.SH"], "query_codes": ["600999.SH"]})

    panel_dir = tmp_path / "rel"
    build_panel_from_raw(raw_dir, panel_dir, quiet=True)
    bars = np.load(panel_dir / "bars.npz")
    assert (bars["circ_mv_unit"] == 3).all()
    assert (bars["delisting"] == 1).all()
    assert (bars["financial_pb_observed"] == 0).all()

