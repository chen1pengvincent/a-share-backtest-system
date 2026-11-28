"""Read-only document graph with compact indexes and bounded decoded values.

The database remains authoritative. Indexes only select candidates; callers
still verify complete documents and all existing business invariants.
"""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from collections.abc import Mapping, Sequence
from bisect import bisect_left, bisect_right
import hashlib
import json

from .v04_plan_storage import decode_plan, load_plan, reject_misplaced_envelope
from .v04_account_storage import decode_account, load_account, PATHS as ACCOUNT_PATHS, COMPONENT_KIND


class DocumentGraph(Mapping):
    INDEX_FIELDS = ("account_id", "session_id", "session_sha256", "layer_index", "factor_version",
                    "sequence", "event_type", "date", "registration_id", "execute_date", "stage")

    def __init__(self, db, *, decode=json.loads, max_cache_bytes=4 * 1024**2, max_cache_entries=64):
        self.db, self.decode = db, decode
        self.max_cache_bytes, self.max_cache_entries = max_cache_bytes, max_cache_entries
        self.meta, self.by_kind, self.index = {}, defaultdict(list), defaultdict(list)
        self.cache, self.cache_bytes = OrderedDict(), 0
        self.read_count = 0
        self._account_indexes = {}
        self.history_index_builds = 0

    def register(self, identity, kind, value):
        if identity in self.meta:
            raise ValueError("duplicate_document_identity")
        reject_misplaced_envelope(kind, value)
        if kind == "v04_plan":
            value = decode_plan(value)
        else:
            value = decode_account(self.db, kind, value, identity)
        meta = {key: value[key] for key in self.INDEX_FIELDS if key in value}
        if kind == "v04_account_event":
            self._account_indexes.pop(value.get("account_id"), None)
            meta["latest_balance_date"] = value.get("state", {}).get("latest_balance_date")
            details = value.get("details", {})
            if value.get("event_type") == "opening_execution":
                meta["execute_date"] = details.get("execute_date")
            if value.get("event_type") == "corporate_event":
                event = details.get("event", {})
                for key in ("stage", "registration_id"):
                    meta[key] = event.get(key)
                meta["ex_date"] = event.get("action", {}).get("ex_date")
        self.meta[identity] = (kind, meta)
        self.by_kind[kind].append(identity)
        for key in self.INDEX_FIELDS:
            item = meta.get(key)
            if isinstance(item, (str, int)):
                self.index[kind, key, item].append(identity)

    def __len__(self):
        return len(self.meta)

    def __iter__(self):
        return iter(self.meta)

    def __getitem__(self, identity):
        if identity not in self.meta:
            raise KeyError(identity)
        if identity in self.cache:
            result, size = self.cache.pop(identity)
            self.cache[identity] = (result, size)
            return result
        row = self.db.execute("SELECT kind,payload,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
        if row is None or row[0] != self.meta[identity][0] or hashlib.sha256(row[1].encode()).hexdigest() != row[2]:
            raise ValueError("document_graph_source_changed")
        value = self.decode(row[1])
        if not isinstance(value, dict):
            raise ValueError("document_graph_payload")
        size = len(row[1].encode())
        reject_misplaced_envelope(row[0], value)
        if row[0] == "v04_plan":
            expanded = load_plan(row[1])
            if "_plan_storage" in value:
                size = value["expanded_bytes"]
            value = expanded
        else:
            expanded = load_account(self.db, row[0], row[1], identity)
            if row[0] in ACCOUNT_PATHS and "_account_storage" in value:
                size = value["_account_storage"]["expanded_bytes"]
            elif row[0] == COMPONENT_KIND:
                size = len(json.dumps(expanded, ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":"), allow_nan=False).encode())
            value = expanded
        self.read_count += 1
        result = (row[0], value)
        if size <= self.max_cache_bytes:
            while self.cache and (self.cache_bytes + size > self.max_cache_bytes or len(self.cache) >= self.max_cache_entries):
                _, (_, old_size) = self.cache.popitem(last=False)
                self.cache_bytes -= old_size
            self.cache[identity] = (result, size)
            self.cache_bytes += size
        return result

    def identities(self, kind, **equals):
        candidates = [self.by_kind.get(kind, ())]
        for key, value in equals.items():
            if key not in self.INDEX_FIELDS or not isinstance(value, (str, int)):
                raise ValueError("document_graph_index_field")
            candidates.append(self.index.get((kind, key, value), ()))
        smallest = min(candidates, key=len)
        return (identity for identity in smallest
                if all(self.meta[identity][1].get(key) == value for key, value in equals.items()))

    def select(self, kind, **equals):
        return (self[identity][1] for identity in self.identities(kind, **equals))

    def history(self, account_id, *, through_sequence=None):
        return AccountHistory(self, account_id, through_sequence=through_sequence)

    def _account_index(self, account_id):
        if account_id not in self._account_indexes:
            self._account_indexes[account_id] = _AccountIndex(self, account_id)
            self.history_index_builds += 1
        return self._account_indexes[account_id]


def _intersects(positions, start, stop):
    """Whether an ascending range/subset contains any ordinal in [start,stop)."""
    if not positions or start > positions[-1] or stop <= positions[0]:
        return False
    if isinstance(positions, range):
        first = positions.start + max(0, (start - positions.start + positions.step - 1) // positions.step) * positions.step
        return first < min(stop, positions.stop)
    offset = bisect_left(positions, start)
    return offset < len(positions) and positions[offset] < stop


class _DateIndex:
    """Sequence-ordered date minima; dates themselves need not be monotonic."""
    def __init__(self, dates):
        self.size = 1 << (max(1, len(dates)) - 1).bit_length()
        self.minimum = [None] * (2 * self.size)
        self.query_nodes = 0
        for position, value in enumerate(dates):
            if value is not None and not isinstance(value, str):
                raise ValueError("account_history_date")
            self.minimum[self.size + position] = value
        for node in range(self.size - 1, 0, -1):
            left, right = self.minimum[node * 2:node * 2 + 2]
            self.minimum[node] = right if left is None else left if right is None else min(left, right)

    def latest(self, positions, through_date):
        def visit(node, start, stop):
            self.query_nodes += 1
            earliest = self.minimum[node]
            if earliest is None or earliest > through_date or not _intersects(positions, start, stop):
                return None
            if stop - start == 1:
                return start
            middle = (start + stop) // 2
            found = visit(node * 2 + 1, middle, stop)
            return visit(node * 2, start, middle) if found is None else found
        return visit(1, 0, self.size) if positions else None

    def matching(self, positions, through_date):
        def visit(node, start, stop):
            self.query_nodes += 1
            earliest = self.minimum[node]
            if earliest is None or earliest > through_date or not _intersects(positions, start, stop):
                return
            if stop - start == 1:
                yield start
                return
            middle = (start + stop) // 2
            yield from visit(node * 2, start, middle)
            yield from visit(node * 2 + 1, middle, stop)
        if positions:
            yield from visit(1, 0, self.size)


class _AccountIndex:
    """One immutable ordinal/date index shared by an account's history views."""
    def __init__(self, graph, account_id):
        self.ids = tuple(sorted(graph.identities("v04_account_event", account_id=account_id),
                                key=lambda identity: graph.meta[identity][1]["sequence"]))
        self.sequences = tuple(graph.meta[identity][1]["sequence"] for identity in self.ids)
        self.positions = {identity: position for position, identity in enumerate(self.ids)}
        balances, economic, openings = [], [], defaultdict(list)
        for position, identity in enumerate(self.ids):
            meta = graph.meta[identity][1]
            balances.append(meta.get("latest_balance_date") or None)
            kind = meta.get("event_type")
            day = None
            if kind == "opening_execution":
                day = meta.get("execute_date")
                if not isinstance(day, str):
                    raise ValueError("account_history_opening_date")
                openings[day].append(position)
            elif kind == "corporate_event" and meta.get("stage") == "shares":
                day = meta.get("ex_date")
                if not isinstance(day, str):
                    raise ValueError("account_history_share_date")
            economic.append(day)
        self.balances, self.economic = _DateIndex(balances), _DateIndex(economic)
        self.openings = {day: tuple(values) for day, values in openings.items()}


class _IdentityView(Sequence):
    def __init__(self, index, positions):
        self.index, self.positions = index, positions

    def __len__(self):
        return len(self.positions)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return _IdentityView(self.index, self.positions[key])
        return self.index.ids[self.positions[key]]


class AccountHistory(Sequence):
    """An immutable prefix view, never a list of decoded account snapshots."""
    def __init__(self, graph, account_id, *, through_sequence=None, identities=None):
        self.graph, self.account_id = graph, account_id
        self._index = graph._account_index(account_id)
        end = len(self._index.ids) if through_sequence is None else bisect_right(self._index.sequences, through_sequence)
        self._positions = range(end) if identities is None else tuple(sorted(
            self._index.positions[identity] for identity in identities if self._index.positions[identity] < end))
        self.ids = _IdentityView(self._index, self._positions)

    @classmethod
    def _view(cls, original, positions):
        result = object.__new__(cls)
        result.graph, result.account_id, result._index = original.graph, original.account_id, original._index
        # Historical slices have always returned sequence order, including a
        # reversed selector. Keep that behavior without sorting/copying a range.
        if positions and positions[0] > positions[-1]:
            positions = positions[::-1]
        result._positions = positions
        result.ids = _IdentityView(result._index, positions)
        return result

    def __len__(self):
        return len(self.ids)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return self._view(self, self._positions[key])
        return self.graph[self.ids[key]][1]

    def registration_context(self, account_id, record_date):
        if account_id != self.account_id or not self.ids:
            raise ValueError("account_history_registration_scope")
        selected = self._index.balances.latest(self._positions[1:], record_date)
        if selected is None:
            selected = self._positions[0]
        relevant = self._index.economic.matching(self._positions, record_date)
        return {"selected": self.graph[self._index.ids[selected]][1], "genesis": self[0], "tip": self[-1],
                "economic_events": (self.graph[self._index.ids[position]][1] for position in relevant)}

    def tax_fills(self, day):
        return [fill for position in self._index.openings.get(day, ()) if _intersects(self._positions, position, position + 1)
                for fill in self.graph[self._index.ids[position]][1]["details"]["fills"]]
