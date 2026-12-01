"""Distribution and field contracts used by the downloader and interface."""
from collections import Counter

from lqw.tushare_catalog import catalog, entry_for, search_entries


def test_snapshot_covers_each_nav_document_and_preserves_variants():
    data = catalog()
    entries = data["entries"]
    documents = [r for r in entries if not r.get("variant_of")]
    assert len(documents) == data["leaf_count"]
    assert set(data["products"]) == {r["path"][0] for r in documents}
    assert all(n == 1 for n in Counter(r["id"] for r in entries).values())
    assert {r["id"] for r in documents}.isdisjoint(g["id"] for g in data["groups"])
    for r in entries:
        assert r["url"] == "https://tushare.pro/document/2?doc_id=" + r["doc_id"]
        assert all(f["required"] in (None, True, False) for f in r["inputs"])
        assert all(f["default"] in (None, True, False) for f in r["outputs"])
        assert r["inputs"] or r["outputs"]


def test_inputs_access_and_different_query_contracts():
    base = entry_for(79)
    quarterly = entry_for("79:fina_indicator_vip")
    assert base["minimum_points"] == 2000 and quarterly["minimum_points"] == 5000
    assert next(f for f in base["inputs"] if f["name"] == "ts_code")["required"]
    assert next(f for f in quarterly["inputs"] if f["name"] == "ts_code")["required"] is False
    assert next(f for f in quarterly["inputs"] if f["name"] == "period")["required"]
    assert quarterly["outputs"] == base["outputs"]
    assert (entry_for(27)["minimum_points"], entry_for(27)["page_size"], entry_for(27)["rpm"]) == (120, 6000, 50)
    assert entry_for(128)["page_size"] == 3000
    assert entry_for(25)["separate_permission"] is False
    assert entry_for(370)["separate_permission"] is True
    assert entry_for(314)["query_mode"] == "manual"
    assert entry_for(109)["transport"] == "sdk" and entry_for(109)["output_references"]
    assert entry_for(445)["query_mode"] == entry_for(447)["query_mode"] == "write"
    assert entry_for(340)["transport"] == "http" and entry_for(340)["query_mode"] == "realtime"
    assert entry_for(332)["discontinued"]
    assert entry_for("unknown") is None


def test_catalog_can_find_chinese_field_across_tables():
    assert entry_for(32) in search_entries("换手率 daily_basic", product="股票数据")
    assert not search_entries("日线 不存在的字段")
