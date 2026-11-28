"""Account adapter for a verified SnapshotReader; no full-market row graph."""
from __future__ import annotations

from array import array
import bisect
from contextlib import contextmanager
import sqlite3

from .contracts import ResearchBlocked, integer
from .engine import Snapshot, cutoff_us
from .market_view import MarketScan
from .conversion_claim import MarketReferenceAudit


class StreamingSnapshot(Snapshot):
    def __init__(self, reader):
        reader.verify()
        metadata = reader.metadata
        super().__init__({**metadata, "bars": [], "benchmark": list(reader.iter_rows("benchmark"))}, _defer_conversion_references=True)
        self.reader = reader
        self.input_hash = reader.input_hash
        self._active_scan = None
        self._validated_days = set()
        self._history_ordinals = {sid: array("I") for sid in self.securities}
        self._history_publications = {sid: array("q") for sid in self.securities}
        self._row_counts = [0] * len(self.calendar)
        self.memory_statistics = {"mode": "streaming", "peak_day_rows": 0, "peak_history_rows": 0,
                                  "peak_pending_rows": 0, "pending_spilled": False, "compact_index_bytes": 0}
        previous = None
        references = MarketReferenceAudit(self.actions, self.calendar[-1])
        # Validate every row once, including rows outside the requested run.
        # Only two fixed-width integers per non-null close are retained.
        for source in reader.iter_rows("bars"):
            row = self.normalize_bar(source)
            references.observe(row)
            sid, day = row["security_id"], row["date"]
            key = day, sid
            if previous is not None and key <= previous:
                raise ResearchBlocked("bars", "行情存在重复或逆序行。")
            previous = key
            ordinal = self.index[day]
            self._row_counts[ordinal] += 1
            if row.get("close") is not None:
                self._history_ordinals[sid].append(ordinal)
                self._history_publications[sid].append(row["_published_us"])
        references.finish()
        self.memory_statistics["compact_index_bytes"] = sum(len(values) * values.itemsize for values in self._history_ordinals.values()) + sum(len(values) * values.itemsize for values in self._history_publications.values())
        differences = [0] * (len(self.calendar) + 1)
        for intervals in self.listing_intervals.values():
            for interval in intervals:
                start = bisect.bisect_left(self.calendar, interval['start'])
                end = bisect.bisect_left(self.calendar, interval['end']) if interval['end'] else len(self.calendar)
                differences[start] += 1
                differences[end] -= 1
        active, self._expected_counts = 0, []
        for difference in differences[:-1]:
            active += difference
            self._expected_counts.append(active)

    cutoff_us = staticmethod(cutoff_us)

    def validate_days(self, days):
        self.reader.verify()
        requested = set(days) - self._validated_days
        if not requested:
            return
        for day in requested:
            if day not in self.index:
                raise ResearchBlocked("calendar", "所请求日期不属于快照交易日历。")
            ordinal = self.index[day]
            if self._row_counts[ordinal] != self._expected_counts[ordinal]:
                raise ResearchBlocked("missing_bar", f"{day} 存在缺失行情，不能视为停牌或删除对应证券。")
        for source in self.reader.iter_rows("bars", start=min(requested), end=max(requested)):
            if source["date"] in requested:
                self.validate_rule_row(self.normalize_bar(source))
        self._validated_days.update(requested)

    def warmup_start(self, first_day, securities, window, decision_time):
        if window is None:
            return self.calendar[0]
        window = integer(window, "history window", 1)
        first, cutoff = self.index[first_day], cutoff_us(first_day, decision_time)
        earliest = first
        for sid in securities:
            if sid not in self.securities:
                raise ResearchBlocked("unknown_security", "预登记历史窗口包含未知证券。")
            ordinals, publications = self._history_ordinals[sid], self._history_publications[sid]
            end = bisect.bisect_right(ordinals, first)
            if not end:
                continue
            found, position = 0, end - 1
            while position >= 0 and found < window:
                if publications[position] <= cutoff:
                    found += 1
                    earliest = min(earliest, ordinals[position])
                position -= 1
            if found < window:
                # Earlier delayed publications may become useful later. If N
                # already-published later rows exist, older rows can never enter
                # the most recent N, so the bounded start remains exact.
                earliest = min(earliest, ordinals[0])
        return self.calendar[earliest]

    def history_count(self, sid, day, count, decision_time="21:30"):
        ordinal, cutoff = self.index[day], cutoff_us(day, decision_time)
        dates, publications = self._history_ordinals[sid], self._history_publications[sid]
        found = 0
        for index in range(bisect.bisect_right(dates, ordinal) - 1, -1, -1):
            if publications[index] <= cutoff:
                found += 1
                if count is not None and found >= count:
                    break
        return found

    @contextmanager
    def scan(self, days, securities, window, decision_time):
        if self._active_scan is not None:
            raise ResearchBlocked("nested_history_scan", "不能在同一快照视图上嵌套更换历史扫描。")
        if not days or list(days) != sorted(set(days)):
            raise ResearchBlocked("calendar", "扫描日期必须非空、递增且不重复。")
        if window is not None:
            integer(window, "history window", 1)
        scan, iterator = None, None
        try:
            scan = MarketScan(self, days, securities, window, decision_time)
            self._active_scan = scan
            iterator = iter(scan)
            yield iterator
        except (OSError, sqlite3.Error):
            raise ResearchBlocked("history_storage", "历史窗口的本地临时存储失败；不能减少股票或日期后继续。") from None
        finally:
            try:
                if iterator is not None:
                    iterator.close()
            finally:
                self._active_scan = None
                if scan is not None:
                    scan.close()

    def history_at(self, sid, day, count, decision_time="21:30"):
        if self._active_scan is not None:
            return self._active_scan.history(sid, day, count, decision_time)
        # Convenience for a single explicit query. Bulk callers use scan once.
        with self.scan([day], {sid}, count, decision_time) as days:
            next(days)
            return tuple(self._active_scan.history(sid, day, count, decision_time))
