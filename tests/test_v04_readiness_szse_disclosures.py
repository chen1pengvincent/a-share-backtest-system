from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from lqw.contracts import ResearchBlocked
from scripts.v04_readiness_szse_disclosures import load_szse_disclosures

ON = "2012-03-08"
ZONE = ZoneInfo("Asia/Shanghai")
STAMP = int(datetime(2012, 3, 8, tzinfo=ZONE).timestamp() * 1000)
PUB = STAMP + 10 * 3600 * 1000
ACQUIRED = "2026-10-24T10:00:01+00:00"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False))


def sentence(start="09时57分21秒", end="14时57分", code="300293", wording="股"):
    return f"“N测试”（{code}）盘中换手率达到规定值，本所自今日{start}起对该{wording}实施临时停牌，于{end}复牌。 本所郑重提示广大投资者注意投资风险，理性投资。特此公告 深圳证券交易所 二○一二年三月八日"


def fixture(tmp_path, contents=None, *, empty=False):
    contents = [] if empty else contents or [sentence()]
    query_rows, article_sources = [], []
    paths = []
    def source(name, value, url, params):
        path = tmp_path / (name + ".json")
        save(path, value)
        receipt_path = tmp_path / (name + ".receipt.json")
        receipt = {"accepted_transport": True, "request_url": url, "method": "GET" if params is None else "POST",
                   "params": params, "body_sha256": sha(path), "body_bytes": path.stat().st_size,
                   "started_at": "2026-10-24T10:00:00+00:00", "acquired_at": ACQUIRED,
                   "historical_known_at": None, "returncode": 0,
                   "transport": {"http_code": 200, "ssl_verify_result": 0, "url_effective": url}}
        save(receipt_path, receipt)
        return {"body": {"path": str(path), "sha256": sha(path)},
                "receipt": {"path": str(receipt_path), "sha256": sha(receipt_path)}, "acquired_at": ACQUIRED}
    for i, content in enumerate(contents):
        identifier = str(503715 + i)
        suffix = f"/disclosure/notice/temp/t20120308_{identifier}.json"
        title = "关于测试股票盘中临时停牌的公告"
        query_rows.append({"id": identifier, "doctitle": title, "doccontent": "不完整摘要，不作为依据",
            "docpubtime": PUB, "docpubjsonurl": suffix, "docpuburl": "http://www.szse.cn" + suffix[:-5] + ".html",
            "chnlcode": "tempsuspension_news", "doctype": "html"})
        value = {"code": 0, "data": {"docId": int(identifier), "content": "<p>"+content+"</p>", "title": title,
            "chnlCode": "tempsuspension_news", "pubTime": PUB, "jsonPath": suffix, "url": suffix[:-5] + ".html"}}
        item = source("article-"+identifier, value, "https://www.szse.cn"+suffix, None)
        article_sources.append({**item, "doc_id": identifier, "title": title, "publication_timestamp": PUB,
                               "query_date": ON, "url": "https://www.szse.cn"+suffix, "text": "UNTRUSTED EXTRACT"})
    params = {"keyword": "", "time": STAMP, "endTime": STAMP, "range": "title", "currentPage": 1,
              "pageSize": 20, "scope": 1, "channelCode[]": "tempsuspension_news"}
    query_source = source("query", {"totalSize": len(query_rows), "data": query_rows,
        "pageSize": 20, "currentPage": 0 if empty else 1}, "https://www.szse.cn/api/search/content", params)
    query = {"schema": "szse-residual-exact-date-query-index-1", "historical_signal_visibility_granted": False,
             "failures": [], "sources": [{**query_source, "date": ON, "page": 1, "total": len(query_rows)}]}
    articles = {"schema": "szse-residual-official-articles-1", "failures": [], "sources": article_sources}
    query_path, article_path = tmp_path / "query-index.json", tmp_path / "article-index.json"
    save(query_path, query); save(article_path, articles)
    return query_path, article_path, query, articles


def rewrite_source(item, change=None, receipt_change=None):
    path = Path(item["body"]["path"])
    value = json.loads(path.read_text())
    if change:
        change(value)
        save(path, value)
        item["body"]["sha256"] = sha(path)
    receipt_path = Path(item["receipt"]["path"])
    receipt = json.loads(receipt_path.read_text())
    receipt["body_sha256"], receipt["body_bytes"] = sha(path), path.stat().st_size
    if receipt_change:
        receipt_change(receipt)
    save(receipt_path, receipt)
    item["receipt"]["sha256"] = sha(receipt_path)


def test_actual_full_batch_derives_72_target_facts_and_retains_all_requests():
    root = Path(__file__).resolve().parents[1]
    base = root / "evidence/v04-readiness/szse-residual-halt-disclosures-v2"
    if not base.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/szse-residual-halt-disclosures-v2")
    loaded = load_szse_disclosures(base/"query-index.json", base/"article-index.json")
    targets = json.loads((root/"evidence/v04-readiness/szse-target-halt-originals-v1/unmatched-targets.json").read_text())
    assert len(loaded["sources"]) == 425
    assert sum((row["provider_code"], row["date"]) in loaded["facts"] for row in targets) == 72
    assert loaded["facts"][("300731.SZ", "2017-12-08")]["opening_blocked"] is True
    assert loaded["facts"][("000863.SZ", "2012-08-03")]["opening_blocked"] is False
    assert len(loaded["facts"][("000863.SZ", "2012-08-03")]["official_rows"]) == 2
    assert ("000157.SZ", "2016-01-27") not in loaded["facts"]


def test_raw_full_text_is_authoritative_and_all_daily_articles_are_dependencies(tmp_path):
    qp, ap, query, articles = fixture(tmp_path, [sentence(), sentence(code="300294")])
    articles["sources"][0]["text"] = "全天停牌"
    save(ap, articles)
    loaded = load_szse_disclosures(qp, ap)
    fact = loaded["facts"][("300293.SZ", ON)]
    assert fact["suspended"] is False and fact["opening_blocked"] is False
    assert len(fact["source_refs"]) == 3
    assert fact["official_rows"][0]["text"] == sentence()


def test_complete_empty_response_page_zero_never_proves_normal_state(tmp_path):
    qp, ap, _, _ = fixture(tmp_path, empty=True)
    assert load_szse_disclosures(qp, ap)["facts"] == {}


@pytest.mark.parametrize("contents", [[sentence(), "300293 自开市起停牌，复牌时间另行公告。"],
    [sentence(), sentence()],
    [sentence(start="09时30分", end="11时30分"), sentence(start="13时00分", end="15时00分")],
    [sentence(start="13时00分", end="09时30分")],
    [sentence(start="09时60分")], [sentence(start="12时00分")],
    [sentence()+" 该股仍然全天停牌。"], ["<script>300293</script>"+sentence()]])
def test_conflicts_unknown_articles_bad_clocks_and_full_sessions_stay_unresolved(tmp_path, contents):
    qp, ap, _, _ = fixture(tmp_path, contents)
    assert ("300293.SZ", ON) not in load_szse_disclosures(qp, ap)["facts"]


def test_two_disjoint_raw_intervals_and_second_precision(tmp_path):
    qp, ap, _, _ = fixture(tmp_path, [sentence(start="09时30分12秒", end="09时40分13秒", wording="证券"),
                                     sentence(start="10时17分00秒", end="11时17分")])
    fact = load_szse_disclosures(qp, ap)["facts"][("300293.SZ", ON)]
    assert fact["opening_blocked"] is False and fact["suspended"] is False
    assert fact["official_time_semantics"]["intervals"][0]["start_seconds_after_midnight"] == 34212


@pytest.mark.parametrize("change", [lambda v:v.update(totalSize=True), lambda v:v.update(currentPage=True),
    lambda v:v.update(pageSize=19), lambda v:v.update(totalSize=21),
    lambda v:v["data"][0].update(docpubtime=PUB+86400000),
    lambda v:v["data"][0].update(chnlcode="other"),
    lambda v:v["data"][0].update(docpubjsonurl="https://example.com/file.json")])
def test_incomplete_wrong_scope_or_type_confused_query_rejected(tmp_path, change):
    qp, ap, query, _ = fixture(tmp_path)
    rewrite_source(query["sources"][0], change)
    save(qp, query)
    with pytest.raises(ResearchBlocked): load_szse_disclosures(qp, ap)


@pytest.mark.parametrize("change", [lambda r:r.update(request_url="https://evil.example/api/search/content"),
    lambda r:r["params"].update(keyword="300293"), lambda r:r["transport"].update(http_code=True),
    lambda r:r["transport"].update(ssl_verify_result=False),
    lambda r:r["transport"].update(url_effective="https://evil.example"),
    lambda r:r.update(acquired_at="2012-03-08T10:00:01+00:00")])
def test_receipt_scope_tls_and_actual_times_are_not_replaced_by_labels(tmp_path, change):
    qp, ap, query, _ = fixture(tmp_path)
    rewrite_source(query["sources"][0], receipt_change=change); save(qp, query)
    with pytest.raises(ResearchBlocked): load_szse_disclosures(qp, ap)


def test_missing_article_and_duplicate_query_page_are_rejected(tmp_path):
    qp, ap, query, articles = fixture(tmp_path)
    articles["sources"] = [];save(ap, articles)
    with pytest.raises(ResearchBlocked):load_szse_disclosures(qp, ap)
    query["sources"].append(deepcopy(query["sources"][0]));save(qp, query)
    with pytest.raises(ResearchBlocked):load_szse_disclosures(qp, ap)


def test_hash_change_and_duplicate_json_key_cannot_hide_originals(tmp_path):
    qp, ap, query, _ = fixture(tmp_path)
    body = Path(query["sources"][0]["body"]["path"])
    body.write_bytes(body.read_bytes()+b" ")
    with pytest.raises(ResearchBlocked):load_szse_disclosures(qp, ap)
    qp.write_text('{"schema":"wrong","schema":"szse-residual-exact-date-query-index-1"}')
    with pytest.raises(ResearchBlocked):load_szse_disclosures(qp, ap)


def test_old_urllib_receipt_schema_keeps_exact_tls_and_actual_time_requirements(tmp_path):
    qp, ap, query, _ = fixture(tmp_path)
    def change(receipt):
        receipt.pop("transport");receipt.pop("returncode")
        receipt.update(http_status=200, final_url=receipt["request_url"], tls_verification_disabled=False)
    rewrite_source(query["sources"][0], receipt_change=change);save(qp, query)
    assert load_szse_disclosures(qp, ap)["facts"][("300293.SZ", ON)]["suspended"] is False


def test_article_metadata_must_match_query_even_when_body_and_receipt_hashes_match(tmp_path):
    qp, ap, _, articles = fixture(tmp_path)
    rewrite_source(articles["sources"][0], lambda v:v["data"].update(pubTime=PUB+86400000));save(ap, articles)
    with pytest.raises(ResearchBlocked):load_szse_disclosures(qp, ap)
