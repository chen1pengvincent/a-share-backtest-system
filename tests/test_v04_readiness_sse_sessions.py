"""Source integrity, pagination and preserved raw rows at the SSE boundary."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode

import pytest

from lqw.contracts import ResearchBlocked
import scripts.v04_readiness_sse_sessions as sse


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class Fixture:
    def __init__(self, root, monkeypatch, total=26):
        self.root = root
        self.index_path = root / "index.json"
        self.legend = root / "legend.js"
        self.legend.write_bytes(b"approved stock legend test fixture")
        legend_receipt = self.receipt(self.legend.read_bytes(), sse.LEGEND_URL)
        self.legend_receipt = self.legend.with_name(self.legend.name + ".receipt.json")
        self.legend_receipt.write_bytes(encoded(legend_receipt))
        monkeypatch.setattr(sse, "LEGEND_SHA256", sha(self.legend.read_bytes()))
        monkeypatch.setattr(sse, "LEGEND_RECEIPT_SHA256", sha(self.legend_receipt.read_bytes()))
        self.index = {"schema": sse.SCHEMA, "sources": [], "historical_signal_visibility_granted": False,
                      "time_map_javascript": self.ref(self.legend)}
        count = max(1, (total + 24) // 25)
        for page in range(1, count + 1):
            rows = [self.row(i) for i in range((page - 1) * 25, min(page * 25, total))]
            params = sse._params("2012-01-04", page)
            body = root / f"page-{page}.json"
            receipt = root / f"receipt-{page}.json"
            doc = {"actionErrors": [], "actionMessages": [], "fieldErrors": {}, "isPagination": "true",
                   "sqlId": sse.SQL_ID, "result": rows, "pageHelp": {"pageNo": page, "pageCount": count,
                    "total": total, "pageSize": 25, "pageSizeWithOutLimit": 25, "data": rows}}
            body.write_bytes(encoded(doc))
            rec = self.receipt(body.read_bytes(), "https://query.sse.com.cn/commonSoaQuery.do?" + urlencode(params))
            rec.update(request_params=params, request_method="GET", referer=sse.REFERER)
            receipt.write_bytes(encoded(rec))
            self.index["sources"].append({"query_date": "2012-01-04", "page": page, "page_count": count,
                "total": total, "row_count": len(rows), "body": self.ref(body), "receipt": self.ref(receipt),
                "acquired_at": rec["finished_at"], "request_params": params})
        self.flush()

    @staticmethod
    def row(i):
        return {"productCode": f"{600000+i:06d}", "productName": f"公司{i}", "controlType": "TR",
                "startStopDate": "20120101", "endStopDate": "20120201", "stopTime": "930",
                "type": "LSTP", "stopReason": "原因", "endStopReason": "原因"}

    @staticmethod
    def receipt(raw, url):
        return {"url": url, "final_url": url, "status": 200, "sha256": sha(raw), "bytes": len(raw),
                "started_at": "2020-01-01T01:00:00+00:00", "finished_at": "2020-01-01T01:00:01+00:00"}

    def ref(self, path):
        return {"path": path.name, "sha256": sha(path.read_bytes())}

    def flush(self):
        self.index_path.write_bytes(encoded(self.index))

    def change_receipt(self, mutate, page=0):
        entry = self.index["sources"][page]
        path = self.root / entry["receipt"]["path"]
        receipt = json.loads(path.read_bytes())
        mutate(receipt)
        path.write_bytes(encoded(receipt))
        entry["receipt"] = self.ref(path)
        self.flush()

    def change_body(self, mutate, page=0):
        entry = self.index["sources"][page]
        path = self.root / entry["body"]["path"]
        doc = json.loads(path.read_bytes())
        mutate(doc)
        doc["pageHelp"]["data"] = deepcopy(doc["result"])
        path.write_bytes(encoded(doc))
        entry["body"] = self.ref(path)
        self.change_receipt(lambda r: r.update(sha256=sha(path.read_bytes()), bytes=path.stat().st_size), page)

    def load(self):
        self.flush()
        return sse.load_sse_sessions(self.index_path.name, root=self.root)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    return Fixture(tmp_path, monkeypatch)


def test_exact_approved_production_legend_is_pinned():
    assert sse.LEGEND_SHA256 == "32fc98ea41e599f457609247ba68defb82e6d855aa2551da6923dbf7e44153a7"
    assert sse.LEGEND_RECEIPT_SHA256 == "75f29bd54fa21bf4d513717810e41264a7ad85aae44a2d908ccd3e02fa28a1cf"


def test_full_pages_all_rows_and_receipts_are_preserved(fixture):
    result = fixture.load()
    rows = result["dates"]["2012-01-04"]
    assert len(rows) == 26 and rows[-1]["row_index"] == 0
    assert rows[-1]["source_ref"] == fixture.index["sources"][1]["body"]["sha256"]
    assert set(result["day_source_refs"]["2012-01-04"]) == {sse.LEGEND_SHA256, *(x["body"]["sha256"] for x in fixture.index["sources"])}
    assert len(result["sources"]) == 3
    assert result["support"]["sse_sessions_index"]["bytes"] == fixture.index_path.read_bytes()
    assert all(Path(x["receipt_path"]).is_file() for x in result["sources"])


def test_nontrading_unknown_enums_and_continuous_rows_survive(fixture):
    fixture.change_body(lambda d: d["result"][0].update(controlType="CB", type="LXTP", stopTime="NEW_ENUM"))
    row = fixture.load()["dates"]["2012-01-04"][0]["row"]
    assert (row["controlType"], row["type"], row["stopTime"]) == ("CB", "LXTP", "NEW_ENUM")


def test_complete_empty_day_has_refs_but_no_tradability_grant(tmp_path, monkeypatch):
    f = Fixture(tmp_path, monkeypatch, total=0)
    result = f.load()
    assert result["dates"] == {"2012-01-04": []}
    assert len(result["day_source_refs"]["2012-01-04"]) == 2


def test_identical_body_on_distinct_dates_keeps_distinct_receipts(fixture):
    original = list(fixture.index["sources"])
    for i, entry in enumerate(original):
        copied = deepcopy(entry)
        copied["query_date"] = "2012-01-05"
        copied["request_params"] = sse._params("2012-01-05", copied["page"])
        url = "https://query.sse.com.cn/commonSoaQuery.do?" + urlencode(copied["request_params"])
        raw = (fixture.root / copied["body"]["path"]).read_bytes()
        receipt = fixture.receipt(raw, url)
        path = fixture.root / f"second-date-receipt-{i}.json"
        path.write_bytes(encoded(receipt));copied["receipt"] = fixture.ref(path)
        fixture.index["sources"].append(copied)
    result = fixture.load()
    assert len(result["dates"]) == 2 and len(result["sources"]) == 5
    assert len({x["sha256"] for x in result["sources"]}) == 3
    assert len({x["receipt_sha256"] for x in result["sources"]}) == 5


@pytest.mark.parametrize("index_mutation", [
    lambda d: d.update(schema="old"),
    lambda d: d.update(historical_signal_visibility_granted=True),
    lambda d: d.update(sources=[]),
    lambda d: d["sources"].pop(),
    lambda d: d["sources"].pop(0),
    lambda d: d["sources"].append(deepcopy(d["sources"][0])),
    lambda d: d["sources"][0].update(page=True),
    lambda d: d["sources"][0].update(total=26.0),
    lambda d: d["sources"][0].update(acquired_at="2020-01-01T00:00:00+00:00"),
    lambda d: d["sources"][0].pop("acquired_at"),
    lambda d: d["sources"][0]["request_params"].update(productCode="600000"),
    lambda d: d["sources"][0]["request_params"].update({"pageHelp.pageNo": True}),
    lambda d: d["time_map_javascript"].update(sha256="0" * 64),
])
def test_invalid_index_blocks(fixture, index_mutation):
    index_mutation(fixture.index)
    with pytest.raises(ResearchBlocked):fixture.load()


@pytest.mark.parametrize("mutation", [
    lambda r: r.update(status=200.0),
    lambda r: r.update(status=False),
    lambda r: r.update(bytes=True),
    lambda r: r.update(sha256="0" * 64),
    lambda r: r.update(finished_at="2999-01-01T00:00:00+00:00"),
    lambda r: r.update(started_at="2020-01-02T00:00:00+00:00"),
    lambda r: r.update(finished_at="2020-01-01T01:00:01"),
    lambda r: r.update(historical_known_at="2012-01-04T00:00:00+08:00"),
    lambda r: r.update(url=r["url"].replace("query.sse.com.cn", "example.com")),
    lambda r: r.update(final_url=r["final_url"] + "&extra=1"),
    lambda r: r.update(url=r["url"].replace(sse.SQL_ID, "COMMON_SSE_XXPL_JYTS_TFPXX_L")),
    lambda r: r.update(url=r["url"].replace("20120104", "20120105")),
    lambda r: r.update(url=r["url"] + "&pageHelp.pageNo=1"),
    lambda r: r.update(request_method="POST"),
    lambda r: r["request_params"].update({"pageHelp.pageNo": 1.0}),
])
def test_invalid_receipt_blocks_even_when_index_hash_is_updated(fixture, mutation):
    fixture.change_receipt(mutation)
    with pytest.raises(ResearchBlocked):fixture.load()


@pytest.mark.parametrize("mutation", [
    lambda d: d.update(sqlId="SSE_PL_JYTS_TFPXX_JJ"),
    lambda d: d.update(isPagination=True),
    lambda d: d.update(actionErrors=["error"]),
    lambda d: d.update(actionMessages=["warning"]),
    lambda d: d["pageHelp"].update(pageNo=True),
    lambda d: d["pageHelp"].update(pageSize=25.0),
    lambda d: d["pageHelp"].update(total=27),
    lambda d: d["result"][0].update(extra="unknown schema"),
    lambda d: d["result"][0].update(productCode=600001),
    lambda d: d["result"][0].update(startStopDate="20120230"),
    lambda d: d["result"][0].update(endStopDate="20120103"),
    lambda d: d["result"].pop(),
])
def test_invalid_body_blocks_even_when_both_hashes_are_updated(fixture, mutation):
    fixture.change_body(mutation)
    with pytest.raises(ResearchBlocked):fixture.load()


def test_cross_page_duplicate_row_blocks(fixture):
    first = json.loads((fixture.root / "page-1.json").read_bytes())["result"][0]
    fixture.change_body(lambda d: d["result"].__setitem__(0, first), page=1)
    with pytest.raises(ResearchBlocked):fixture.load()


def test_result_and_pagehelp_data_mismatch_blocks(fixture):
    entry = fixture.index["sources"][0];path = fixture.root / entry["body"]["path"]
    doc = json.loads(path.read_bytes());doc["pageHelp"]["data"] = []
    path.write_bytes(encoded(doc));entry["body"] = fixture.ref(path)
    fixture.change_receipt(lambda r: r.update(sha256=sha(path.read_bytes()), bytes=path.stat().st_size))
    with pytest.raises(ResearchBlocked):fixture.load()


@pytest.mark.parametrize("part", ["body", "receipt", "legend", "legend_receipt"])
def test_exact_original_bytes_cannot_be_changed(fixture, part):
    if part in {"body", "receipt"}:path = fixture.root / fixture.index["sources"][0][part]["path"]
    else:path = getattr(fixture, part)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ResearchBlocked):fixture.load()


def test_duplicate_json_key_is_rejected(fixture):
    entry = fixture.index["sources"][0];path = fixture.root / entry["body"]["path"]
    raw = path.read_bytes().replace(b'{"actionErrors":[]', b'{"actionErrors":["error"],"actionErrors":[]', 1)
    path.write_bytes(raw);entry["body"] = fixture.ref(path)
    fixture.change_receipt(lambda r: r.update(sha256=sha(raw), bytes=len(raw)))
    with pytest.raises(ResearchBlocked):fixture.load()
