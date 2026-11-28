"""Fail-closed validation of retained exchange tables and their discovery chain."""
from copy import deepcopy
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from scripts.v04_readiness_szse_sessions import CATALOG_URL, HEADERS, SCHEMA, load_szse_sessions


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


class Fixture:
    def __init__(self, root, *, upgrade=False):
        self.root = root
        self.month = "2012-08"
        self.directory_url = "https://www.szse.cn/market/periodical/month/t20120903_535898.html"
        self.table_url = "https://docs.static.szse.cn/www/market/periodical/month/table.html" if upgrade else "https://www.szse.cn/market/periodical/documents/table.html"
        self.original_link = self.table_url.replace("https:", "http:") if upgrade else self.table_url
        target = {"security_id": "issuer-000995", "provider_code": "000995.SZ", "date": "2012-08-02"}
        self.target_raw = gzip.compress(encoded(target) + b"\n")
        (root / "targets.gz").write_bytes(self.target_raw)
        self.index = {"schema": SCHEMA, "target_input": {"path": "targets.gz", "sha256": sha(self.target_raw)},
            "targets": [target], "catalog": self.retain("catalog", CATALOG_URL,
                b"<script>var x={value:'./t20120903_535898.html',text:'2012-08'};</script>"),
            "months": [{"month": self.month, "directory": self.retain("directory", self.directory_url,
                f'<a href="{self.original_link}">证券停牌情况<i></i></a>'.encode()),
                "table": self.retain("table", self.table_url, self.table_html())}]}
        self.path = root / "index.json"
        self.write_index()

    def table_html(self, *, rows=None, encoding="gb18030", month="2012.08", br="</br>"):
        if rows is None:
            rows = [["000995", "ST皇台", "异常波动", "2012/08/02 09:30", "2012/08/02 10:30"]]
        header = "".join(f"<th>{word.replace(' ', br, 1)}</th>" for word in HEADERS)
        body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
        return f'<table><caption>证券停牌情况 ＳＵＳＰＥＮＤＥＤ - （{month}）</caption><tr>{header}</tr>{body}</table>'.encode(encoding)

    def retain(self, name, url, raw, *, mutate_receipt=None):
        path, receipt_path, headers_path = self.root / f"{name}.html", self.root / f"{name}.receipt.json", self.root / f"{name}.headers"
        path.write_bytes(raw)
        headers_path.write_bytes(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n")
        receipt = {"request_url": url, "method": "GET", "started_at": "2000-01-01T00:00:00+00:00",
            "acquired_at": "2000-01-01T00:00:01+00:00", "historical_known_at": None,
            "returncode": 0, "transport": {"http_code": 200, "ssl_verify_result": 0, "url_effective": url},
            "body_sha256": sha(raw), "body_bytes": len(raw), "body_path": str(path), "accepted_transport": True,
            "headers_path": str(headers_path), "headers_sha256": sha(headers_path.read_bytes())}
        if mutate_receipt:
            mutate_receipt(receipt)
        receipt_path.write_bytes(encoded(receipt))
        return {"id": sha(raw), "sha256": sha(raw), "path": str(path), "url": url,
            "acquired_at": receipt["acquired_at"], "receipt_path": str(receipt_path), "receipt_sha256": sha(receipt_path.read_bytes())}

    def replace_table(self, raw, mutate_receipt=None):
        self.index["months"][0]["table"] = self.retain("table", self.table_url, raw, mutate_receipt=mutate_receipt)
        self.write_index()

    def write_index(self):
        self.path.write_bytes(encoded(self.index))

    def load(self):
        return load_szse_sessions(self.path, root=self.root)


@pytest.mark.parametrize("encoding,br", [("gb18030", "</br>"), ("utf-8", "<br>"), ("utf-8", "<br/>")])
def test_exact_cells_headers_and_locator(tmp_path, encoding, br):
    f = Fixture(tmp_path)
    f.replace_table(f.table_html(encoding=encoding, br=br))
    loaded = f.load()
    entry = loaded["dates"]["2012-08-02"][0]
    assert entry["row"]["cells"] == ["000995", "ST皇台", "异常波动", "2012/08/02 09:30", "2012/08/02 10:30"]
    assert entry["row_index"] == 1 and entry["table_index"] == 0
    assert entry["row_locator_kind"] == "html_table_tr_zero_based"
    assert set(loaded["day_source_refs"]["2012-08-02"]) == {s["id"] for s in loaded["sources"]}
    assert "suspended" not in entry["row"] and "opening_blocked" not in entry["row"]


def test_http_catalog_link_only_upgrades_same_official_asset(tmp_path):
    f = Fixture(tmp_path, upgrade=True)
    assert f.load()["month_details"][0]["https_upgrade_only"] is True
    f.table_url = f.table_url.replace("table.html", "other.html")
    f.replace_table(f.table_html())
    with pytest.raises(ResearchBlocked):
        f.load()


@pytest.mark.parametrize("raw_change", [
    lambda x: x.replace(b"</table>", b""),
    lambda x: x.replace(b"</tr>", b"", 1),
    lambda x: x.replace(b"<td>", b'<td colspan="1">', 1),
    lambda x: x.replace(b"<td>", b'<td rowspan="2">', 1),
    lambda x: x.replace(b"<td>000995</td>", b"<td>995</td>"),
    lambda x: x.replace(b"<td>000995</td>", b"<td>000995</td><td>extra</td>"),
    lambda x: x + x,
    lambda x: x.replace(b"2012.08", b"2012.09"),
    lambda x: x.replace(b"<td>000995", b"<td><script>x</script>000995"),
    lambda x: x.replace(b"<td>000995", b"<td><table></table>000995"),
])
def test_malformed_table_is_rejected(tmp_path, raw_change):
    f = Fixture(tmp_path)
    f.replace_table(raw_change(f.table_html()))
    with pytest.raises(ResearchBlocked):
        f.load()


@pytest.mark.parametrize("mutation", [
    lambda r: r.update(accepted_transport=1),
    lambda r: r.update(returncode=False),
    lambda r: r["transport"].update(http_code=200.0),
    lambda r: r["transport"].update(ssl_verify_result=False),
    lambda r: r["transport"].update(url_effective="https://www.szse.cn/another.html"),
    lambda r: r.update(historical_known_at="1999-01-01T00:00:00+00:00"),
    lambda r: r.update(acquired_at="2999-01-01T00:00:00+00:00"),
    lambda r: r.update(started_at="2001-01-01T00:00:00+00:00"),
    lambda r: r.update(body_bytes=1),
    lambda r: r.update(body_sha256="0" * 64),
    lambda r: r.update(headers_sha256="0" * 64),
])
def test_receipt_binding_and_types_are_strict(tmp_path, mutation):
    f = Fixture(tmp_path)
    f.replace_table(f.table_html(), mutation)
    with pytest.raises(ResearchBlocked):
        f.load()


@pytest.mark.parametrize("file", ["table.html", "table.receipt.json", "table.headers", "targets.gz"])
def test_retained_bytes_cannot_change_after_index(tmp_path, file):
    f = Fixture(tmp_path)
    with (tmp_path / file).open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(ResearchBlocked):
        f.load()


def test_unknown_and_cross_day_events_remain_visible_without_state_inference(tmp_path):
    f = Fixture(tmp_path)
    rows = [
        ["000995", "ST皇台", "未知复牌", "2012/08/01 09:30", ""],
        ["000995", "ST皇台", "未知哨兵", "2012/08/02 09:30", "9999/12/31 00:00"],
        ["000995", "ST皇台", "跨日结束", "2012/08/01 09:30", "2012/08/02 09:30"],
        ["000995", "ST皇台", "无起时", "", "2012/08/02 10:30"],
        ["000995", "ST皇台", "反向", "2012/08/02 13:00", "2012/08/02 09:30"],
    ]
    f.replace_table(f.table_html(rows=rows))
    entries = f.load()["dates"]["2012-08-02"]
    assert [r["row"]["cells"] for r in entries] == rows
    assert entries[0]["date_relation"] == "unknown_boundary_context_not_active_interval_proof"
    assert all("suspended" not in r["row"] for r in entries)


def test_no_match_remains_empty_with_full_day_source_dependencies(tmp_path):
    f = Fixture(tmp_path)
    f.replace_table(f.table_html(rows=[["000995", "ST皇台", "另一天", "2012/08/03 09:30", "2012/08/03 10:30"]]))
    loaded = f.load()
    assert loaded["dates"]["2012-08-02"] == []
    assert len(loaded["day_source_refs"]["2012-08-02"]) == 3


@pytest.mark.parametrize("mutation", [
    lambda i: i["targets"].clear(),
    lambda i: i["targets"].append(deepcopy(i["targets"][0])),
    lambda i: i["targets"][0].update(provider_code="000994.SZ"),
    lambda i: i["months"].clear(),
    lambda i: i["months"].append(deepcopy(i["months"][0])),
    lambda i: i.update(schema="wrong"),
])
def test_target_month_scope_cannot_be_silently_changed(tmp_path, mutation):
    f = Fixture(tmp_path)
    mutation(f.index)
    f.write_index()
    with pytest.raises(ResearchBlocked):
        f.load()


def test_duplicate_json_keys_rejected(tmp_path):
    f = Fixture(tmp_path)
    raw = f.path.read_bytes()
    f.path.write_bytes(raw.replace(b'{"schema":', b'{"schema":"untrusted","schema":', 1))
    with pytest.raises(ResearchBlocked):
        f.load()


def test_duplicate_catalog_month_cannot_select_last_version(tmp_path):
    f = Fixture(tmp_path)
    raw = b"{value:'./t20120903_535898.html',text:'2012-08'};{value:'./other.html',text:'2012-08'}"
    f.index["catalog"] = f.retain("catalog", CATALOG_URL, raw)
    f.write_index()
    with pytest.raises(ResearchBlocked):
        f.load()
