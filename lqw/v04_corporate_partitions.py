"""Bounded company-original storage; indexes never select an event revision."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from copy import deepcopy
import hashlib
import heapq
import json
import re
import zlib

from .contracts import ResearchBlocked, iso_date
from .store import canonical

COLLECTIONS = ("corporate_actions", "corporate_action_issues", "corporate_no_distributions")
MAX_ROW_BYTES = 4 * 1024**2
MAX_CHUNK_BYTES = 8 * 1024**2
BUFFER_BYTES = 16 * 1024**2
CACHE_BYTES = 32 * 1024**2
SHA = re.compile(r"[a-f0-9]{64}\Z")
SCHEMA = {
    ("table", "corporate_chunks"), ("table", "corporate_rows"),
    ("index", "corporate_by_security"), ("index", "corporate_by_event"),
}


def fail(message):
    raise ResearchBlocked("v04_corporate_partition", message)


def raw(value):
    try:
        return canonical(value).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        fail("公司原件必须是有限、可编码的规范JSON。")


def hash_row(hasher, value):
    hasher.update(raw(list(value))); hasher.update(b"\n")


def record_fields(row):
    if not isinstance(row, dict):
        fail("公司原件必须保留完整对象。")
    fields = []
    for key in ("security_id", "event_id", "revision_id"):
        value = row.get(key)
        if value is not None and (not isinstance(value, str) or not value):
            fail("公司原件索引身份无效。")
        fields.append(value)
    dates = row.get("dates")
    date = row.get("record_date") or (dates.get("record_date") if isinstance(dates, dict) else None)
    if isinstance(date, str) and len(date) == 8 and date.isdigit():
        date = date[:4] + "-" + date[4:6] + "-" + date[6:]
    try:
        date = iso_date(date)
    except (ResearchBlocked, TypeError, ValueError):
        date = None
    return (*fields, date)


class CorporateSequence(Sequence):
    """Read-only, detached rows. Ordinary json.dumps deliberately rejects it."""
    def __init__(self, directory, collection):
        self.directory, self.collection = directory, collection

    def __len__(self):
        return self.directory.descriptors[self.collection]["row_count"]

    def __iter__(self):
        yield from self.directory.iter_rows(self.collection)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if type(index) is not int:
            raise TypeError(index)
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        return next(self.directory.iter_rows(self.collection, ordinal=index))

    def __deepcopy__(self, memo):
        # The view is immutable; every delivered object is copied separately.
        return self

    def __eq__(self, other):
        if not isinstance(other, Sequence) or isinstance(other, (str, bytes)):
            return False
        return len(self) == len(other) and all(a == b for a, b in zip(self, other))


def write_directory(db, metadata, *, cancelled=None):
    db.executescript("""
        CREATE TABLE corporate_chunks (
            id INTEGER PRIMARY KEY, collection TEXT NOT NULL, security_id TEXT,
            row_count INTEGER NOT NULL, raw_bytes INTEGER NOT NULL,
            sha256 TEXT NOT NULL, payload BLOB NOT NULL);
        CREATE TABLE corporate_rows (
            collection TEXT NOT NULL, ordinal INTEGER NOT NULL, chunk_id INTEGER NOT NULL,
            position INTEGER NOT NULL, security_id TEXT, event_id TEXT, revision_id TEXT, record_date TEXT,
            PRIMARY KEY(collection,ordinal), UNIQUE(chunk_id,position)) WITHOUT ROWID;
        CREATE INDEX corporate_by_security ON corporate_rows(collection,security_id,record_date,ordinal);
        CREATE INDEX corporate_by_event ON corporate_rows(collection,event_id,ordinal);
    """)
    descriptors, chunk_id = {}, 0
    for collection in COLLECTIONS:
        if collection not in metadata:
            continue
        source = metadata[collection]
        if not isinstance(source, (list, tuple, CorporateSequence)):
            fail("公司原件目录须为完整顺序集合。")
        arrays, buffers, buffered = hashlib.sha256(b"["), OrderedDict(), 0
        row_count = chunk_count = byte_count = 0
        def flush(sid):
            nonlocal chunk_id, chunk_count, byte_count, buffered
            entries, cost = buffers.pop(sid)
            data = b"[" + b",".join(entry[1] for entry in entries) + b"]"
            if len(data) > MAX_CHUNK_BYTES:
                fail("公司原件块超过容量边界；不能截去来源或修订。")
            db.execute("INSERT INTO corporate_chunks VALUES(?,?,?,?,?,?,?)", (
                chunk_id, collection, sid, len(entries), len(data), hashlib.sha256(data).hexdigest(), zlib.compress(data, 3)))
            for position, (ordinal, _, fields) in enumerate(entries):
                db.execute("INSERT INTO corporate_rows VALUES(?,?,?,?,?,?,?,?)", (
                    collection, ordinal, chunk_id, position, *fields))
            chunk_id += 1; chunk_count += 1; byte_count += len(data); buffered -= cost
        for ordinal, row in enumerate(source):
            if cancelled and cancelled():
                raise ResearchBlocked("cancelled", "公司原件写入已取消；未登记不完整输入。")
            encoded, fields = raw(row), record_fields(row)
            if len(encoded) > MAX_ROW_BYTES:
                fail("单份完整公司原件超过4MiB；不能截断。")
            if ordinal:
                arrays.update(b",")
            arrays.update(encoded); row_count += 1
            sid = fields[0]
            if sid in buffers and buffers[sid][1] + len(encoded) + 3 > MAX_CHUNK_BYTES:
                flush(sid)
            entries, cost = buffers.setdefault(sid, ([], 0))
            entries.append((ordinal, encoded, fields))
            buffers[sid] = (entries, cost + len(encoded) + 1)
            buffered += len(encoded) + 1
            while buffered > BUFFER_BYTES:
                flush(next(iter(buffers)))
        for sid in list(buffers):
            flush(sid)
        arrays.update(b"]")
        chunk_hash, row_hash = hashlib.sha256(), hashlib.sha256()
        for row in db.execute("SELECT id,collection,security_id,row_count,raw_bytes,sha256 FROM corporate_chunks WHERE collection=? ORDER BY id", (collection,)):
            hash_row(chunk_hash, row)
        for row in db.execute("SELECT * FROM corporate_rows WHERE collection=? ORDER BY ordinal", (collection,)):
            hash_row(row_hash, row)
        descriptors[collection] = {"row_count": row_count, "chunk_count": chunk_count, "raw_bytes": byte_count,
            "array_sha256": arrays.hexdigest(), "chunk_index_sha256": chunk_hash.hexdigest(), "row_index_sha256": row_hash.hexdigest()}
    return descriptors


class CorporateDirectory:
    def __init__(self, dataset, descriptors):
        self.dataset = dataset
        if not isinstance(descriptors, dict) or set(descriptors) - set(COLLECTIONS):
            fail("公司原件目录清单无效。")
        self.descriptors = deepcopy(descriptors)
        for descriptor in descriptors.values():
            if (not isinstance(descriptor, dict) or set(descriptor) != {"row_count", "chunk_count", "raw_bytes", "array_sha256", "chunk_index_sha256", "row_index_sha256"}
                    or any(type(descriptor.get(k)) is not int or descriptor[k] < 0 for k in ("row_count", "chunk_count", "raw_bytes"))
                    or any(not SHA.fullmatch(str(descriptor.get(k))) for k in ("array_sha256", "chunk_index_sha256", "row_index_sha256"))):
                fail("公司原件目录计数或摘要无效。")
        self.cache, self.cache_size = OrderedDict(), 0

    def clear(self):
        self.cache.clear(); self.cache_size = 0

    def _chunk(self, chunk_id):
        self.dataset._unchanged()
        cached = self.cache.pop(chunk_id, None)
        if cached is not None:
            self.cache[chunk_id] = cached
            return cached[0]
        records = list(self.dataset._query("SELECT * FROM corporate_chunks WHERE id=?", (chunk_id,)))
        if len(records) != 1:
            fail("公司原件分块缺失。")
        _, collection, sid, count, size, sha, payload = records[0]
        if (collection not in self.descriptors or type(count) is not int or count < 1
                or type(size) is not int or not 2 <= size <= MAX_CHUNK_BYTES or not SHA.fullmatch(str(sha))
                or not isinstance(payload, bytes) or len(payload) > MAX_CHUNK_BYTES + 65536):
            fail("公司原件分块身份或容量无效。")
        try:
            decoder = zlib.decompressobj(); decoded = decoder.decompress(payload, size + 1)
            if len(decoded) != size or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail or hashlib.sha256(decoded).hexdigest() != sha:
                raise ValueError
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError
                    result[key] = value
                return result
            rows = json.loads(decoded, object_pairs_hook=unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if not isinstance(rows, list) or len(rows) != count or raw(rows) != decoded:
                raise ValueError
        except (ValueError, TypeError, UnicodeError, RecursionError, zlib.error):
            fail("公司原件压缩块不完整、超限或摘要不一致。")
        indexes = list(self.dataset._query("SELECT * FROM corporate_rows WHERE chunk_id=? ORDER BY position", (chunk_id,)))
        if len(indexes) != count:
            fail("公司原件记录与分块索引数量不一致。")
        for position, (row, index) in enumerate(zip(rows, indexes)):
            if index[0] != collection or index[2] != chunk_id or index[3] != position or index[4:] != record_fields(row) or index[4] != sid:
                fail("公司原件的证券、事件、版本或日期与索引不一致。")
        cost = size * 4 + count * 512
        while self.cache and self.cache_size + cost > CACHE_BYTES:
            _, (_, old) = self.cache.popitem(last=False); self.cache_size -= old
        if cost <= CACHE_BYTES:
            self.cache[chunk_id] = (rows, cost); self.cache_size += cost
        stats = self.dataset.statistics
        stats["corporate_chunk_reads"] = stats.get("corporate_chunk_reads", 0) + 1
        stats["corporate_decoded_rows"] = stats.get("corporate_decoded_rows", 0) + count
        stats["corporate_decoded_bytes"] = stats.get("corporate_decoded_bytes", 0) + size
        return rows

    def iter_rows(self, collection, *, securities=None, event_ids=None, through_date=None, ordinal=None):
        if collection not in self.descriptors or securities == set() or event_ids == set():
            return
        params, where = [collection], ["collection=?"]
        if ordinal is not None:
            where.append("ordinal=?"); params.append(ordinal)
        if through_date is not None:
            where.append("(record_date IS NULL OR record_date<=?)"); params.append(through_date)
        # SQLite versions may allow only 999 parameters. Batch one selector;
        # intersect the other against the same retained original row indexes.
        selectors = event_ids if event_ids is not None else securities
        column = "event_id" if event_ids is not None else "security_id"
        queries = [None] if selectors is None else [sorted(selectors)[n:n+400] for n in range(0, len(selectors), 400)]
        def stream(selected):
            clause, values = list(where), list(params)
            if selected is not None:
                expression = column + " IN (" + ",".join("?" for _ in selected) + ")"
                if column == "security_id" and collection != "corporate_actions":
                    expression = "(" + expression + " OR security_id IS NULL)"
                clause.append(expression); values.extend(selected)
            for index in self.dataset._query("SELECT * FROM corporate_rows WHERE " + " AND ".join(clause) + " ORDER BY ordinal", values):
                if securities is not None and index[4] not in securities and not (collection != "corporate_actions" and index[4] is None):
                    continue
                yield index
        previous = None
        for index in heapq.merge(*(stream(selected) for selected in queries), key=lambda row: row[1]):
            if index[1] == previous:
                continue  # a global issue can match multiple selector batches
            previous = index[1]
            yield deepcopy(self._chunk(index[2])[index[3]])

    def verify_indexes(self):
        declared = set(self.descriptors)
        found = {r[0] for r in self.dataset._query("SELECT DISTINCT collection FROM corporate_chunks UNION SELECT DISTINCT collection FROM corporate_rows")}
        if found - declared:
            fail("公司原件索引包含未登记集合。")
        for collection, expected in self.descriptors.items():
            chunks, rows = hashlib.sha256(), hashlib.sha256()
            chunk_count = row_count = byte_count = 0
            for record in self.dataset._query("SELECT id,collection,security_id,row_count,raw_bytes,sha256 FROM corporate_chunks WHERE collection=? ORDER BY id", (collection,)):
                hash_row(chunks, record); chunk_count += 1; row_count += record[3]; byte_count += record[4]
            observed_rows = 0
            for ordinal, record in enumerate(self.dataset._query("SELECT * FROM corporate_rows WHERE collection=? ORDER BY ordinal", (collection,))):
                if record[1] != ordinal:
                    fail("公司原件索引存在跳号或不完整顺序。")
                hash_row(rows, record); observed_rows += 1
            if ((chunk_count, row_count, byte_count, observed_rows) != (expected["chunk_count"], expected["row_count"], expected["raw_bytes"], expected["row_count"])
                    or chunks.hexdigest() != expected["chunk_index_sha256"] or rows.hexdigest() != expected["row_index_sha256"]):
                fail("公司原件索引或完整数量与登记清单不同。")
        return hashlib.sha256(raw(self.descriptors)).hexdigest()

    def verify(self):
        self.verify_indexes()
        # Visit every payload, including an otherwise unreferenced orphan block.
        for row in self.dataset._query("SELECT id FROM corporate_chunks ORDER BY id"):
            self._chunk(row[0])
        for collection, expected in self.descriptors.items():
            result = hashlib.sha256(b"[")
            for n, row in enumerate(self.iter_rows(collection)):
                if n:
                    result.update(b",")
                result.update(raw(row))
            result.update(b"]")
            if result.hexdigest() != expected["array_sha256"]:
                fail("公司原件完整顺序摘要不一致。")
