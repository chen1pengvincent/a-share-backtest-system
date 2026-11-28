import copy
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from lqw import ingestion
from lqw.data import API_FIELDS, TushareClient, canonical
from lqw.ingestion import IngestionError, collect_raw, validate_collection
from lqw.ingestion import restore_checkpoint_from_collection
from lqw.store import Store


TOKEN = "private-ingestion-test-token-123456789"
CONFIG = {"start_date": "2024-01-02", "end_date": "2024-01-03"}
JOB = "collect-" + "a" * 32
CODES = {"SSE": "600000.SH", "SZSE": "000001.SZ", "BSE": "430047.BJ"}


def response(api, records):
    fields = API_FIELDS[api].split(",")
    return httpx.Response(200, json={"code": 0, "msg": None,
                                   "data": {"fields": fields, "items": [[row.get(key) for key in fields] for row in records]}})


def vendor_rows(api, params):
    if api == "trade_cal":
        start = date.fromisoformat(params["start_date"][:4] + "-" + params["start_date"][4:6] + "-" + params["start_date"][6:])
        end = date.fromisoformat(params["end_date"][:4] + "-" + params["end_date"][4:6] + "-" + params["end_date"][6:])
        return [{"exchange": params["exchange"], "cal_date": (start + timedelta(days=i)).strftime("%Y%m%d"),
                 "is_open": 1, "pretrade_date": "20231229"} for i in range((end - start).days + 1)]
    if api == "stock_basic":
        if params["list_status"] != "L":
            return []
        code = CODES[params["exchange"]]
        return [{"ts_code": code, "symbol": code[:6], "name": "测试公司", "market": "主板",
                 "exchange": params["exchange"], "list_status": "L", "list_date": "20000101", "delist_date": None}]
    if api == "suspend_d":
        return []
    codes = params["ts_code"].split(",") if params.get("ts_code") else list(CODES.values())
    day = params.get("trade_date", params.get("start_date"))
    rows = []
    for code in codes:
        row = {"ts_code": code, "trade_date": day, "open": 10, "high": 11, "low": 9, "close": 10,
               "pre_close": 10, "vol": 100, "amount": 1000, "adj_factor": 1, "up_limit": 11, "down_limit": 9}
        rows.append({key: row.get(key) for key in API_FIELDS[api].split(",")})
    return rows


class Vendor:
    def __init__(self, override=None):
        self.calls = []
        self.override = override

    def __call__(self, request):
        payload = json.loads(request.content)
        assert str(request.url) == "https://api.tushare.pro"
        assert payload["token"] == TOKEN
        self.calls.append(payload)
        special = self.override(payload, len(self.calls)) if self.override else None
        if special is not None:
            return special
        return response(payload["api_name"], vendor_rows(payload["api_name"], payload["params"]))

    def client(self):
        return TushareClient(TOKEN, transport=httpx.MockTransport(self), max_attempts=1,
                             min_interval=0, sleep=lambda _: None)


def run(store, vendor, config=CONFIG, **kwargs):
    with vendor.client() as client:
        return collect_raw(store, config, client=client, job_id=JOB, **kwargs)


def rewrite_manifest(root, manifest, files=None):
    old = root / "collections" / manifest["id"]
    if files is not None:
        manifest["files"] = files
    body = {key: value for key, value in manifest.items() if key != "id"}
    identity = hashlib.sha256(canonical(body)).hexdigest()
    new = root / "collections" / identity
    old.rename(new)
    manifest["id"] = identity
    (new / "manifest.json").write_bytes(canonical(manifest))
    return identity


def test_full_collection_is_raw_and_immutable_with_exact_receipts(tmp_path):
    store, vendor = Store(tmp_path), Vendor()
    result = run(store, vendor)
    assert result["status"] == "completed"
    assert result["evidence"] == "real_unverified"
    assert result["quality"]["complete"] is False
    manifest = validate_collection(tmp_path, result["manifest_id"])
    assert manifest["metadata"]["calendar_evidence"]["trading_dates"] == ["20240102", "20240103"]
    assert "not_independent" in manifest["metadata"]["calendar_evidence"]["bse_basis"]
    assert len([call for call in vendor.calls if call["api_name"] == "stock_basic"]) == 15
    assert {call["params"]["list_status"] for call in vendor.calls if call["api_name"] == "stock_basic"} == {"L", "D", "P", "G", "UN"}
    assert result["http_attempts_this_run"] == len(vendor.calls)
    assert TOKEN not in canonical(manifest).decode()
    old_count = len(vendor.calls)
    second = run(store, vendor, config=None)
    assert second["manifest_id"] == result["manifest_id"]
    assert len(vendor.calls) == old_count
    doc = store.publish_collection(result["manifest_id"])
    assert doc["kind"] == "data_collection"
    assert doc["evidence"] == "real_unverified"


def test_request_budget_and_resume_do_not_refetch_completed_blocks(tmp_path):
    store, vendor = Store(tmp_path), Vendor()
    first = run(store, vendor, max_requests=3)
    assert len(vendor.calls) == 3 and first["status"] == "partial"
    original = Path(first["path"]) / "manifest.json"
    original_bytes = original.read_bytes()
    first_requests = copy.deepcopy(vendor.calls)
    second = run(store, vendor, config=None)
    assert second["status"] == "completed"
    assert first["manifest_id"] != second["manifest_id"]
    assert original.read_bytes() == original_bytes
    assert all(vendor.calls.count(item) == 1 for item in first_requests)


def test_resume_plan_is_frozen(tmp_path):
    store, vendor = Store(tmp_path), Vendor()
    run(store, vendor, max_requests=1)
    with pytest.raises(IngestionError, match="FROZEN_PLAN"):
        run(store, vendor, config={**CONFIG, "end_date": "2024-01-04"})
    assert len(vendor.calls) == 1


@pytest.mark.parametrize("mode", ["missing", "disagree", "duplicate", "outside"])
def test_calendar_gaps_never_turn_weekdays_into_official_dates(tmp_path, mode):
    def override(payload, _):
        if payload["api_name"] != "trade_cal" or payload["params"]["exchange"] != "SSE":
            return None
        rows = vendor_rows("trade_cal", payload["params"])
        if mode == "missing":
            rows.pop()
        elif mode == "disagree":
            rows[0]["is_open"] = 0
        elif mode == "duplicate":
            rows.append(rows[0])
        else:
            rows[0]["cal_date"] = "20240104"
        return response("trade_cal", rows)
    store, vendor = Store(tmp_path), Vendor(override)
    result = run(store, vendor)
    assert result["status"] == "blocked"
    assert all(call["api_name"] == "trade_cal" for call in vendor.calls)
    assert result["quality"]["complete"] is False


def test_cap_keeps_seed_without_repeating_already_returned_known_codes(tmp_path, monkeypatch):
    monkeypatch.setattr(ingestion, "REQUEST_LIMIT", 4)
    def override(payload, _):
        if payload["api_name"] == "daily" and "ts_code" not in payload["params"]:
            rows = vendor_rows("daily", payload["params"])
            extra = dict(rows[0], ts_code="600001.SH")
            return response("daily", [*rows, extra])
    vendor = Vendor(override)
    result = run(Store(tmp_path), vendor)
    manifest = validate_collection(tmp_path, result["manifest_id"])
    assert result["status"] == "completed"
    assert result["progress"]["retained_seed_requests"] == 2
    saturated = [row for row in manifest["metadata"]["receipts"] if row["row_count"] == 4]
    assert len(saturated) == 2
    assert len([call for call in vendor.calls if call["api_name"] == "daily" and "ts_code" in call["params"]]) == 0


def test_unsplittable_master_cap_blocks_market_collection(tmp_path, monkeypatch):
    monkeypatch.setattr(ingestion, "REQUEST_LIMIT", 4)
    def override(payload, _):
        if payload["api_name"] == "stock_basic" and payload["params"] == {"exchange": "SSE", "list_status": "L", "limit": 4}:
            source = vendor_rows("stock_basic", payload["params"])[0]
            return response("stock_basic", [dict(source, ts_code=f"60000{i}.SH") for i in range(4)])
    result = run(Store(tmp_path), vendor := Vendor(override))
    assert result["status"] == "blocked"
    assert "ROW_LIMIT_UNSPLITTABLE" in result["quality"]["issues"]
    assert all(call["api_name"] in {"trade_cal", "stock_basic"} for call in vendor.calls)


def test_retry_budget_persists_across_resume_and_explicit_retry_keeps_receipts(tmp_path, monkeypatch):
    monkeypatch.setattr(ingestion.time, "sleep", lambda _: None)
    broken = True
    def override(payload, _):
        if broken and payload["api_name"] == "trade_cal" and payload["params"]["exchange"] == "SSE":
            return httpx.Response(429)
    store, vendor = Store(tmp_path), Vendor(override)
    first = run(store, vendor, max_requests=1)
    assert first["status"] == "partial" and first["progress"]["attempts"] == 1
    failed = run(store, vendor, config=None)
    assert failed["status"] == "blocked"
    assert sum(call["params"].get("exchange") == "SSE" for call in vendor.calls) == 3
    broken = False
    complete = run(store, vendor, config=None, retry_failed=True)
    assert complete["status"] == "completed"
    manifest = validate_collection(tmp_path, complete["manifest_id"])
    assert sum(row["status"] == "rate_limited" for row in manifest["metadata"]["receipts"]) == 3


def test_crash_leaves_durable_id_and_only_unfinished_request_is_retried(tmp_path):
    class Crash(BaseException):
        pass
    def override(payload, index):
        if index == 2:
            raise Crash()
    store, vendor = Store(tmp_path), Vendor(override)
    with pytest.raises(Crash):
        run(store, vendor)
    vendor.override = None
    result = run(store, vendor, config=None)
    assert result["status"] == "completed"
    assert vendor.calls.count(vendor.calls[0]) == 1
    assert vendor.calls.count(vendor.calls[1]) == 2


def test_cancellation_publishes_partial_raw_version(tmp_path):
    store, vendor = Store(tmp_path), Vendor()
    result = run(store, vendor, cancel=lambda: len(vendor.calls) >= 2)
    assert result["status"] == "partial" and result["cancelled"]
    assert len(vendor.calls) == 2
    assert run(store, vendor, config=None)["status"] == "completed"


def test_corrupt_checkpoint_prevents_new_network_request(tmp_path):
    store, vendor = Store(tmp_path), Vendor()
    run(store, vendor, max_requests=1)
    receipt = next((tmp_path / ".ingestion-staging" / JOB / "receipts").glob("*.json"))
    receipt.write_text("{}")
    with pytest.raises(IngestionError, match="CHECKPOINT_RECEIPT_CORRUPT"):
        run(store, vendor, config=None)
    assert len(vendor.calls) == 1


def test_raw_reflection_is_not_persisted_and_does_not_become_token_error(tmp_path):
    def override(payload, _):
        return httpx.Response(200, json={"code": 9999, "msg": TOKEN})
    result = run(Store(tmp_path), Vendor(override))
    assert result["status"] == "blocked"
    for path in tmp_path.rglob("*.json"):
        assert TOKEN not in path.read_text()
    assert "RESPONSE_UNRECOGNIZED" in result["quality"]["issues"]
    assert "CREDENTIAL_INVALID" not in result["quality"]["issues"]


def test_file_tamper_and_extra_file_fail_closed(tmp_path):
    result = run(Store(tmp_path), Vendor())
    directory = Path(result["path"])
    extra = directory / "unexpected.txt"
    extra.write_text("unexpected")
    with pytest.raises(IngestionError, match="FILE_CLOSURE"):
        validate_collection(tmp_path, result["manifest_id"])
    extra.unlink()
    first = directory / result["files"][0]["path"]
    first.chmod(0o600)
    first.write_bytes(first.read_bytes() + b"changed")
    with pytest.raises(IngestionError, match="FILE_HASH"):
        validate_collection(tmp_path, result["manifest_id"])


def test_rehashed_duplicate_raw_row_is_still_rejected(tmp_path):
    result = run(Store(tmp_path), Vendor())
    manifest = validate_collection(tmp_path, result["manifest_id"])
    item = next(item for item in manifest["files"] if item["rows"] >= 2)
    path = Path(result["path"]) / item["path"]
    table = pq.ParquetFile(path).read()
    rows = table.to_pylist()
    rows[1] = rows[0].copy()
    path.chmod(0o600)
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), path, row_group_size=128)
    item.update(bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    identity = rewrite_manifest(tmp_path, manifest)
    with pytest.raises(IngestionError, match="DUPLICATE_ROW"):
        validate_collection(tmp_path, identity)


@pytest.mark.parametrize("bad", ["../escape", "collect-../escape", "collect-" + "A" * 32])
def test_job_ids_cannot_escape_workspace(tmp_path, bad):
    with Vendor().client() as client, pytest.raises(IngestionError, match="JOB_ID"):
        collect_raw(Store(tmp_path), CONFIG, client=client, job_id=bad)


def test_client_cannot_hide_retry_budget(tmp_path):
    with TushareClient(TOKEN, transport=httpx.MockTransport(Vendor())) as client:
        with pytest.raises(IngestionError, match="SINGLE_ATTEMPT"):
            collect_raw(Store(tmp_path), CONFIG, client=client)


def test_single_day_factor_and_limit_use_official_batch_calls_first(tmp_path):
    vendor = Vendor()
    result = run(Store(tmp_path), vendor, config={"start_date": "2024-01-02", "end_date": "2024-01-02"})
    assert result["status"] == "completed"
    for api in ("adj_factor", "stk_limit"):
        calls = [call for call in vendor.calls if call["api_name"] == api]
        assert len(calls) == 1
        assert calls[0]["params"] == {"trade_date": "20240102", "limit": {"adj_factor": 6000, "stk_limit": 5800}[api]}
    assert len(vendor.calls) == 22


@pytest.mark.parametrize("api", ["adj_factor", "stk_limit"])
def test_batch_cap_fallback_uses_single_code_without_invented_offset(tmp_path, monkeypatch, api):
    monkeypatch.setattr(ingestion, "REQUEST_LIMIT", 4)
    def override(payload, _):
        if payload["api_name"] == api and "ts_code" not in payload["params"]:
            rows = vendor_rows(api, payload["params"])
            return response(api, rows[:2] + [dict(rows[0], ts_code="600001.SH"), dict(rows[0], ts_code="600002.SH")])
    vendor = Vendor(override)
    result = run(Store(tmp_path), vendor, config={"start_date": "2024-01-02", "end_date": "2024-01-02"})
    assert result["status"] == "completed"
    calls = [call["params"] for call in vendor.calls if call["api_name"] == api]
    assert len(calls) == 2
    assert all("offset" not in params and "," not in params.get("ts_code", "") for params in calls)
    assert calls[1]["ts_code"] == '430047.BJ'


def test_global_open_date_empty_is_coverage_failure_not_a_suspension(tmp_path):
    def override(payload, _):
        if payload["api_name"] == "daily":
            return response("daily", [])
    result = run(Store(tmp_path), Vendor(override))
    assert result["status"] == "blocked"
    assert "OPEN_DATE_GLOBAL_RESPONSE_EMPTY" in result["quality"]["issues"]


def test_rehashed_receipt_timestamp_forgery_does_not_pass_identity(tmp_path):
    result = run(Store(tmp_path), Vendor())
    manifest = validate_collection(tmp_path, result["manifest_id"])
    manifest["metadata"]["receipts"][0]["captured_at"] = "2020-01-01T00:00:00+00:00"
    identity = rewrite_manifest(tmp_path, manifest)
    with pytest.raises(IngestionError, match="RECEIPT_IDENTITY"):
        validate_collection(tmp_path, identity)


def test_rehashed_parquet_type_change_fails_before_rows_are_read(tmp_path):
    result = run(Store(tmp_path), Vendor())
    manifest = validate_collection(tmp_path, result["manifest_id"])
    item = manifest["files"][0]
    path = Path(result["path"]) / item["path"]
    table = pq.ParquetFile(path).read()
    schema = pa.schema([("request_id", pa.string()), ("receipt_id", pa.string()),
                        ("row_index", pa.int32()), ("record_json", pa.string())])
    path.chmod(0o600)
    pq.write_table(table.cast(schema), path, row_group_size=128)
    item.update(bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    identity = rewrite_manifest(tmp_path, manifest)
    with pytest.raises(IngestionError, match="PARQUET_SCHEMA"):
        validate_collection(tmp_path, identity)


def test_migration_rebuilds_checkpoint_and_resumes_without_refetch(tmp_path):
    from lqw.migration import export_workspace, import_workspace
    source, vendor = Store(tmp_path / "source"), Vendor()
    partial = run(source, vendor, max_requests=3)
    source.publish_collection(partial["manifest_id"])
    original_calls = copy.deepcopy(vendor.calls)
    archive = export_workspace(source)
    imported = import_workspace(archive["path"], tmp_path / "destinations")
    target = Store(imported["path"])
    assert not (target.root / ".ingestion-staging").exists()
    result = run(target, vendor, config=None)
    assert result["status"] == "completed"
    assert all(vendor.calls.count(call) == 1 for call in original_calls)
    restored = target.root / ".ingestion-staging" / JOB / "receipts"
    old_ids = {row["id"] for row in validate_collection(source.root, partial["manifest_id"])["metadata"]["receipts"]}
    assert old_ids <= {path.stem for path in restored.glob("*.json")}


def test_restore_is_local_and_cannot_overwrite_an_existing_job(tmp_path):
    source, vendor = Store(tmp_path), Vendor()
    result = run(source, vendor, max_requests=1)
    source.publish_collection(result["manifest_id"])
    with pytest.raises(IngestionError, match="ALREADY_EXISTS"):
        restore_checkpoint_from_collection(source, result["collection_id"])
    assert len(vendor.calls) == 1


def test_restored_invalid_calendar_stays_blocked_without_network(tmp_path):
    import shutil
    def override(payload, _):
        if payload["api_name"] == "trade_cal":
            return response("trade_cal", [])
    source, vendor = Store(tmp_path / "source"), Vendor(override)
    result = run(source, vendor)
    assert result["status"] == "blocked"
    target = Store(tmp_path / "target")
    shutil.copytree(source.root / "collections", target.root / "collections")
    target.publish_collection(result["manifest_id"])
    before = len(vendor.calls)
    assert run(target, vendor, config=None)["status"] == "blocked"
    assert len(vendor.calls) == before


def test_resumption_reuses_readonly_receipt_shards(tmp_path, monkeypatch):
    store, vendor = Store(tmp_path), Vendor()
    first = run(store, vendor, max_requests=1)
    assert first['files']
    first_path = Path(first['path']) / first['files'][0]['path']
    inode = first_path.stat().st_ino
    assert first_path.stat().st_mode & 0o222 == 0
    original = pq.ParquetWriter
    writes = []
    def tracked(*args, **kwargs):
        writes.append(str(args[0]))
        return original(*args, **kwargs)
    monkeypatch.setattr(pq, 'ParquetWriter', tracked)
    second = run(store, vendor, max_requests=1)
    shared = Path(second['path']) / first['files'][0]['path']
    assert shared.stat().st_ino == inode
    assert len(writes) == 1  # Only the newly obtained second exchange calendar.
    assert validate_collection(tmp_path, first['manifest_id'])
    assert validate_collection(tmp_path, second['manifest_id'])
    first_path.chmod(0o600)
    first_path.write_bytes(first_path.read_bytes() + b'corruption')
    for result in (first, second):
        with pytest.raises(IngestionError, match='FILE_HASH'):
            validate_collection(tmp_path, result['manifest_id'])
    with pytest.raises(IngestionError, match='SHARD_CACHE_CORRUPT'):
        run(store, vendor, max_requests=1)


def test_optional_evidence_datasets_keep_documented_request_shapes_and_caps(tmp_path):
    def override(payload, _):
        api, params = payload['api_name'], payload['params']
        if api == 'bse_mapping':
            return response(api, [{'name': '测试公司', 'o_code': '430047.BJ', 'n_code': '920047.BJ', 'list_date': '20200727'}])
        if api == 'namechange':
            return response(api, [{'ts_code': params['ts_code'], 'name': '*ST测试', 'start_date': '20191231',
                                   'end_date': None, 'ann_date': '20191230', 'change_reason': 'ST'}])
        if api in {'stock_st', 'dividend'}:
            return response(api, [])
    vendor = Vendor(override)
    result = run(Store(tmp_path), vendor, config={**CONFIG, 'datasets': list(ingestion.SUPPORTED_DATASETS)})
    assert result['status'] == 'completed'
    assert result['quality']['complete'] is False
    calls = {api: [x for x in vendor.calls if x['api_name'] == api] for api in ingestion.EVIDENCE_DATASETS}
    assert len(calls['bse_mapping']) == 1 and calls['bse_mapping'][0]['params'] == {'limit': 1000}
    assert len(calls['stock_st']) == 2 and all(x['params']['limit'] == 1000 for x in calls['stock_st'])
    assert len(calls['dividend']) == 3 and all(x['params']['limit'] == 2000 for x in calls['dividend'])
    assert all(set(x['params']) == {'ts_code', 'limit'} for x in calls['namechange'] + calls['dividend'])
    assert validate_collection(tmp_path, result['manifest_id'])


def test_historical_prefixed_identifier_is_preserved_not_deleted(tmp_path):
    def override(payload, _):
        if payload['api_name'] == 'stock_basic' and payload['params'] == {'exchange': 'SSE', 'list_status': 'D', 'limit': 5000}:
            return response('stock_basic', [{'ts_code': 'T600018.SH', 'symbol': 'T600018', 'name': '已退市历史证券',
                         'market': None, 'exchange': 'SSE', 'list_status': 'D', 'list_date': '20000719', 'delist_date': '20061020'}])
    result = run(Store(tmp_path), Vendor(override))
    assert result['status'] == 'completed'
    rows = list(ingestion.iter_collection_rows(tmp_path, result['manifest_id'], datasets=['stock_basic']))
    assert any(row['record']['ts_code'] == 'T600018.SH' for row in rows)
    assert result['coverage']['known_security_count'] == 4


def test_under_requested_cap_does_not_hide_vendor_code_gaps(tmp_path):
    def override(payload, _):
        if payload['api_name'] == 'adj_factor' and 'ts_code' not in payload['params']:
            return response('adj_factor', vendor_rows('adj_factor', payload['params'])[:-1])
    vendor = Vendor(override)
    store = Store(tmp_path)
    first = run(store, vendor, config={'start_date': '2024-01-02', 'end_date': '2024-01-02'}, max_requests=22)
    assert first['status'] == 'partial' and first['progress']['pending'] == 1
    with vendor.client() as client:
        second = collect_raw(store, client=client, job_id=JOB, max_requests=1)
    assert second['status'] == 'completed'
    assert vendor.calls[-1]['params']['ts_code'] == '430047.BJ'
    manifest = validate_collection(tmp_path, second['manifest_id'])
    assert manifest['metadata']['vendor_coverage']['complete'] is True
    assert second['coverage']['complete'] is False


def test_missing_vendor_code_after_explicit_single_code_response_blocks(tmp_path):
    def override(payload, _):
        if payload['api_name'] == 'adj_factor':
            rows = vendor_rows('adj_factor', payload['params'])
            return response('adj_factor', [row for row in rows if row['ts_code'] != '430047.BJ'])
    result = run(Store(tmp_path), Vendor(override), config={'start_date': '2024-01-02', 'end_date': '2024-01-02'})
    assert result['status'] == 'blocked'
    assert 'DATED_VENDOR_CODE_MISSING' in result['quality']['issues']
    assert 'DATED_VENDOR_COVERAGE_INCOMPLETE' in result['quality']['issues']


def test_v2_long_period_uses_dates_instead_of_all_code_year_products(tmp_path):
    vendor = Vendor()
    result = run(Store(tmp_path), vendor, config={'start_date': '2024-01-01', 'end_date': '2024-02-02'}, max_requests=17)
    manifest = validate_collection(tmp_path, result['manifest_id'])
    factor = [row for row in manifest['metadata']['requests'] if row['api'] == 'adj_factor']
    assert len(factor) == 33  # this vendor fixture explicitly calls all natural dates open
    assert all(set(row['params']) == {'trade_date'} for row in factor)
    assert manifest['metadata']['planner_version'] == ingestion.PLANNER_VERSION


def test_v2_seed_fallback_skips_explicitly_expired_master_but_retains_it(tmp_path, monkeypatch):
    monkeypatch.setattr(ingestion, 'REQUEST_LIMIT', 4)
    def override(payload, _):
        if payload['api_name'] == 'stock_basic' and payload['params']['exchange'] == 'SSE' and payload['params']['list_status'] == 'D':
            source = vendor_rows('stock_basic', {'exchange': 'SSE', 'list_status': 'L'})[0]
            return response('stock_basic', [dict(source, ts_code='T600018.SH', list_status='D', delist_date='20061020')])
        if payload['api_name'] == 'adj_factor' and 'ts_code' not in payload['params']:
            rows = vendor_rows('adj_factor', payload['params'])
            return response('adj_factor', rows[:2] + [dict(rows[0], ts_code='600001.SH'), dict(rows[0], ts_code='600002.SH')])
    vendor = Vendor(override)
    result = run(Store(tmp_path), vendor, config={'start_date': '2024-01-02', 'end_date': '2024-01-02'})
    assert result['status'] == 'completed'
    calls = [row['params']['ts_code'] for row in vendor.calls if row['api_name'] == 'adj_factor' and 'ts_code' in row['params']]
    assert calls == ['430047.BJ']
    manifest = validate_collection(tmp_path, result['manifest_id'])
    assert manifest['metadata']['coverage']['known_security_count'] == 4
