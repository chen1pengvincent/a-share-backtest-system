"""Bounded-history cursor for an immutable, verified on-disk snapshot.

Ordinary finite-window strategies retain only needed published observations.
Long publication delays spill to a disposable local SQLite queue. Explicit
all-history Python strategies receive an immutable disk-backed sequence, not a
second in-memory copy of the market. Neither store is a research artifact.
"""
from __future__ import annotations

import bisect
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
import heapq
import json
import sqlite3
from tempfile import TemporaryDirectory
from types import MappingProxyType

from .contracts import ResearchBlocked

PUBLIC_FIELDS = ("date", "security_id", "open", "high", "low", "close", "volume")
PRICE_FIELDS = {"open", "high", "low", "close", "volume"}


def public_row(row):
    return MappingProxyType({key: row[key] for key in PUBLIC_FIELDS if key in row})


def _encode(row):
    return json.dumps({key: str(value) if isinstance(value, Decimal) else value for key, value in row.items()
                       if key in PUBLIC_FIELDS or key == "_published_us"}, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _decode(raw):
    row = json.loads(raw)
    for key in PRICE_FIELDS:
        if row.get(key) is not None:
            row[key] = Decimal(row[key])
    return row


class _ScratchDatabase:
    def __init__(self):
        self.directory = TemporaryDirectory(prefix="lqw-market-history-")
        try:
            self.connection = sqlite3.connect(self.directory.name + "/history.sqlite3")
            # Disposable work memory: never used as the durable workspace DB.
            self.connection.execute("PRAGMA journal_mode=OFF")
            self.connection.execute("PRAGMA synchronous=OFF")
            self.connection.execute("PRAGMA cache_size=-2048")
        except Exception:
            self.directory.cleanup()
            raise

    def close(self):
        try:
            self.connection.close()
        finally:
            self.directory.cleanup()


class PendingHistory:
    MAX_MEMORY_ROWS = 8192

    def __init__(self, statistics):
        self.heap, self.disk = [], None
        self.statistics = statistics

    def add(self, row):
        if self.disk is None and len(self.heap) < self.MAX_MEMORY_ROWS:
            heapq.heappush(self.heap, (row["_published_us"], row["date"], row["security_id"], row))
            self.statistics["peak_pending_rows"] = max(self.statistics.get("peak_pending_rows", 0), len(self.heap))
            return
        if self.disk is None:
            self.disk = _ScratchDatabase()
            self.disk.connection.execute("CREATE TABLE pending(known INTEGER,day TEXT,sid TEXT,payload TEXT)")
            self.disk.connection.execute("CREATE INDEX pending_known ON pending(known)")
            self.disk.connection.executemany("INSERT INTO pending VALUES(?,?,?,?)", ((known, day, sid, _encode(value)) for known, day, sid, value in self.heap))
            self.heap.clear()
            self.statistics["pending_spilled"] = True
        self.disk.connection.execute("INSERT INTO pending VALUES(?,?,?,?)", (row["_published_us"], row["date"], row["security_id"], _encode(row)))

    def ready(self, cutoff):
        if self.disk is None:
            while self.heap and self.heap[0][0] <= cutoff:
                yield heapq.heappop(self.heap)[3]
            return
        while True:
            records = self.disk.connection.execute("SELECT rowid,payload FROM pending WHERE known<=? ORDER BY known,day,sid LIMIT 2048", (cutoff,)).fetchall()
            if not records:
                return
            self.disk.connection.executemany("DELETE FROM pending WHERE rowid=?", ((row[0],) for row in records))
            for _, payload in records:
                yield _decode(payload)

    def close(self):
        if self.disk is not None:
            self.disk.close()
            self.disk = None
        self.heap.clear()


class AllHistory:
    def __init__(self):
        self.disk = _ScratchDatabase()
        try:
            self.disk.connection.execute("CREATE TABLE history(sid TEXT,day TEXT,known INTEGER,payload TEXT,PRIMARY KEY(sid,day))")
        except Exception:
            self.disk.close()
            raise

    def add(self, row):
        self.disk.connection.execute("INSERT INTO history VALUES(?,?,?,?)", (row["security_id"], row["date"], row["_published_us"], _encode(row)))

    def at(self, sid, day, cutoff):
        return HistorySequence(self.disk.connection, sid, day, cutoff)

    def close(self):
        self.disk.close()


@dataclass(frozen=True, slots=True)
class HistorySequence(Sequence):
    """An immutable as-of sequence; later publications cannot mutate old views."""
    __connection: object = field(repr=False)
    __sid: str
    __day: str
    __cutoff: int

    def _where(self):
        return (self.__sid, self.__day, self.__cutoff)

    def __len__(self):
        return self.__connection.execute("SELECT COUNT(*) FROM history WHERE sid=? AND day<=? AND known<=?", self._where()).fetchone()[0]

    def __getitem__(self, item):
        if isinstance(item, slice):
            start, stop, step = item.indices(len(self))
            if step != 1:
                return tuple(self)[item]
            if stop <= start:
                return ()
            rows = self.__connection.execute("SELECT payload FROM history WHERE sid=? AND day<=? AND known<=? ORDER BY day LIMIT ? OFFSET ?", (*self._where(), stop - start, start))
            return tuple(public_row(_decode(row[0])) for row in rows)
        if not isinstance(item, int):
            raise TypeError("history indices must be integers or slices")
        size = len(self)
        index = item + size if item < 0 else item
        if index < 0 or index >= size:
            raise IndexError("history index out of range")
        row = self.__connection.execute("SELECT payload FROM history WHERE sid=? AND day<=? AND known<=? ORDER BY day LIMIT 1 OFFSET ?", (*self._where(), index)).fetchone()
        return public_row(_decode(row[0]))

    def __iter__(self):
        cursor = self.__connection.execute("SELECT payload FROM history WHERE sid=? AND day<=? AND known<=? ORDER BY day", self._where())
        while True:
            rows = cursor.fetchmany(256)
            if not rows:
                return
            for row in rows:
                yield public_row(_decode(row[0]))


class MarketScan:
    def __init__(self, view, days, securities, window, decision_time):
        self.view, self.days, self.securities, self.window, self.decision_time = view, days, set(securities), window, decision_time
        self.buffers = {sid: [] for sid in self.securities}
        self.pending = PendingHistory(view.memory_statistics)
        self.all_history = AllHistory() if window is None else None
        self.current_day, self.cutoff = None, None
        self.total_buffered = 0

    def _append(self, row):
        sid = row["security_id"]
        buffer = self.buffers[sid]
        before = len(buffer)
        bisect.insort(buffer, public_row(row), key=lambda item: item["date"])
        if len(buffer) > self.window:
            del buffer[0]
        self.total_buffered += len(buffer) - before
        stats = self.view.memory_statistics
        stats["peak_history_rows"] = max(stats.get("peak_history_rows", 0), self.total_buffered)

    def __iter__(self):
        start = self.view.warmup_start(self.days[0], self.securities, self.window, self.decision_time)
        iterator = iter(self.view.reader.iter_rows("bars", start=start, end=self.days[-1]))
        pending = next(iterator, None)
        wanted = set(self.days)
        first, last = self.view.index[start], self.view.index[self.days[-1]]
        try:
            for day in self.view.calendar[first:last + 1]:
                self.current_day = day
                self.cutoff = self.view.cutoff_us(day, self.decision_time)
                daily = {}
                while pending is not None and pending["date"] == day:
                    row = self.view.normalize_bar(pending)
                    sid = row["security_id"]
                    daily[day, sid] = row
                    if sid in self.securities and row.get("close") is not None:
                        if self.all_history is not None:
                            self.all_history.add(row)
                        elif row["_published_us"] <= self.cutoff:
                            self._append(row)
                        else:
                            self.pending.add(row)
                    pending = next(iterator, None)
                if pending is not None and pending["date"] < day:
                    raise ResearchBlocked("bars", "快照行情日期顺序不能复核。")
                if self.all_history is None:
                    for row in self.pending.ready(self.cutoff):
                        self._append(row)
                self.view.bars = daily
                self.view.memory_statistics["peak_day_rows"] = max(self.view.memory_statistics.get("peak_day_rows", 0), len(daily))
                if day in wanted:
                    yield day
            if pending is not None:
                raise ResearchBlocked("bars", "快照包含不属于交易日历的行情。")
        finally:
            close = getattr(iterator, "close", None)
            if close is not None:
                close()

    def history(self, sid, day, count, decision_time):
        if day != self.current_day or decision_time != self.decision_time:
            raise ResearchBlocked("history_clock", "流式历史只能读取当前扫描日期及已登记时点。")
        if sid not in self.securities:
            raise ResearchBlocked("unknown_security", "历史请求超出本次预登记股票池。")
        if self.all_history is not None:
            sequence = self.all_history.at(sid, day, self.cutoff)
            return sequence if count is None else sequence[-count:]
        if count is None or count > self.window:
            raise ResearchBlocked("history_window", "请求的历史超过预登记有限窗口。")
        return tuple(self.buffers[sid][-count:])

    def close(self):
        try:
            self.pending.close()
        finally:
            if self.all_history is not None:
                self.all_history.close()
            self.view.bars = {}
            self.buffers.clear()
