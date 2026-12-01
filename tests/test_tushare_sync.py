from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.tushare_sync import (MARKETS, endpoint_info, endpoint_mode, plan_endpoint, project_rows, roster_batches,
                              scope_index, select_roster, validate_selection)


def test_selected_fields_cannot_hide_missing_date_or_out_of_window_minute():
    from lqw.tushare_catalog_jobs import catalog_entries
    entries = {row["api"]: row for row in catalog_entries()["entries"]}
    stocks = [{"ts_code": "000001.SZ", "board": "sz_main", "list_date": "19910403"}]
    day = "2026-11-27"
    opts = dict(fields=["close"], params={"ts_code": "000001.SZ", "freq": "1min",
                "start_date": day + " 09:30:00", "end_date": day + " 10:00:00"})
    batch = plan_endpoint(entries["stk_mins"], day, day, ["sz_main"], stocks, **opts)[0]
    row = {"ts_code": "000001.SZ", "trade_time": day + " 10:00:00", "close": "11.02"}
    assert project_rows(batch, [row], stocks) == [{"close": "11.02"}]
    for stamp in (day + " 14:59:00", day, None):
        with pytest.raises(ResearchBlocked, match="分钟"):
            project_rows(batch, [{**row, "trade_time": stamp}], stocks)
    batch = plan_endpoint(entries["daily"], day, day, ["sz_main"], stocks, fields=["close"])[0]
    for stamp in (None, "20261127-extra"):
        with pytest.raises(ResearchBlocked, match="行情日期"):
            project_rows(batch, [{"ts_code": "000001.SZ", "close": "11.02", "trade_date": stamp}], stocks)


@pytest.mark.parametrize("doc,day,security_field,sz_code,sh_code,params", [
    ("363", "2025-01-02", "con_code", "002117.SZ", "603662.SH", {"ts_code": "BK1184.DC"}),
    ("399", "2025-08-12", "ts_code", "002936.SZ", "603993.SH", {}),
])
def test_stock_pairs_and_concept_members_respect_selected_board(doc, day, security_field, sz_code, sh_code, params):
    from lqw.tushare_catalog import entry_for
    cfg = entry_for(doc)
    roster = [{"ts_code": sz_code, "board": "sz_main", "list_date": "20100101"}]
    assert endpoint_info(cfg)["market_applies"]
    batch = plan_endpoint(cfg, day, day, ["sz_main"], roster, ["name"], params)[0]
    rows = [{**dict.fromkeys(batch["fields"]), **params, security_field: code,
             "trade_date": day.replace("-", ""), "name": code} for code in (sz_code, sh_code)]
    assert project_rows(batch, rows, roster) == [{"name": sz_code}]
    if doc == "363":
        filter_key, value = "con_code", sz_code
    else:
        filter_key, value = "hk_code", "06196.HK"
    batch = plan_endpoint(cfg, day, day, ["sz_main"], roster, ["name"], {**params, filter_key: value})[0]
    wrong = {**dict.fromkeys(batch["fields"]), **rows[0], filter_key: "other"}
    with pytest.raises(ResearchBlocked, match=filter_key):
        project_rows(batch, [wrong], roster)


def entry(api, inputs, outputs, *, required=(), product="股票数据", **options):
    return {"id": api, "api": api, "title": api, "product": product, "transport": "http", "query_mode": "dated",
            "inputs":[{"name": n, "type":"str", "required":n in required} for n in inputs.split()],
            "outputs":[{"name": n, "default":True} for n in outputs.split()], **options}


def master(code, market, listed="20000101", ended="", status="L", currency="CNY"):
    return {"ts_code":code, "market":market, "exchange":{"SH":"SSE","SZ":"SZSE","BJ":"BSE"}[code[-2:]], "list_status":status,
            "list_date":listed, "delist_date":ended, "name":code, "curr_type":currency, "symbol":code[:6]}


def fixture_rows():
    return [master("600001.SH", "主板"), master("000002.SZ", "主板"), master("301000.SZ", "创业板"),
            master("688001.SH", "科创板"), master("920001.BJ", "北交所"), master("900001.SH", "主板", currency="USD"),
            master("200001.SZ", "主板", currency="HKD"), master("689001.SH", "CDR"),
            master("002001.SZ", "中小板", ended="20230131", status="D"), master("000003.SZ", "主板", status="P"),
            master("600002.SH", "主板", listed="20250101"), master("600003.SH", "主板", ended="20181231", status="D")]


def test_roster_requests_official_exchanges_and_statuses_then_inclusive_time_slice():
    batches = roster_batches(list(MARKETS))
    assert {(b["params"]["exchange"],b["params"]["list_status"]) for b in batches if b["api"]=="stock_basic"} == {
        (ex,status) for ex in ("SSE","SZSE","BSE") for status in ("L","D","P")}
    assert [b["api"] for b in batches].count("bse_mapping") == 1
    original=fixture_rows()
    rows=select_roster(original, list(MARKETS), "2023-01-02", "2023-01-31",
                       mappings=[{"o_code":"830001.BJ","n_code":"920001.BJ"}])
    assert len(rows)==7 and set(r["board"] for r in rows)==set(MARKETS)
    assert scope_index(rows)["830001.BJ"]==scope_index(rows)["920001.BJ"]
    assert [r["ts_code"] for r in rows if r["list_status"]=="D"]==["002001.SZ"]
    assert [r["ts_code"] for r in rows if r["list_status"]=="P"]==["000003.SZ"]
    assert not any("board" in row for row in original)
    assert not any(b["params"].get("exchange")=="SZSE" for b in roster_batches(["sh_main","star"]))


def test_date_or_code_batches_filter_before_projection_without_touching_originals():
    daily=entry("daily","ts_code trade_date start_date end_date","ts_code trade_date close")
    selected=select_roster(fixture_rows(), ["sz_main","gem"], "2023-01-30","2023-02-01")
    tasks=plan_endpoint(daily,"2023-01-30","2023-02-01",["sz_main","gem"], selected, ["close"],trade_days=["20230131","20230201"])
    assert [b["params"] for b in tasks]==[{"trade_date":"20230131"},{"trade_date":"20230201"}]
    raw=[{"ts_code":"002001.SZ","trade_date":"20230201","close":"7.001"},
         {"ts_code":"000003.SZ","trade_date":"20230201","close":"10.234"},
         {"ts_code":"688001.SH","trade_date":"20230201","close":"20.000"}]
    old=deepcopy(raw)
    assert project_rows(tasks[-1],raw,scope_index(selected))==[{"close":"10.234"}] and raw==old
    code=plan_endpoint(daily,"2023-01-30","2023-02-28",["sz_main","gem"],selected,["close"],{"ts_code":"000003.SZ"})
    assert code[0]["params"]=={"ts_code":"000003.SZ","start_date":"20230130","end_date":"20230228"}
    with pytest.raises(ResearchBlocked,match="代码不属于"):
        plan_endpoint(daily,"2023-01-30","2023-02-01",["sz_main","gem"],selected,["close"],{"ts_code":"688001.SH"})


def test_stock_basic_bse_calendar_and_company_report_cutoffs():
    calendar=entry("trade_cal","start_date end_date exchange","exchange cal_date is_open")
    assert {b["params"]["exchange"] for b in plan_endpoint(calendar,"2023-01-01","2023-12-31",["bj"],[])}=={"SSE"}
    fields="ts_code ann_date end_date assets"
    cfg=entry("balancesheet","ts_code ann_date period report_type",fields,required=["ts_code"],max_rows=1000)
    selected=select_roster(fixture_rows(),["sh_main"],"2023-01-01","2023-07-01")
    regular=plan_endpoint(cfg,"2023-01-01","2023-07-01",["sh_main"],selected,["assets"],{"report_type":"1"})
    assert {b["params"]["period"] for b in regular}=={"20230331","20230630"}
    assert all(b["params"]["ts_code"]=="600001.SH" and b["limit"]==100 for b in regular)
    vip=plan_endpoint({**cfg,"api":"balancesheet_vip"},"2023-01-01","2023-07-01",["sh_main"],selected,["assets"])
    assert [b["params"] for b in vip]==[{"period":"20230331"},{"period":"20230630"}]
    assert project_rows(vip[0],[{"ts_code":"600001.SH","ann_date":"20230420","end_date":"20230331","assets":"12"}],selected)==[{"assets":"12"}]


def test_custom_products_validate_scope_params_and_no_implicit_stock_filter():
    calendar=entry("index_daily","ts_code start_date end_date trade_date","ts_code trade_date close",required=["ts_code"],product="指数专题")
    assert endpoint_info(calendar)["market_applies"] is False and endpoint_mode(calendar)=="custom"
    with pytest.raises(ResearchBlocked,match="ts_code"):
        validate_selection(calendar,{})
    with pytest.raises(ResearchBlocked):
        validate_selection(calendar,{"token":"unacceptable","ts_code":"000300.SH"})
    vals=plan_endpoint(calendar,"2023-01-03","2023-01-04",[],[],["close"],{"ts_code":"000300.SH"})
    assert not vals[0]["market_filter"] and vals[0]["require_empty"]
    assert project_rows(vals[0],[{"ts_code":"000300.SH","trade_date":"20230103","close":"4321.23"}],[])==[{"close":"4321.23"}]
    assert endpoint_mode({**calendar,"query_mode":"write"})=="unavailable"
    assert endpoint_mode({**calendar,"transport":"sdk"})=="unavailable"


def test_large_universe_is_not_limited_to_30_and_intraday_needs_explicit_code():
    rows=[master(f"60{i:04d}.SH","主板") for i in range(75)]
    selected=select_roster(rows,list(MARKETS),"2023-01-01","2023-01-31")
    assert len(selected)==75
    mins=entry("stk_mins","ts_code freq start_date end_date","ts_code trade_time close",required=["ts_code","freq"])
    with pytest.raises(ResearchBlocked):
        validate_selection(mins,{})
    batches=plan_endpoint(mins,"2023-01-01","2023-01-13",["sh_main"],selected,["close"],{"ts_code":"600000.SH","freq":"5min"})
    assert len(batches)==3 and batches[0]["params"]["start_date"]=="2023-01-01 00:00:00"
    assert batches[-1]["params"]["end_date"]=="2023-01-13 23:59:59"


def test_million_report_partitions_are_random_access_and_resume_without_expansion():
    from lqw.tushare_catalog import entry_for
    import tracemalloc
    securities=[{**master(f"60{i:04d}.SH","主板","19900101"),"board":"sh_main"} for i in range(8000)]
    actual=entry_for("36")
    tracemalloc.start()
    try:
        plan=plan_endpoint(actual,"1990-01-01","2025-12-31",["sh_main"],securities,["total_assets"])
        assert len(plan)==8000*36*4
        index=1_000_003
        near_end=plan[index]
        assert plan[index:index+2]==[near_end,plan[index+1]]
        assert near_end["params"]=={"period":"20210630","ts_code":"600003.SH"}
        assert plan[-1]["params"]=={"period":"20251231","ts_code":"607999.SH"}
        assert tracemalloc.get_traced_memory()[1] < 24 * 1024 * 1024
    finally:
        tracemalloc.stop()
    reopened=plan_endpoint(actual,"1990-01-01","2025-12-31",["sh_main"],reversed(securities),["total_assets"])
    assert reopened[index]==near_end


def test_real_catalog_auto_rows_use_documented_parameters_and_raw_output_fields():
    from lqw.tushare_catalog import catalog, entry_for
    stocks=select_roster(fixture_rows(),list(MARKETS),"2023-03-28","2023-04-03")
    count=0
    for item in catalog()["entries"]:
        if endpoint_mode(item)!="auto":
            continue
        plan=plan_endpoint(item,"2023-03-28","2023-04-03",list(MARKETS),stocks)
        names={r["name"] for r in item["inputs"]}
        fields={r["name"] for r in item["outputs"]}
        assert all(set(b["params"])<=names and set(b["fields"])<=fields for b in plan), item["id"]
        assert len(plan)==len({b["dest"] for b in plan})
        count+=1
    assert count>100
    shibor=next(e for e in catalog()["entries"] if e["api"]=="shibor")
    b=plan_endpoint(shibor,"2023-03-30","2023-03-31",[],[],["1w"])[0]
    assert project_rows(b,[{"date":"20230330","1w":1.23}],[])==[{"1w":1.23}]
    assert endpoint_mode(entry_for("25"))=="auto"


def test_provider_cannot_reuse_a_different_window_and_explicit_event_dates_work():
    from lqw.tushare_catalog import entry_for
    rows=select_roster(fixture_rows(),["sh_main"],"2023-01-02","2024-03-01")
    config=entry("daily","ts_code start_date end_date trade_date","ts_code trade_date close")
    tasks=plan_endpoint(config,"2023-01-02","2024-03-01",["sh_main"],rows,["close"])
    assert len(tasks)==2
    with pytest.raises(ResearchBlocked,match="区间"):
        project_rows(tasks[0],[dict(ts_code="600001.SH",trade_date="20240202",close=1.25)],rows)
    div=plan_endpoint(entry_for("103"),"2023-03-01","2023-03-09",["sh_main"],rows,["cash_div"],{"ex_date":"2023-03-02"})
    assert len(div)==1 and div[0]["params"]=={"ex_date":"20230302"}
    rec={key:None for key in div[0]["fields"]};rec.update(ts_code="600001.SH",ann_date="20230201",ex_date="20230302",cash_div=1)
    assert project_rows(div[0],[rec],rows)==[{"cash_div":1}]
