"""Content-addressed research detail shards with bounded write/read memory."""
from __future__ import annotations

from . import _filelock as fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import uuid

from .store import canonical, digest

FORMAT = "lqw-research-details-v1"
COMPRESSED_FORMAT = "lqw-research-details-v2"
MAX_ROW_BYTES = 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
TABLE = re.compile(r"[a-z][a-z_]{0,47}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")


class DetailError(ValueError):
    pass


def _hash(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def _directory(path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise DetailError("研究明细路径不允许符号链接。")
    return path


def _open_regular(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise DetailError("研究明细不是普通文件。")
        return os.fdopen(fd, "rb")
    except OSError:
        raise DetailError("研究明细文件无法安全打开。") from None


def _rows(path, expected=None):
    hasher, size, count = hashlib.sha256(), 0, 0
    compressed = bool(expected and expected.get("codec") == "gzip")
    if compressed and _hash(path) != expected["sha256"]:
        raise DetailError("压缩研究明细指纹不一致。")
    with _open_regular(path) as raw_source:
        source = gzip.GzipFile(fileobj=raw_source, mode="rb") if compressed else raw_source
        while True:
            try:
                line = source.readline(MAX_ROW_BYTES + 1)
            except (OSError, EOFError):
                raise DetailError("压缩研究明细损坏或不完整。") from None
            if not line:
                break
            if len(line) > MAX_ROW_BYTES or not line.endswith(b"\n"):
                raise DetailError("研究明细行超过上限或未完整写入。")
            hasher.update(line)
            size += len(line)
            count += 1
            if expected and (size > expected.get("uncompressed_bytes", expected["bytes"]) or count > expected["rows"]):
                raise DetailError("研究明细实际体积或行数超过清单。")
            try:
                value = json.loads(line)
                if not isinstance(value, dict) or (canonical(value) + "\n").encode() != line:
                    raise ValueError
            except (ValueError, UnicodeError):
                raise DetailError("研究明细行不是规范的对象。") from None
            yield value
        if compressed:
            source.close()
    if expected and (size != expected.get("uncompressed_bytes", expected["bytes"]) or count != expected["rows"] or hasher.hexdigest() != expected.get("uncompressed_sha256", expected["sha256"])):
        raise DetailError("实际读取的研究明细与指纹或行数不一致。")


class DetailSink:
    """Writes one row at a time; temporary names never enter stable identities."""
    def __init__(self, root, *, rows_per_file=50_000, bytes_per_file=16 * 1024 * 1024, owner_id=None, compressed=False):
        if type(rows_per_file) is not int or not 1 <= rows_per_file <= 50_000:
            raise DetailError("研究明细分片行数无效。")
        if type(bytes_per_file) is not int or not MAX_ROW_BYTES <= bytes_per_file <= 64 * 1024 * 1024:
            raise DetailError("研究明细分片体积无效。")
        self.root = _directory(Path(root).absolute())
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if owner_id is not None and (not isinstance(owner_id, str) or not re.fullmatch(r"task-[0-9a-f]{32}", owner_id)):
            raise DetailError("研究明细临时文件任务身份无效。")
        self.staging = self.root / (".staging-" + (owner_id + "-" if owner_id else "") + uuid.uuid4().hex)
        self.staging.mkdir(mode=0o700)
        self.rows_per_file, self.bytes_per_file = rows_per_file, bytes_per_file
        self.compressed = bool(compressed)
        self.tables, self.active = {}, {}
        self.result = None

    def append(self, table, row):
        if self.result is not None:
            raise DetailError("已发布的研究明细不可追加。")
        if not isinstance(table, str) or not TABLE.fullmatch(table) or not isinstance(row, dict):
            raise DetailError("研究明细表名或内容无效。")
        raw = (canonical(row) + "\n").encode()
        if len(raw) > MAX_ROW_BYTES:
            raise DetailError("单行研究明细超过上限。")
        info = self.tables.setdefault(table, {"rows": 0, "files": []})
        if len(self.tables) > 32:
            raise DetailError("研究明细表数量超过上限。")
        current = self.active.get(table)
        if current and (current["rows"] >= self.rows_per_file or current["bytes"] + len(raw) > self.bytes_per_file):
            self._seal(table)
            current = None
        if current is None:
            name = f"{table}-{len(info['files']):06d}.jsonl" + (".gz" if self.compressed else "")
            raw_stream = (self.staging / name).open("xb")
            stream = gzip.GzipFile(filename="", mode="wb", fileobj=raw_stream, mtime=0) if self.compressed else raw_stream
            current = {"path": name, "stream": stream, "raw_stream": raw_stream,
                       "hash": hashlib.sha256(), "rows": 0, "bytes": 0}
            self.active[table] = current
        current["stream"].write(raw)
        current["hash"].update(raw)
        current["rows"] += 1
        current["bytes"] += len(raw)
        info["rows"] += 1

    def _seal(self, table):
        current = self.active.pop(table, None)
        if current is None:
            return
        current["stream"].flush()
        if self.compressed:
            current["stream"].close()
        current["raw_stream"].flush()
        os.fsync(current["raw_stream"].fileno())
        current["raw_stream"].close()
        (self.staging / current["path"]).chmod(0o444)
        item = {key: current[key] for key in ("path", "bytes", "rows")} | {"sha256": current["hash"].hexdigest()}
        if self.compressed:
            path = self.staging / current["path"]
            item.update(codec="gzip", uncompressed_bytes=current["bytes"], uncompressed_sha256=current["hash"].hexdigest(),
                        bytes=path.stat().st_size, sha256=_hash(path))
        self.tables[table]["files"].append(item)

    def iter_rows(self, table):
        if self.result is not None:
            yield from DetailReader(self.root, self.result["detail_id"]).iter_rows(table)
            return
        info = self.tables.get(table)
        if not info:
            return
        if self.compressed:
            self._seal(table)
        for item in info["files"]:
            path = self.staging / item["path"]
            yield from _rows(path, item)
        current = self.active.get(table)
        if current:
            current["stream"].flush()
            expected = {"rows": current["rows"], "bytes": current["bytes"], "sha256": current["hash"].hexdigest()}
            yield from _rows(self.staging / current["path"], expected)

    def finish(self):
        if self.result is not None:
            return json.loads(canonical(self.result))
        for table in list(self.active):
            self._seal(table)
        manifest = {"format": COMPRESSED_FORMAT if self.compressed else FORMAT, "tables": self.tables}
        raw = canonical(manifest).encode()
        if len(raw) > MAX_MANIFEST_BYTES:
            raise DetailError("研究明细清单超过上限。")
        identity = digest(manifest)
        manifest_path = self.staging / "manifest.json"
        with manifest_path.open("xb") as destination:
            destination.write(raw)
            destination.flush()
            os.fsync(destination.fileno())
        manifest_path.chmod(0o444)
        fd = os.open(self.root / ".publish.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            target = self.root / identity
            if target.exists() or target.is_symlink():
                DetailReader(self.root, "detail-" + identity).verify()
                shutil.rmtree(self.staging)
            else:
                self.staging.rename(target)
            self.result = {"detail_id": "detail-" + identity, "manifest_id": identity, "tables": self.tables}
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        return json.loads(canonical(self.result))

    def abort(self):
        for value in self.active.values():
            value["stream"].close()
            value["raw_stream"].close()
        self.active.clear()
        if self.result is None and self.staging.exists():
            shutil.rmtree(self.staging)


class DetailReader:
    def __init__(self, root, detail_id):
        if not isinstance(detail_id, str) or not detail_id.startswith("detail-") or not SHA.fullmatch(detail_id[7:]):
            raise DetailError("研究明细身份无效。")
        self.identity, self.manifest_id = detail_id, detail_id[7:]
        self.directory = _directory(Path(root).absolute() / self.manifest_id)
        path = self.directory / "manifest.json"
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
            raise DetailError("研究明细缺少有效清单。")
        with _open_regular(path) as source:
            raw = source.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise DetailError("研究明细清单超过上限。")
        try:
            self.manifest = json.loads(raw)
            if canonical(self.manifest).encode() != raw or digest(self.manifest) != self.manifest_id:
                raise ValueError
        except (ValueError, UnicodeError):
            raise DetailError("研究明细清单指纹不一致。") from None
        value = self.manifest
        if not isinstance(value, dict) or set(value) != {"format", "tables"} or value["format"] not in {FORMAT, COMPRESSED_FORMAT} or not isinstance(value["tables"], dict) or len(value["tables"]) > 32:
            raise DetailError("研究明细清单格式无效。")
        self.tables = value["tables"]
        names = {"manifest.json"}
        for table, info in self.tables.items():
            if not TABLE.fullmatch(table) or not isinstance(info, dict) or set(info) != {"rows", "files"} or type(info["rows"]) is not int or info["rows"] < 1 or not isinstance(info["files"], list) or not info["files"]:
                raise DetailError("研究明细表格式无效。")
            rows = 0
            for index, item in enumerate(info["files"]):
                compressed = value["format"] == COMPRESSED_FORMAT
                keys = {"path", "sha256", "bytes", "rows"} | ({"codec", "uncompressed_bytes", "uncompressed_sha256"} if compressed else set())
                expected_name = f"{table}-{index:06d}.jsonl" + (".gz" if compressed else "")
                if not isinstance(item, dict) or set(item) != keys or item["path"] != expected_name or not isinstance(item["sha256"], str) or not SHA.fullmatch(item["sha256"]) or type(item["bytes"]) is not int or not 1 <= item["bytes"] <= 65 * 1024 * 1024 or type(item["rows"]) is not int or not 1 <= item["rows"] <= 50_000:
                    raise DetailError("研究明细分片格式无效。")
                if compressed and (item["codec"] != "gzip" or type(item["uncompressed_bytes"]) is not int or not 1 <= item["uncompressed_bytes"] <= 64 * 1024 * 1024 or not isinstance(item["uncompressed_sha256"], str) or not SHA.fullmatch(item["uncompressed_sha256"])):
                    raise DetailError("压缩研究明细展开边界无效。")
                file = self.directory / item["path"]
                if file.is_symlink() or not file.is_file() or file.stat().st_size != item["bytes"]:
                    raise DetailError("研究明细分片缺失或体积变化。")
                names.add(item["path"])
                rows += item["rows"]
            if rows != info["rows"]:
                raise DetailError("研究明细行数不闭合。")
        if {p.name for p in self.directory.iterdir()} != names:
            raise DetailError("研究明细目录存在未登记文件。")

    @property
    def refs(self):
        return {"detail_id": self.identity, "manifest_id": self.manifest_id, "tables": self.tables}

    def iter_rows(self, table):
        for item in self.tables.get(table, {}).get("files", []):
            path = self.directory / item["path"]
            yield from _rows(path, item)

    def verify(self):
        for table in self.tables:
            for _ in self.iter_rows(table):
                pass
        return self.refs

    def page(self, table, offset=0, limit=100):
        if table not in self.tables:
            raise DetailError("所选研究明细表不存在。")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise DetailError("明细分页范围无效。")
        result, skipped = [], 0
        for item in self.tables[table]["files"]:
            path = self.directory / item["path"]
            if skipped + item["rows"] <= offset:
                for _ in _rows(path, item):
                    pass
                skipped += item["rows"]
                continue
            for index, value in enumerate(_rows(path, item)):
                if skipped + index >= offset and len(result) < limit:
                    result.append(value)
            skipped += item["rows"]
            if len(result) >= limit:
                break
        return {"detail_id": self.identity, "table": table, "offset": offset, "limit": limit,
                "total": self.tables[table]["rows"], "rows": result}
