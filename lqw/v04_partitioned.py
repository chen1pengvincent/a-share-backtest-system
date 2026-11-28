"""Indexed, compressed v0.4 observations with the original logical identity.

Only storage changes: one Dataset still owns the complete security denominator,
calendar and metadata. A window is selected across all partitions before the
strategy receives it. No account, ranking, state or label is partitioned here.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import OrderedDict, defaultdict
from collections.abc import Mapping, Sequence
from copy import copy, deepcopy
from datetime import datetime, timezone
import hashlib
import heapq
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile
import threading
import zlib

from .contracts import ResearchBlocked, iso_date
from .store import canonical
from .v04_inputs import (
    Dataset, _revision_time, cutoff, timestamp, normalize_dataset_bar, normalize_dataset_metadata,
    field_origin_sources, validate_field_origins,
    dataset_json_chunks, corporate_selector,
    STATIC_PROJECTION_CONTRACT, stable_projection_row, projection_algorithm_identity,
)
from .v04_corporate_partitions import (
    COLLECTIONS as CORPORATE_COLLECTIONS, SCHEMA as CORPORATE_SCHEMA,
    CorporateDirectory, CorporateSequence, write_directory,
)
from .v04_immutable import FrozenDict, frozen_row, row_cost, SharedJSONPool, frozen_origins

LEGACY_FORMAT = "v04-partitioned-sqlite-1"
FORMAT = "v04-partitioned-sqlite-2"
SUPPORTED_FORMATS = {LEGACY_FORMAT, FORMAT}
MAX_METADATA_BYTES = 64 * 1024**2
MAX_ROW_BYTES = 4 * 1024**2
MAX_CHUNK_BYTES = 8 * 1024**2
WRITE_BUFFER_BYTES = 64 * 1024**2
DECODED_CACHE_BYTES = 128 * 1024**2
MAX_VALIDATED_CHUNKS = 65536
ROLLING_CACHE_BYTES = 1536 * 1024**2
ORIGIN_POOL_BYTES = 32 * 1024**2
SHARED_JSON_POOL_BYTES = 32 * 1024**2
MAX_ROLLING_HISTORY = 256
MERGE_WINDOW_BYTES = 160 * 1024**2
VALIDATION_CONTRACT = "v04-partition-validation-2"
SHA = re.compile(r"[a-f0-9]{64}\Z")
_VERIFIED_FILES = OrderedDict()
_VERIFIED_LOCK = threading.Lock()
MAX_VERIFIED_FILES = 64


def _hash_index_row(hasher, value):
    hasher.update(_raw(list(value)))
    hasher.update(b"\n")


def _fail(code, message):
    raise ResearchBlocked(code, message)


def _path(value):
    result = Path(value).absolute()
    for p in (result,*result.parents):
        if p.is_symlink():
            # macOS itself routes its standard temporary directories here.
            # Other redirects (including a user-created inner link) are denied.
            if p not in {Path("/var"),Path("/tmp")} or p.resolve()!=Path("/private"+str(p)):
                _fail("v04_partition_path", "分区资料路径不能经过符号链接。")
    return result.resolve(strict=False)


def _fingerprint(path):
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        _fail("v04_partition_path", "分区资料必须是普通文件。")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def file_sha256(path):
    result = hashlib.sha256()
    with _path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def _raw(value):
    try:
        return canonical(value).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        _fail("v04_partition_json", "分区资料必须是有限、可编码的JSON对象。")


def _decode(raw, *, check_canonical=True, known_canonical=False):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result
    try:
        if known_canonical:
            # Only _chunk supplies this after matching the complete raw SHA
            # and index binding of bytes already parsed and validated here.
            return json.loads(raw)
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if check_canonical and _raw(value) != raw:
            raise ValueError("noncanonical")
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError):
        _fail("v04_partition_json", "分区内容不是唯一、完整的规范JSON。")


class _LogicalHash:
    """Exactly dataset_digest(metadata | {'bars': ordered_rows}), without a list."""
    def __init__(self, metadata):
        self.metadata = metadata
        self.keys = sorted(set(metadata) | {"bars"})
        self.index = self.keys.index("bars")
        self.hash = hashlib.sha256(b"{")
        for key in self.keys[:self.index]:
            self.hash.update(_raw(key) + b":")
            for block in dataset_json_chunks(metadata[key]):
                self.hash.update(block)
            self.hash.update(b",")
        self.hash.update(b'"bars":[')
        self.count = 0

    def append(self, raw):
        if self.count:
            self.hash.update(b",")
        self.hash.update(raw)
        self.count += 1

    def finish(self):
        result = self.hash.copy()
        result.update(b"]")
        for key in self.keys[self.index+1:]:
            result.update(b"," + _raw(key) + b":")
            for block in dataset_json_chunks(self.metadata[key]):
                result.update(block)
        result.update(b"}")
        return result.hexdigest()


def _key(row):
    return row["date"], row["security_id"], _revision_time(row), row.get("revision", "original")


def _visibility_bound(row,evidence):
    times=[timestamp(row["published_at"])] if row.get("published_at") else [datetime.min.replace(tzinfo=timezone.utc)]
    if evidence=="recorded":
        times.extend(timestamp(row[k]) for k in ("acquired_at","validated_at"))
        times.append(_revision_time(row))
    return max(times).astimezone(timezone.utc).isoformat()


def write_partitioned(path, metadata, rows, *, cancelled=None, progress=None, max_file_bytes=None):
    """Atomically write a sorted row stream; never overwrite an existing file.

    ``rows`` must use Dataset's canonical (date, security, revision time, id)
    order. This permits bounded validation and the identical logical SHA.
    Unknown and missing observations are retained exactly as provided.
    """
    path = _path(path)
    if max_file_bytes is not None and (type(max_file_bytes) is not int or max_file_bytes < 4096):
        _fail("v04_partition_budget","分区文件容量须为明确的正整数字节且不少于一个SQLite页。")
    if path.exists():
        _fail("v04_partition_exists", "分区资料目标已存在，不能覆盖旧输入。")
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = normalize_dataset_metadata(metadata)
    storage_meta = {k:v for k,v in meta.items() if k not in CORPORATE_COLLECTIONS}
    header = _raw(storage_meta)
    if len(header) > MAX_METADATA_BYTES:
        _fail("v04_partition_metadata", "分区资料元数据超过64MiB；不能删去范围或事件后保存。")
    identities, calendar = {s["security_id"] for s in meta["securities"]}, set(meta["calendar"])
    origin_sources = field_origin_sources(meta)
    metadata_sha = hashlib.sha256(header).hexdigest()
    chunk_hasher, conflict_hasher = hashlib.sha256(), hashlib.sha256()
    logical, buffers, total_buffer = _LogicalHash(meta), OrderedDict(), 0
    projection_algorithm = projection_algorithm_identity()
    static_eligible = meta["evidence_kind"] in {"synthetic","latest_series"}
    previous, current_pair, pair_revisions, month = None, None, set(), None
    conflict_group, conflict_times = None, []
    row_count, chunk_count, raw_bytes, peak_buffer = 0, 0, 0, 0
    fd, name = tempfile.mkstemp(prefix=".v04-partition-", suffix=".sqlite", dir=path.parent)
    os.close(fd)
    temporary, db = Path(name), None
    try:
        db = sqlite3.connect(temporary)
        if max_file_bytes is not None:
            db.execute("PRAGMA page_size=4096")
            db.execute(f"PRAGMA max_page_count={max_file_bytes // 4096}")
        db.executescript("""
            PRAGMA journal_mode=DELETE;
            PRAGMA synchronous=FULL;
            PRAGMA temp_store=MEMORY;
            PRAGMA cache_size=-8192;
            CREATE TABLE header (id INTEGER PRIMARY KEY CHECK(id=1), payload BLOB NOT NULL);
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY, security_id TEXT NOT NULL, month TEXT NOT NULL,
                first_date TEXT NOT NULL, last_date TEXT NOT NULL,
                row_count INTEGER NOT NULL, raw_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL, payload BLOB NOT NULL);
            CREATE INDEX by_security ON chunks(security_id,last_date,first_date);
            CREATE INDEX by_month ON chunks(month,security_id,first_date);
            CREATE TABLE conflicts (
                security_id TEXT NOT NULL, date TEXT NOT NULL, revision_time TEXT NOT NULL,
                available_at TEXT NOT NULL, PRIMARY KEY(security_id,date,revision_time)) WITHOUT ROWID;
        """)
        corporate_directory = write_directory(db, meta, cancelled=cancelled)
        corporate_sha = hashlib.sha256(_raw(corporate_directory)).hexdigest()

        def flush_conflict():
            if len(conflict_times)>=2:
                day,sid,revision=conflict_group
                values=(sid,day,revision,sorted(conflict_times)[1])
                _hash_index_row(conflict_hasher,values)
                db.execute("INSERT INTO conflicts VALUES(?,?,?,?)",values)

        def flush(sid):
            nonlocal total_buffer, chunk_count, raw_bytes
            item = buffers.pop(sid)
            raw = b"[" + b",".join(item["rows"]) + b"]"
            if len(raw) > MAX_CHUNK_BYTES:
                _fail("v04_partition_chunk", "同一证券同一日期的完整版本超过分区块上限，不能截去修订。")
            payload = zlib.compress(raw, level=6)
            index=(chunk_count,sid,item["first"][:7],item["first"],item["last"],
                   len(item["rows"]),len(raw),hashlib.sha256(raw).hexdigest())
            _hash_index_row(chunk_hasher,index)
            db.execute("INSERT INTO chunks VALUES(?,?,?,?,?,?,?,?,?)",(*index,payload))
            total_buffer -= item["size"]
            chunk_count += 1
            raw_bytes += len(raw)

        for source in rows:
            if cancelled and cancelled():
                _fail("cancelled", "分区资料写入已取消；未登记不完整输入。")
            row = normalize_dataset_bar(source, identities, calendar, meta["evidence_kind"])
            validate_field_origins(row, origin_sources)
            key, pair = _key(row), (row["date"], row["security_id"])
            if previous is not None and key < previous:
                _fail("v04_partition_order", "输入流未按日期、证券和可用版本递增，不能静默重排或遗漏。")
            if pair != current_pair:
                pair_revisions, current_pair = set(), pair
            revision = row.get("revision", "original")
            if revision in pair_revisions:
                _fail("bar_identity", "行情版本重复，不能按分区边界隐藏重复。")
            pair_revisions.add(revision)
            static_eligible = static_eligible and len(pair_revisions)==1 and stable_projection_row(row,meta["evidence_kind"],meta["calendar"][-1])
            group=(row["date"],row["security_id"],_revision_time(row).astimezone(timezone.utc).isoformat())
            if group!=conflict_group:
                flush_conflict()
                conflict_group,conflict_times=group,[]
            conflict_times=sorted([*conflict_times,_visibility_bound(row,meta["evidence_kind"])])[:2]
            previous = key
            if month is not None and row["date"][:7] != month:
                for sid in list(buffers):
                    flush(sid)
                db.commit()
            month = row["date"][:7]
            raw = _raw(row)
            if len(raw) > MAX_ROW_BYTES:
                _fail("v04_partition_row", "单条完整行情超过4MiB，未截断输入。")
            sid = row["security_id"]
            item = buffers.get(sid)
            if item and item["last"] != row["date"] and (len(item["rows"]) >= 128 or item["size"] + len(raw) + 2 > MAX_CHUNK_BYTES):
                flush(sid)
                item = None
            if item is None:
                item = {"first": row["date"], "last": row["date"], "rows": [], "size": 0}
                buffers[sid] = item
            item["rows"].append(raw)
            item["last"] = row["date"]
            item["size"] += len(raw) + 1
            total_buffer += len(raw) + 1
            peak_buffer = max(peak_buffer, total_buffer)
            if item["size"] + 2 > MAX_CHUNK_BYTES:
                _fail("v04_partition_chunk", "同一证券同一日期的完整版本超过8MiB，未截断修订。")
            # Do not split a date's revisions. Flush another security first.
            while total_buffer > WRITE_BUFFER_BYTES and len(buffers) > 1:
                candidate = next(x for x in buffers if x != sid)
                flush(candidate)
            logical.append(raw)
            row_count += 1
            if progress and row_count % 10000 == 0:
                progress({"rows": row_count, "partitions": chunk_count, "buffer_bytes": total_buffer})
        for sid in list(buffers):
            flush(sid)
        flush_conflict()
        static_contract = {"contract":STATIC_PROJECTION_CONTRACT,"algorithm_sha256":projection_algorithm,
            "evidence_kind":meta["evidence_kind"],"eligible":bool(static_eligible and projection_algorithm==projection_algorithm_identity()),
            "row_count":row_count}
        static_sha = hashlib.sha256(_raw(static_contract)).hexdigest()
        manifest = {"format": FORMAT, "identity": logical.finish(), "metadata": storage_meta,
            "corporate_directory": corporate_directory,
            "static_window_contract":static_contract,
            "row_count": row_count, "partition_count": chunk_count, "uncompressed_bytes": raw_bytes,
            "write_peak_buffer_bytes": peak_buffer,
            "validation_roots":{"contract":VALIDATION_CONTRACT,"metadata_sha256":metadata_sha,
                "chunk_index_sha256":chunk_hasher.hexdigest(),"conflict_index_sha256":conflict_hasher.hexdigest(),
                "corporate_directory_sha256":corporate_sha,"static_window_contract_sha256":static_sha},
            "partition_policy": "security_month_bounded_chunks_no_revision_date_split"}
        encoded_manifest=_raw(manifest)
        if len(encoded_manifest)>MAX_METADATA_BYTES:
            _fail("v04_partition_metadata", "完整分区头部超过64MiB；未截断目录或元数据。")
        db.execute("INSERT INTO header VALUES(1,?)", (encoded_manifest,))
        db.commit()
        db.close()
        db = None
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        if path.exists():
            _fail("v04_partition_exists", "分区资料目标在写入期间出现，未覆盖。")
        # link is an atomic no-replace publication on this same filesystem.
        os.link(temporary, path)
        temporary.unlink()
        path.chmod(0o444)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        checksum=file_sha256(path)
        proof={"schema_version":VALIDATION_CONTRACT,"method":"stream_validated_writer", "format":FORMAT,
            "file_sha256":checksum,"logical_sha256":manifest["identity"],"metadata_sha256":metadata_sha,
            "chunk_index_sha256":chunk_hasher.hexdigest(),"conflict_index_sha256":conflict_hasher.hexdigest(),
            "corporate_directory_sha256":corporate_sha,
            "static_window_contract_sha256":static_sha,
            "row_count":row_count,"partition_count":chunk_count,"uncompressed_bytes":raw_bytes}
        return {**manifest, "metadata":meta, "file_sha256":checksum,"file_bytes":path.stat().st_size,"validation_proof":proof}
    except sqlite3.DatabaseError as exc:
        if getattr(exc,"sqlite_errorcode",None)==sqlite3.SQLITE_FULL:
            _fail("v04_partition_budget","写入达到文件容量上限或可用空间不足，未登记不完整资料。")
        raise
    finally:
        if db is not None:
            db.close()
        temporary.unlink(missing_ok=True)
        Path(str(temporary)+"-journal").unlink(missing_ok=True)


class _Bars(Sequence):
    def __init__(self, dataset):
        self.dataset = dataset

    def __len__(self):
        return self.dataset.row_count

    def __iter__(self):
        yield from self.dataset.iter_bars()

    def __getitem__(self, index):
        if isinstance(index, slice):
            start, stop, step = index.indices(len(self))
            if step < 1:
                _fail("v04_partition_slice", "逆向全资料切片需使用明确日期查询。")
            return [row for i,row in enumerate(self) if start <= i < stop and (i-start) % step == 0]
        if type(index) is not int:
            raise TypeError(index)
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        for i,row in enumerate(self):
            if i == index:
                return row
        raise IndexError(index)


class _Rows(Mapping):
    def __init__(self, dataset):
        self.dataset = dataset

    def __iter__(self):
        return iter(self.dataset.securities)

    def __len__(self):
        return len(self.dataset.securities)

    def __getitem__(self, sid):
        if sid not in self.dataset.securities:
            raise KeyError(sid)
        return list(self.dataset.iter_bars(securities={sid}))


class _Days(Mapping):
    def __init__(self, dataset):
        self.dataset = dataset

    def __iter__(self):
        return iter(self.dataset.calendar)

    def __len__(self):
        return len(self.dataset.calendar)

    def __getitem__(self, day):
        if day not in self.dataset._calendar_set:
            raise KeyError(day)
        return self.dataset.day_versions(day)


class PartitionedDataset(Dataset):
    def __init__(self, path, *, expected_sha256=None, expected_identity=None, verify=True, _registered_proof=None):
        self.path = _path(path)
        self._fingerprint = _fingerprint(self.path)
        self._expected_file_sha = expected_sha256
        self._expected_identity = expected_identity
        self._registered_proof = deepcopy(_registered_proof)
        if expected_sha256 is not None and not SHA.fullmatch(str(expected_sha256)):
            _fail("v04_partition_hash", "分区资料文件摘要无效。")
        self._db = sqlite3.connect(self.path.as_uri() + "?mode=ro&immutable=1", uri=True, check_same_thread=False)
        self._db.execute("PRAGMA trusted_schema=OFF")
        self._db.execute("PRAGMA query_only=ON")
        self._db.execute("PRAGMA cache_size=-8192")
        self._db.execute("PRAGMA mmap_size=0")
        try:
            schema = {(r[0],r[1]) for r in self._db.execute("SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
            base_schema = {("table","header"),("table","chunks"),("table","conflicts"),("index","by_security"),("index","by_month")}
            rows = self._db.execute("SELECT id,payload FROM header").fetchall()
            if len(rows) != 1 or rows[0][0] != 1 or len(rows[0][1]) > MAX_METADATA_BYTES:
                raise ValueError
            self.manifest = _decode(bytes(rows[0][1]))
            if not isinstance(self.manifest,dict):
                raise ValueError
            expected_schema = base_schema | (CORPORATE_SCHEMA if self.manifest.get("format") == FORMAT else set())
            if schema != expected_schema:
                raise ValueError
        except (ValueError, TypeError, sqlite3.Error):
            self.close()
            _fail("v04_partition_manifest", "分区资料结构或清单无效。")
        value = self.manifest
        if (not isinstance(value, dict) or value.get("format") not in SUPPORTED_FORMATS or not SHA.fullmatch(str(value.get("identity")))
                or type(value.get("row_count")) is not int or value["row_count"] < 0
                or type(value.get("partition_count")) is not int or value["partition_count"] < 0):
            self.close()
            _fail("v04_partition_manifest", "分区资料清单格式无效。")
        self.data = normalize_dataset_metadata(value["metadata"])
        if self.data != value["metadata"]:
            self.close()
            _fail("v04_partition_metadata", "分区元数据不是规范版本。")
        self.identity, self.evidence = value["identity"], self.data["evidence_kind"]
        if expected_identity is not None and self.identity != expected_identity:
            self.close()
            _fail("v04_input_identity", "分区资料语义身份不一致。")
        self.calendar = self.data["calendar"]
        self._calendar_set = set(self.calendar)
        self.securities = {s["security_id"]:s for s in self.data["securities"]}
        self._origin_sources = field_origin_sources(self.data)
        self._reviews = ()
        self._cache, self._cache_size, self._verified = OrderedDict(), 0, None
        self._validated_chunks = OrderedDict()
        self._day_cache = None
        self._context_current = None
        self._projection_algorithm = projection_algorithm_identity()
        self._static_eligible = False
        self._rolling = OrderedDict()
        self._rolling_bytes = 0
        self._rolling_overhead_bytes = 0
        self._origin_usage_bytes = 0
        self._rolling_window = None
        self._context_readonly = False
        self._context_origins = {}
        self._origin_pool = OrderedDict()
        self._origin_pool_bytes = 0
        self._origin_usage = {}
        self._shared_json_pool = SharedJSONPool(SHARED_JSON_POOL_BYTES)
        self.statistics = {"decoded_rows":0,"decoded_bytes":0,"peak_cache_estimated_bytes":0,"chunk_reads":0,"cache_hits":0,
                           "verification_cache_hits":0,"validated_rows":0,"validation_cache_hits":0,
                           "peak_validated_chunk_count":0}
        static=value.get("static_window_contract")
        if static is not None and (not isinstance(static,dict) or set(static)!={"contract","algorithm_sha256","evidence_kind","eligible","row_count"}
                or static.get("contract")!=STATIC_PROJECTION_CONTRACT or not SHA.fullmatch(str(static.get("algorithm_sha256")))
                or static.get("evidence_kind")!=self.evidence or type(static.get("eligible")) is not bool
                or type(static.get("row_count")) is not int or static["row_count"]!=value["row_count"]):
            self.close()
            _fail("v04_partition_static_contract", "历史展示稳定性证明结构或范围无效。")
        self._corporate = None
        if value["format"] == FORMAT:
            if set(value["metadata"]) & set(CORPORATE_COLLECTIONS):
                self.close()
                _fail("v04_partition_metadata", "公司原件不能同时出现在头部和分块目录中。")
            self._corporate = CorporateDirectory(self,value.get("corporate_directory"))
            for collection in self._corporate.descriptors:
                self.data[collection] = CorporateSequence(self._corporate,collection)
        self.data["content_sha256"] = self.identity
        self.data["bars"] = _Bars(self)
        self.rows, self.by_day = _Rows(self), _Days(self)
        if verify:
            if _registered_proof is not None:
                self.verify_registered(_registered_proof)
            else:
                self.verify()

    @property
    def row_count(self):
        return self.manifest["row_count"]

    @property
    def metadata(self):
        return {k:list(v) if isinstance(v,CorporateSequence) else deepcopy(v)
                for k,v in self.data.items() if k not in {"bars","content_sha256"}}

    @property
    def metadata_header(self):
        """Small retained metadata; three company collections are separate streams."""
        return deepcopy({k:v for k,v in self.data.items()
                         if k not in {"bars","content_sha256",*CORPORATE_COLLECTIONS}})

    def iter_corporate_actions(self, *, securities=None, event_ids=None, through_date=None):
        if self._corporate is None:
            yield from super().iter_corporate_actions(securities=securities,event_ids=event_ids,through_date=through_date)
            return
        ids,events=corporate_selector(securities),corporate_selector(event_ids)
        if through_date is not None:
            iso_date(through_date)
        yield from self._corporate.iter_rows("corporate_actions",securities=ids,event_ids=events,through_date=through_date)

    def iter_corporate_issues(self, *, securities=None, through_date=None):
        if self._corporate is None:
            yield from super().iter_corporate_issues(securities=securities,through_date=through_date)
            return
        ids=corporate_selector(securities)
        if through_date is not None:
            iso_date(through_date)
        yield from self._corporate.iter_rows("corporate_action_issues",securities=ids,through_date=through_date)

    def iter_corporate_no_distributions(self, *, securities=None, through_date=None):
        if self._corporate is None:
            yield from super().iter_corporate_no_distributions(securities=securities,through_date=through_date)
            return
        ids=corporate_selector(securities)
        if through_date is not None:
            iso_date(through_date)
        yield from self._corporate.iter_rows("corporate_no_distributions",securities=ids,through_date=through_date)

    def close(self):
        db = getattr(self,"_db",None)
        if db is not None:
            db.close()
            self._db = None
        if hasattr(self,"_shared_json_pool"):
            self._clear_rolling()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _unchanged(self):
        try:
            changed=_path(self.path)!=self.path or _fingerprint(self.path)!=self._fingerprint
        except OSError:
            changed=True
        if changed:
            _fail("v04_partition_changed", "分区资料在读取期间发生变化，停止使用缓存或复算。")

    def _query(self, sql, parameters=()):
        # A context has its own before/after fingerprint boundary. Nothing is
        # returned to the caller until that boundary succeeds, so thousands of
        # nested read-only SQL cursors need not repeat the same path traversal.
        guarded = self._context_current is not None
        if not guarded:
            self._unchanged()
        cursor=None
        try:
            cursor=self._db.execute(sql,parameters)
            while True:
                row=cursor.fetchone()
                if row is None:
                    break
                yield row
        except sqlite3.Error:
            _fail("v04_partition_read", "分区索引读取失败，未缩小数据范围。")
        finally:
            if cursor is not None and self._db is not None:
                cursor.close()
            if not guarded:
                self._unchanged()

    def _chunk(self, record):
        identity,sid,month,first,last,count,size,sha,payload = record
        cached = self._cache.pop(identity,None)
        if cached is not None:
            self._cache[identity] = cached
            self.statistics["cache_hits"] += 1
            return cached[0]
        if (sid not in self.securities or type(size) is not int or not 2 <= size <= MAX_CHUNK_BYTES
                or type(count) is not int or count < 1 or not SHA.fullmatch(str(sha))
                or first not in self._calendar_set or last not in self._calendar_set
                or first > last or month != first[:7] or month != last[:7]
                or not isinstance(payload,bytes) or len(payload) > MAX_CHUNK_BYTES+65536):
            _fail("v04_partition_index", "分区索引的身份、日期或容量无效。")
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(payload, size+1)
            if len(raw) != size or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail or hashlib.sha256(raw).hexdigest() != sha:
                raise ValueError
        except (ValueError,zlib.error):
            _fail("v04_partition_chunk", "分区压缩块不完整、超限或内容摘要不一致。")
        binding = (sid,month,first,last,count,size,sha)
        prior = self._validated_chunks.pop(identity,None)
        rows = _decode(raw,check_canonical=False,known_canonical=prior==binding)
        if (not isinstance(rows,list) or len(rows)!=count or not rows
                or any(not isinstance(r,dict) or r.get("security_id") != sid or r.get("date","")[:7] != month for r in rows)
                or rows[0].get("date")!=first or rows[-1].get("date")!=last):
            _fail("v04_partition_chunk", "分区块与索引中的证券、日期或行数不一致。")
        if prior == binding:
            # The unchanged reader fingerprint, exact index tuple and freshly
            # checked raw SHA bind every byte to the earlier full validation.
            # Only a small tuple survives decoded-object cache eviction.
            self.statistics["validation_cache_hits"] += 1
        else:
            previous, revisions, current_date = None, set(), None
            for row in rows:
                normalize_dataset_bar(row,self.securities,self._calendar_set,self.evidence,copy_row=False)
                validate_field_origins(row,self._origin_sources)
                key=_key(row)
                if previous is not None and key<previous:
                    _fail("v04_partition_order","同一分区内存在逆序版本。")
                if row["date"]!=current_date:
                    revisions,current_date=set(),row["date"]
                revision=row.get("revision","original")
                if revision in revisions:
                    _fail("bar_identity","同一分区内存在重复版本。")
                revisions.add(revision);previous=key
            if _raw(rows)!=raw:
                _fail("v04_partition_normalization","分区行情不是共同合同的规范JSON。")
            self.statistics["validated_rows"] += count
        if MAX_VALIDATED_CHUNKS > 0:
            self._validated_chunks[identity] = binding
            while len(self._validated_chunks) > MAX_VALIDATED_CHUNKS:
                self._validated_chunks.popitem(last=False)
        self.statistics["peak_validated_chunk_count"] = max(self.statistics["peak_validated_chunk_count"],len(self._validated_chunks))
        # Bound cache with a conservative serialized-size multiplier. The task
        # worker separately supervises actual RSS, rather than treating this
        # estimate as a physical memory guarantee.
        cost = size*4 + count*512
        while self._cache and self._cache_size+cost > DECODED_CACHE_BYTES:
            _,(_,old_cost) = self._cache.popitem(last=False)
            self._cache_size -= old_cost
        if cost <= DECODED_CACHE_BYTES:
            self._cache[identity]=(rows,cost)
            self._cache_size += cost
        self.statistics["peak_cache_estimated_bytes"]=max(self.statistics["peak_cache_estimated_bytes"],self._cache_size)
        self.statistics["decoded_rows"]+=count
        self.statistics["decoded_bytes"]+=size
        self.statistics["chunk_reads"]+=1
        return rows

    def _review(self,row):
        result = row
        for scope in self._reviews:
            if row["security_id"] in scope["security_ids"] and row["date"] in scope["dates"]:
                if result is row:
                    result=deepcopy(row)
                for field in scope["fields"]:
                    result[field]=None
                if set(scope["fields"]) & {"open","high","low","close","adj_factor"}:
                    result.pop("next_session",None)
        return result

    def with_reviews(self,reviews):
        result=copy(self)
        # Each view owns a read-only connection/cache; reviews never rewrite sources.
        result._db=sqlite3.connect(self.path.as_uri()+"?mode=ro&immutable=1",uri=True,check_same_thread=False)
        result._db.execute("PRAGMA trusted_schema=OFF")
        result._db.execute("PRAGMA query_only=ON")
        result._db.execute("PRAGMA cache_size=-8192")
        result._cache,result._cache_size,result._day_cache=OrderedDict(),0,None
        result._validated_chunks=OrderedDict()
        result._context_current=None
        result._rolling=OrderedDict()
        result._rolling_bytes=0
        result._rolling_overhead_bytes=0
        result._origin_usage_bytes=0
        result._rolling_window=None
        result._context_readonly=False
        result._context_origins={}
        result._origin_pool=OrderedDict()
        result._origin_pool_bytes=0
        result._origin_usage={}
        result._shared_json_pool=SharedJSONPool(SHARED_JSON_POOL_BYTES)
        result._reviews=tuple(deepcopy(r.get("scope",r)) for r in reviews)
        result.data=deepcopy({k:v for k,v in self.data.items() if k!="bars"})
        if self._corporate is not None:
            result._corporate=CorporateDirectory(result,self._corporate.descriptors)
            for collection in result._corporate.descriptors:
                result.data[collection]=CorporateSequence(result._corporate,collection)
        result.data["bars"]=_Bars(result)
        result.rows,result.by_day=_Rows(result),_Days(result)
        result.statistics=deepcopy(self.statistics)
        return result

    def iter_bars(self,start=None,end=None,securities=None,*,_original=False):
        if start is not None:
            iso_date(start)
        if end is not None:
            iso_date(end)
        if start and end and start>end:
            _fail("v04_partition_range","分区读取起止日期倒置。")
        ids=None if securities is None else set(securities)
        if ids is not None and ids-self.securities.keys():
            _fail("context_security","请求了未登记证券。")
        if ids is not None and not ids:
            return
        months=[row[0] for row in self._query("SELECT DISTINCT month FROM chunks ORDER BY month")
                if (start is None or row[0]>=start[:7]) and (end is None or row[0]<=end[:7])]
        for month in months:
            # Heap merge retains one block per security, not the whole month.
            # Sum of each security's largest block is a conservative bound on
            # every possible active cursor configuration in that month.
            active_bound=list(self._query("SELECT COALESCE(SUM(mx),0) FROM (SELECT MAX(raw_bytes) mx FROM chunks WHERE month=? GROUP BY security_id)",(month,)))[0][0]
            if active_bound>MERGE_WINDOW_BYTES:
                # A hostile or unusually dense cursor set must not force thousands
                # of large blocks into heap cursors simultaneously. This slower
                # path keeps only one chunk and the bounded cache resident.
                for day in self.calendar:
                    if day[:7]==month and (start is None or day>=start) and (end is None or day<=end):
                        for row in self.iter_day(day,_original=_original):
                            if ids is None or row["security_id"] in ids:
                                yield row
                continue
            # Per-security streams keep each heap cursor bounded to one chunk.
            sids=[r[0] for r in self._query("SELECT DISTINCT security_id FROM chunks WHERE month=? ORDER BY security_id",(month,))
                  if ids is None or r[0] in ids]
            def stream(sid):
                for rec in self._query("SELECT * FROM chunks WHERE month=? AND security_id=? ORDER BY first_date,id",(month,sid)):
                    if (start is None or rec[4]>=start) and (end is None or rec[3]<=end):
                        for row in self._chunk(rec):
                            if (start is None or row["date"]>=start) and (end is None or row["date"]<=end):
                                yield row if _original else self._review(row)
            merged=heapq.merge(*(stream(sid) for sid in sids),key=_key)
            for row in merged:
                yield deepcopy(row)
        self._unchanged()

    def iter_day(self,day,*,_original=False):
        iso_date(day)
        for rec in self._query("SELECT * FROM chunks WHERE first_date<=? AND last_date>=? ORDER BY security_id,first_date,id",(day,day)):
            for row in self._chunk(rec):
                if row["date"]==day:
                    yield deepcopy(row if _original else self._review(row))

    def day_versions(self,day):
        self._unchanged()
        if self._day_cache is None or self._day_cache[0]!=day:
            result=defaultdict(list)
            for row in self.iter_day(day):
                result[row["security_id"]].append(row)
            self._day_cache=(day,dict(result))
        return deepcopy(self._day_cache[1])

    def _selected(self,sid,day,count=None,*,formal=False,effective=False):
        if sid not in self.securities:
            return []
        self._assert_no_conflict(sid,day,formal=formal)
        selected=[]
        # A chunk never splits a security/date revision group. Stopping after
        # enough selected dates therefore cannot miss an old visible version.
        for rec in self._query("SELECT * FROM chunks WHERE security_id=? AND first_date<=? ORDER BY last_date DESC,id DESC",(sid,day)):
            chosen={}
            for original in self._chunk(rec):
                row=self._review(original)
                if self.visible(row,day,formal=formal):
                    old=chosen.get(row["date"])
                    if old is not None and _revision_time(old)==_revision_time(row) and old!=row:
                        _fail("ambiguous_revision","相同可用时点存在冲突版本，不能按文件顺序选值。")
                    chosen[row["date"]]=row
            for date in sorted(chosen,reverse=True):
                visible=self._visible_fields(chosen[date],day,formal=formal)
                if not effective or visible.get("suspended") is not True:
                    selected.append(visible)
                    if count and len(selected)>=count:
                        return list(reversed(selected))
        return list(reversed(selected))

    def history(self,sid,day,count=None,*,formal=False):
        # count=0 follows the original list[-0:] behavior: complete history.
        if count is not None and count<0:
            return self._selected(sid,day,formal=formal)[-count:]
        return self._selected(sid,day,count,formal=formal)

    def at(self,sid,day,*,formal=False):
        scratch=self._context_current
        if scratch is not None and scratch[0]==day and scratch[1]==formal and sid in scratch[2]:
            return deepcopy(scratch[2][sid])
        self._assert_no_conflict(sid,day,formal=formal)
        chosen=None
        for rec in self._query("SELECT * FROM chunks WHERE security_id=? AND first_date<=? AND last_date>=? ORDER BY first_date,id",(sid,day,day)):
            for original in self._chunk(rec):
                row=self._review(original)
                if row["date"]==day and self.visible(row,day,formal=formal):
                    if chosen is not None and _revision_time(chosen)==_revision_time(row) and chosen!=row:
                        _fail("ambiguous_revision","相同可用时点存在冲突版本，不能按文件顺序选值。")
                    chosen=row
        return self._visible_fields(chosen,day,formal=formal) if chosen is not None else None

    def _assert_no_conflict(self,sid,day,*,formal=False):
        if formal and self.evidence!="recorded":
            return
        end=cutoff(day).astimezone(timezone.utc).isoformat()
        rows=list(self._query("SELECT 1 FROM conflicts WHERE security_id=? AND date<=? AND available_at<=? LIMIT 1",(sid,day,end)))
        if rows:
            _fail("ambiguous_revision","相同可用时点存在冲突版本，不能按窗口边界忽略旧冲突。")

    def _context_history(self,sid,day,history_window,*,formal=False):
        if self._context_readonly:
            return self._rolling_history(sid,day,history_window)
        return self._uncached_context_history(sid,day,history_window,formal=formal)

    def _uncached_context_history(self,sid,day,history_window,*,formal=False):
        selected=self._selected(sid,day,history_window,formal=formal,effective=True)
        start=selected[0]["date"] if selected else day
        observed,current=set(),None
        for rec in self._query("SELECT * FROM chunks WHERE security_id=? AND first_date<=? AND last_date>=?",(sid,day,start)):
            for original in self._chunk(rec):
                row=self._review(original)
                if start<=row["date"]<=day and self.visible(row,day,formal=formal):
                    observed.add(row["date"])
                    if row["date"]==day and (current is None or _revision_time(row)>=_revision_time(current)):
                        current=row
        if self._context_current is not None:
            self._context_current[2][sid]=self._visible_fields(current,day,formal=formal) if current is not None else None
        days=self.calendar[bisect_left(self.calendar,start):bisect_right(self.calendar,day)]
        return selected,[date for date in days if date not in observed]

    def _freeze_projection(self,row):
        refs={}
        if self.data.get("field_source_refs_contract"):
            # The consumer includes references only for non-null visible
            # fields. Retain exactly that same set in the internal side map.
            original={field:values for field,values in row.get("field_source_refs",{}).items()
                      if row.get(field) is not None}
            key=tuple(sorted((field,tuple(values)) for field,values in original.items()))
            prior=self._origin_pool.pop(key,None)
            if prior is None:
                refs=frozen_origins(key,self._shared_json_pool)
                cost=256+sum(192+len(field)*4+sum(80+len(identity)*4 for identity in values) for field,values in key)
            else:
                refs,cost=prior
                self._origin_pool_bytes-=cost
            while self._origin_pool and (len(self._origin_pool)>=16384 or self._origin_pool_bytes+cost>ORIGIN_POOL_BYTES):
                _,(_,removed)=self._origin_pool.popitem(last=False)
                self._origin_pool_bytes-=removed
            if cost<=ORIGIN_POOL_BYTES:
                self._origin_pool[key]=(refs,cost)
                self._origin_pool_bytes+=cost
            row={key:value for key,value in row.items() if key!="field_source_refs"}
        return frozen_row(row,pool=self._shared_json_pool),refs

    @staticmethod
    def _item_origins(item):
        # Both provenance references and shared readonly proof subtrees outlive
        # their bounded lookup pools. Charge each active object until its last
        # cached row is removed, even when it has been evicted from the pool.
        selected=item["selected"]
        for row,refs in selected:
            if refs:
                yield refs
                yield from refs._shared
            yield from row._shared
        current=item["current"]
        if current is not None and (not selected or current[0] is not selected[-1][0]):
            if current[1]:
                yield current[1]
                yield from current[1]._shared
            yield from current[0]._shared

    def _counted_item_origins(self,item):
        # A window can reference the same immutable object many times. Apply
        # its counter change once while retaining the exact reference count.
        grouped={}
        for refs in self._item_origins(item):
            identity=id(refs)
            if identity in grouped:
                grouped[identity][0]+=1
            else:
                grouped[identity]=[1,refs]
        return grouped.items()

    @staticmethod
    def _usage_entry_bytes(identity,used):
        # The lookup owns an integer identity key, a mutable counter/ref pair,
        # and its current counter integer. Shared payload ownership is separate.
        return sys.getsizeof(identity)+sys.getsizeof(used)+sys.getsizeof(used[0])

    def _sync_rolling_overhead(self):
        # Read allocated container capacity in O(1), including retained spare
        # capacity after deletions. No window or shared-value graph is scanned.
        if self._rolling or self._origin_usage:
            value=(sys.getsizeof(self._rolling)+sys.getsizeof(self._origin_usage)+sys.getsizeof(None)
                   +sum(sys.getsizeof(key) for key in ("day","selected","observed","current","cost")))
        else:
            # Empty readers keep only their fixed baseline objects, and cannot
            # retain a formerly large lookup allocation at zero active charge.
            self._rolling.clear();self._origin_usage.clear();value=0
        self._rolling_bytes+=value-self._rolling_overhead_bytes
        self._rolling_overhead_bytes=value

    def _drop_rolling_item(self,item):
        self._rolling_bytes-=item["cost"]
        for identity,(count,refs) in self._counted_item_origins(item):
            used=self._origin_usage[identity]
            before=self._usage_entry_bytes(identity,used)
            used[0]-=count
            if used[0]==0:
                self._rolling_bytes-=refs._cache_cost
                del self._origin_usage[identity]
                after=0
            else:
                after=self._usage_entry_bytes(identity,used)
            self._origin_usage_bytes+=after-before
            self._rolling_bytes+=after-before
        self._sync_rolling_overhead()

    def _extra_origin_cost(self,item):
        return sum(refs._cache_cost+self._usage_entry_bytes(identity,[1,refs])
                   for identity,refs in {id(refs):refs for refs in self._item_origins(item)}.items()
                   if identity not in self._origin_usage)

    def _clear_rolling(self):
        self._rolling.clear();self._rolling_bytes=0;self._origin_usage.clear()
        self._rolling_overhead_bytes=0;self._origin_usage_bytes=0
        self._origin_pool.clear();self._origin_pool_bytes=0
        self._shared_json_pool.clear()

    def _rolling_history(self,sid,day,window):
        item=self._rolling.pop(sid,None)
        if item is not None:
            self._drop_rolling_item(item)
        if item is None or day<item["day"]:
            rows,gaps=self._uncached_context_history(sid,day,window)
            selected=[self._freeze_projection(row) for row in rows]
            start=rows[0]["date"] if rows else day
            observed=set(self.calendar[bisect_left(self.calendar,start):bisect_right(self.calendar,day)])-set(gaps)
            current=self._context_current[2].get(sid)
            current=(selected[-1] if selected and selected[-1][0]["date"]==day
                     else self._freeze_projection(current) if current is not None else None)
            item={"day":day,"selected":selected,"observed":observed,"current":current}
            self.statistics["rolling_rebuilds"]=self.statistics.get("rolling_rebuilds",0)+1
        elif day>item["day"]:
            previous=item["day"]
            item["current"]=None
            # The attestation proves unique versions, visibility from each
            # observation date and immutable displayed fields thereafter.
            for record in self._query("SELECT * FROM chunks WHERE security_id=? AND last_date>? AND first_date<=? ORDER BY first_date,id",(sid,previous,day)):
                for original in self._chunk(record):
                    if previous<original["date"]<=day:
                        row=self._visible_fields(self._review(original),day)
                        projected=self._freeze_projection(row)
                        # These labels belong to the already-owned calendar;
                        # do not retain a second date-string copy per window.
                        item["observed"].add(self.calendar[bisect_left(self.calendar,row["date"])])
                        if row.get("suspended") is not True:
                            item["selected"].append(projected)
                            if len(item["selected"])>window:
                                del item["selected"][0]
                        if row["date"]==day:
                            item["current"]=projected
            item["day"]=day
            self.statistics["rolling_advances"]=self.statistics.get("rolling_advances",0)+1
        else:
            self.statistics["rolling_same_day_hits"]=self.statistics.get("rolling_same_day_hits",0)+1
        selected=item["selected"]
        start=selected[0][0]["date"] if selected else day
        item["observed"]={date for date in item["observed"] if date>=start}
        dates=self.calendar[bisect_left(self.calendar,start):bisect_right(self.calendar,day)]
        gaps=[date for date in dates if date not in item["observed"]]
        for row,refs in selected:
            self._context_origins[id(row)]=refs
        current=item["current"]
        if current is not None:
            self._context_origins[id(current[0])]=current[1]
        self._context_current[2][sid]=current[0] if current is not None else None
        item["cost"]=0
        item["cost"]=(sys.getsizeof(item)+sys.getsizeof(selected)+sys.getsizeof(item["observed"])
            +sys.getsizeof(item["day"])+sys.getsizeof(sid)+sys.getsizeof(0)
            +sum(sys.getsizeof(pair)+row_cost(pair[0]) for pair in selected))
        if current is not None and (not selected or current[0] is not selected[-1][0]):
            item["cost"]+=sys.getsizeof(current)+row_cost(current[0])
        while self._rolling and self._rolling_bytes+item["cost"]+self._extra_origin_cost(item)>ROLLING_CACHE_BYTES:
            _,evicted=self._rolling.popitem(last=False)
            self._drop_rolling_item(evicted)
            self.statistics["rolling_evictions"]=self.statistics.get("rolling_evictions",0)+1
        if item["cost"]+self._extra_origin_cost(item)<=ROLLING_CACHE_BYTES:
            self._rolling[sid]=item
            self._rolling_bytes+=item["cost"]
            for identity,(count,refs) in self._counted_item_origins(item):
                if identity not in self._origin_usage:
                    self._origin_usage[identity]=[0,refs]
                    self._rolling_bytes+=refs._cache_cost
                    before=0
                else:
                    before=self._usage_entry_bytes(identity,self._origin_usage[identity])
                used=self._origin_usage[identity];used[0]+=count
                delta=self._usage_entry_bytes(identity,used)-before
                self._origin_usage_bytes+=delta;self._rolling_bytes+=delta
            self._sync_rolling_overhead()
            # Dict/OrderedDict may grow at this insertion. Their actual new
            # allocation must fit too, even if the payload precheck did fit.
            while self._rolling and self._rolling_bytes>ROLLING_CACHE_BYTES:
                _,evicted=self._rolling.popitem(last=False)
                self._drop_rolling_item(evicted)
                self.statistics["rolling_evictions"]=self.statistics.get("rolling_evictions",0)+1
        self.statistics["peak_origin_pool_estimated_bytes"]=max(self.statistics.get("peak_origin_pool_estimated_bytes",0),self._origin_pool_bytes)
        self.statistics["peak_shared_json_pool_estimated_bytes"]=self._shared_json_pool.peak
        self.statistics["peak_rolling_estimated_bytes"]=max(self.statistics.get("peak_rolling_estimated_bytes",0),self._rolling_bytes)
        return [row for row,_ in selected],gaps

    def context(self,day,*,securities=None,history_window=80,formal=False,account=None,readonly_history=False):
        # The per-call current-day cache reuses rows already inspected for gaps;
        # it neither persists strategy state nor changes the supplied universe.
        if self._context_current is not None:
            _fail("v04_partition_context","同一输入视图不能嵌套或并发构造context。")
        self._unchanged()
        self._context_readonly=bool(readonly_history and self._static_eligible and not formal
                                   and type(history_window) is int and 0<history_window<=MAX_ROLLING_HISTORY)
        if self._context_readonly and self._rolling_window!=history_window:
            self._clear_rolling();self._rolling_window=history_window
        self._context_origins={}
        self._context_current=(day,formal,{})
        try:
            return super().context(day,securities=securities,history_window=history_window,formal=formal,account=account,
                                   readonly_history=readonly_history)
        finally:
            self._context_current=None
            self._context_readonly=False
            self._context_origins={}
            self._unchanged()

    def _index_hashes(self):
        chunks,conflicts=hashlib.sha256(),hashlib.sha256()
        for row in self._query("SELECT id,security_id,month,first_date,last_date,row_count,raw_bytes,sha256 FROM chunks ORDER BY id"):
            _hash_index_row(chunks,row)
        for row in self._query("SELECT security_id,date,revision_time,available_at FROM conflicts ORDER BY date,security_id,revision_time"):
            _hash_index_row(conflicts,row)
        return chunks.hexdigest(),conflicts.hexdigest()

    def _make_validation_proof(self,checksum,method):
        chunk_sha,conflict_sha=self._index_hashes()
        metadata=self.manifest["metadata"]
        return {"schema_version":VALIDATION_CONTRACT,"method":method,"format":self.manifest["format"],
            "file_sha256":checksum,"logical_sha256":self.identity,
            "metadata_sha256":hashlib.sha256(_raw(metadata)).hexdigest(),
            "chunk_index_sha256":chunk_sha,"conflict_index_sha256":conflict_sha,
            "row_count":self.row_count,"partition_count":self.manifest["partition_count"],
            "uncompressed_bytes":self.manifest["uncompressed_bytes"],
            **({"corporate_directory_sha256":self._corporate.verify_indexes()} if self._corporate is not None else {}),
            **({"static_window_contract_sha256":hashlib.sha256(_raw(self.manifest["static_window_contract"])).hexdigest()}
               if "static_window_contract" in self.manifest else {})}

    def verify_registered(self,proof):
        """Reuse a registry attestation, with a fresh full-file SHA on cache miss.

        The caller must obtain proof from an immutable trusted registry record,
        never from the candidate file's own header or an import request. Imports
        and unregistered files still use verify(), which reads every row.
        """
        self._unchanged()
        fields={"schema_version","method","format","file_sha256","logical_sha256","metadata_sha256",
                "chunk_index_sha256","conflict_index_sha256","row_count","partition_count","uncompressed_bytes"}
        hash_fields={"file_sha256","logical_sha256","metadata_sha256","chunk_index_sha256","conflict_index_sha256"}
        if self._corporate is not None:
            fields.add("corporate_directory_sha256");hash_fields.add("corporate_directory_sha256")
        if "static_window_contract" in self.manifest:
            fields.add("static_window_contract_sha256");hash_fields.add("static_window_contract_sha256")
        if (not isinstance(proof,dict) or set(proof)!=fields or proof.get("schema_version")!=VALIDATION_CONTRACT
                or proof.get("method") not in {"stream_validated_writer","full_readback"} or proof.get("format")!=self.manifest["format"]
                or any(not SHA.fullmatch(str(proof.get(key))) for key in hash_fields)
                or any(type(proof.get(key)) is not int or proof[key]<0 for key in ("row_count","partition_count","uncompressed_bytes"))
                or self._expected_file_sha!=proof["file_sha256"] or self._expected_identity!=proof["logical_sha256"]):
            _fail("v04_partition_registration_proof","已登记分区必须提供与文件及逻辑身份相符的完整核验证明。")
        proof_sha=hashlib.sha256(_raw(proof)).hexdigest()
        cache_key=(str(self.path),*self._fingerprint,self._expected_file_sha,self._expected_identity,VALIDATION_CONTRACT,"registered",proof_sha)
        with _VERIFIED_LOCK:
            cached=_VERIFIED_FILES.pop(cache_key,None)
            if cached is not None:
                _VERIFIED_FILES[cache_key]=cached
        if cached is not None:
            self._unchanged()
            self._verified=deepcopy(cached)
            self.statistics["verification_cache_hits"]+=1
            self._accept_static_writer_proof(proof)
            return deepcopy(self._verified)
        checksum=file_sha256(self.path)
        if checksum!=proof["file_sha256"]:
            _fail("v04_input_hash","已登记分区文件摘要变化，不能复用旧核验证明。")
        counts=list(self._query("SELECT COUNT(*),COALESCE(SUM(row_count),0),COALESCE(SUM(raw_bytes),0) FROM chunks"))[0]
        if counts!=(proof["partition_count"],proof["row_count"],proof["uncompressed_bytes"]):
            _fail("v04_partition_registration_proof","已登记分区的行数、块数或容量与核验证明不同。")
        actual=self._make_validation_proof(checksum,proof["method"])
        if actual!=proof:
            _fail("v04_partition_registration_proof","元数据或索引摘要与登记证明不同。")
        roots=self.manifest.get("validation_roots")
        expected_roots={"contract":VALIDATION_CONTRACT,**{k:proof[k] for k in
            ("metadata_sha256","chunk_index_sha256","conflict_index_sha256")},
            **({"corporate_directory_sha256":proof["corporate_directory_sha256"]} if self._corporate is not None else {})}
        if "static_window_contract" in self.manifest:
            expected_roots["static_window_contract_sha256"]=proof["static_window_contract_sha256"]
        if (proof["method"]=="stream_validated_writer" and roots!=expected_roots) or (roots is not None and roots!=expected_roots):
            _fail("v04_partition_registration_proof","流式写入原证与登记证明不符；旧文件须先完整读回核验。")
        self._unchanged()
        self._accept_static_writer_proof(proof)
        self._verified={"format":self.manifest["format"],"identity":self.identity,"file_sha256":checksum,
            "file_bytes":self._fingerprint[2],"row_count":self.row_count,"partition_count":counts[0],
            "verification_mode":"registered_file_and_index_proof_with_lazy_row_validation","validation_proof":deepcopy(proof)}
        with _VERIFIED_LOCK:
            _VERIFIED_FILES[cache_key]=deepcopy(self._verified)
            _VERIFIED_FILES.move_to_end(cache_key)
            while len(_VERIFIED_FILES)>MAX_VERIFIED_FILES:
                _VERIFIED_FILES.popitem(last=False)
        return deepcopy(self._verified)

    def _accept_static_writer_proof(self,proof):
        contract=self.manifest.get("static_window_contract",{})
        # Readback proofs predate this optimization and attest logical content.
        # A fresh full verify independently qualifies its own reader below.
        self._static_eligible=bool(proof.get("method")=="stream_validated_writer"
            and contract.get("eligible") is True
            and contract.get("algorithm_sha256")==self._projection_algorithm)

    def export_validation_proof(self):
        """Issue a readback attestation only after full logical validation."""
        return deepcopy(self.verify()["validation_proof"])

    def verify(self, *, force=False):
        self._unchanged()
        if force:
            self._cache.clear()
            self._cache_size = 0
            self._validated_chunks.clear()
            if self._corporate is not None:
                self._corporate.clear()
            self._clear_rolling();self._static_eligible=False
        if self._verified is not None and self._verified.get("verification_mode")=="full" and not force:
            return deepcopy(self._verified)
        cache_key = (str(self.path), *self._fingerprint, self._expected_file_sha, self._expected_identity,VALIDATION_CONTRACT,"full",self._projection_algorithm)
        if not force:
            with _VERIFIED_LOCK:
                cached = _VERIFIED_FILES.pop(cache_key, None)
                if cached is not None:
                    _VERIFIED_FILES[cache_key] = cached
            if cached is not None:
                self._unchanged()
                self._verified = deepcopy(cached)
                self.statistics["verification_cache_hits"] += 1
                self._static_eligible=bool(cached.get("static_projection_eligible"))
                return deepcopy(self._verified)
        sha=file_sha256(self.path)
        if self._expected_file_sha and sha!=self._expected_file_sha:
            _fail("v04_input_hash","分区资料文件摘要不一致，停止复算。")
        if list(self._query("PRAGMA quick_check")) != [("ok",)]:
            _fail("v04_partition_integrity","分区索引完整性检查失败。")
        counts=list(self._query("SELECT COUNT(*),COALESCE(SUM(row_count),0),COALESCE(SUM(raw_bytes),0) FROM chunks"))[0]
        if counts!=(self.manifest["partition_count"],self.row_count,self.manifest["uncompressed_bytes"]):
            _fail("v04_partition_count","分区行数、块数或容量与清单不一致。")
        sid,ending=None,None
        for row in self._query("SELECT security_id,first_date,last_date FROM chunks ORDER BY security_id,first_date,id"):
            if row[0]==sid and row[1]<=ending:
                _fail("v04_partition_overlap","同一证券的日期版本被拆到重叠分区，停止不等价读取。")
            sid,ending=row[0],row[2]
        if self._corporate is not None:
            self._corporate.verify()
        logical=_LogicalHash({k:v for k,v in self.data.items() if k not in {"bars","content_sha256"}})
        static_eligible=self.evidence in {"synthetic","latest_series"}
        previous,current_pair,pair_revisions=None,None,set()
        conflict_group,conflict_times,conflict_count=None,[],0
        def check_conflict():
            if len(conflict_times)<2:
                return 0
            day,sid,revision=conflict_group
            found=list(self._query("SELECT available_at FROM conflicts WHERE security_id=? AND date=? AND revision_time=?",(sid,day,revision)))
            if found!=[(sorted(conflict_times)[1],)]:
                _fail("v04_partition_conflict_index","可用版本冲突索引与完整原件不一致。")
            return 1
        for row in self.iter_bars(_original=True):
            # Each newly decoded block already validates every row and exact
            # canonical JSON; this pass checks cross-block/global invariants.
            key,pair=_key(row),(row["date"],row["security_id"])
            if previous is not None and key<previous:
                _fail("v04_partition_order","分区之间存在逆序版本。")
            if pair!=current_pair:
                current_pair,pair_revisions=pair,set()
            if row.get("revision","original") in pair_revisions:
                _fail("bar_identity","分区之间存在重复行情版本。")
            pair_revisions.add(row.get("revision","original"))
            static_eligible=static_eligible and len(pair_revisions)==1 and stable_projection_row(row,self.evidence,self.calendar[-1])
            group=(row["date"],row["security_id"],_revision_time(row).astimezone(timezone.utc).isoformat())
            if group!=conflict_group:
                conflict_count+=check_conflict()
                conflict_group,conflict_times=group,[]
            conflict_times=sorted([*conflict_times,_visibility_bound(row,self.evidence)])[:2]
            logical.append(_raw(row))
            previous=key
        conflict_count+=check_conflict()
        if conflict_count!=list(self._query("SELECT COUNT(*) FROM conflicts"))[0][0]:
            _fail("v04_partition_conflict_index","冲突索引含额外或缺失的版本记录。")
        if logical.count!=self.row_count or logical.finish()!=self.identity:
            _fail("v04_input_identity","分区原件的完整逻辑摘要不一致。")
        declared=self.manifest.get("static_window_contract",{})
        if declared.get("algorithm_sha256")==self._projection_algorithm and declared.get("eligible") is True and not static_eligible:
            _fail("v04_partition_static_contract", "完整原件不满足所声明的无修订、无未来展示变化条件。")
        self._static_eligible=bool(static_eligible)
        self._unchanged()
        self._verified={"format":self.manifest["format"],"identity":self.identity,"file_sha256":sha,
            "file_bytes":self._fingerprint[2],"row_count":self.row_count,"partition_count":counts[0],
            "static_projection_eligible":self._static_eligible,
            "verification_mode":"full","validation_proof":self._make_validation_proof(sha,"full_readback")}
        with _VERIFIED_LOCK:
            _VERIFIED_FILES[cache_key] = deepcopy(self._verified)
            _VERIFIED_FILES.move_to_end(cache_key)
            while len(_VERIFIED_FILES) > MAX_VERIFIED_FILES:
                _VERIFIED_FILES.popitem(last=False)
        return deepcopy(self._verified)


def open_partitioned(path,*,expected_sha256=None,expected_identity=None,verify=True):
    return PartitionedDataset(path,expected_sha256=expected_sha256,expected_identity=expected_identity,verify=verify)


def open_registered_partitioned(path,*,expected_sha256,expected_identity,validation_proof):
    if validation_proof is None or expected_sha256 is None or expected_identity is None:
        _fail("v04_partition_registration_proof","已登记读取不能省略可信登记证明和两项摘要。")
    return PartitionedDataset(path,expected_sha256=expected_sha256,expected_identity=expected_identity,
                              _registered_proof=validation_proof)
