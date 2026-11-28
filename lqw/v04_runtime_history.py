"""Bounded runtime account metadata; complete event documents remain authoritative.

Every new view checks the compact identity/kind/hash prefix. Only appended
payloads are hashed and indexed. An unchanged stored hash is not a claim that
all old payload bytes were reread: each actual event read checks those bytes
again through execution._read, against its previously verified binding.
"""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from collections.abc import Sequence
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import threading

from .contracts import ResearchBlocked, iso_date
from . import v04_execution as execution
from .v04_document_graph import _intersects

MAX_INDEX_ENTRIES = 250_000
MAX_INDEX_BYTES = 64 * 1024**2
MAX_SHARED_INDEXES = 8
MAX_SHARED_BYTES = 128 * 1024**2
_indexes = OrderedDict()
_lock = threading.RLock()


def _fail(reason):
    raise ResearchBlocked("v04_runtime_history_" + reason, "账户历史来源、序号或容量检查未通过，不能继续重建权益。")


def _file_identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino


@contextmanager
def _reader(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


class _DateTree:
    """Appendable sequence-ordered minima; business dates may move backwards."""
    def __init__(self):
        self.size, self.count = 1, 0
        self.minimum = [None, None]
        self.query_nodes = 0

    def clone(self):
        result = copy(self)
        result.minimum = self.minimum.copy()
        return result

    @staticmethod
    def _min(left, right):
        return right if left is None else left if right is None else min(left, right)

    def append(self, day):
        if self.count == self.size:
            old_size, old = self.size, self.minimum
            self.size *= 2
            self.minimum = [None] * (2 * self.size)
            self.minimum[self.size:self.size + old_size] = old[old_size:]
            for node in range(self.size - 1, 0, -1):
                self.minimum[node] = self._min(self.minimum[node * 2], self.minimum[node * 2 + 1])
        node = self.size + self.count
        self.minimum[node] = day
        self.count += 1
        while node > 1:
            node //= 2
            self.minimum[node] = self._min(self.minimum[node * 2], self.minimum[node * 2 + 1])

    def matching(self, positions, day, *, latest=False):
        def visit(node, start, stop):
            self.query_nodes += 1
            earliest = self.minimum[node]
            if earliest is None or earliest > day or not _intersects(positions, start, stop):
                return
            if stop - start == 1:
                yield start
                return
            middle = (start + stop) // 2
            children = ((node * 2, start, middle), (node * 2 + 1, middle, stop))
            for child in reversed(children) if latest else children:
                for position in visit(*child):
                    yield position
                    if latest:
                        return
        if positions:
            yield from visit(1, 0, self.size)


@dataclass(frozen=True, slots=True)
class _Meta:
    identity: str
    sha256: str
    sequence: int
    previous: str | None
    balance: str | None
    event_type: str
    economic_date: str | None
    opening_date: str | None


def _day(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        _fail("date")
    return iso_date(value)


def _metadata(identity, sha, values, account_id, previous):
    (account, sequence, previous_id, state_account, revision, state_id,
     balance, event_type, opening, stage, ex_date) = values
    if (account != account_id or state_account != account_id or type(sequence) is not int
            or type(revision) is not int or revision != sequence or state_id != identity
            or sequence != (previous.sequence + 1 if previous else 0)
            or previous_id != (previous.identity if previous else None)
            or not identity.startswith(execution._prefix(account_id) + f"{sequence:012d}-")
            or not isinstance(event_type, str) or not event_type):
        _fail("sequence")
    balance = _day(balance)
    economic = opening_day = None
    if event_type == "opening_execution":
        economic = opening_day = _day(opening)
        if opening_day is None:
            _fail("opening_date")
    elif event_type == "corporate_event" and stage == "shares":
        economic = _day(ex_date)
        if economic is None:
            _fail("share_date")
    return _Meta(identity, sha, sequence, previous_id, balance, event_type, economic, opening_day)


_PATHS = ("$.account_id", "$.sequence", "$.previous_event_id", "$.state.account_id", "$.state.revision",
          "$.state.last_event_id", "$.state.latest_balance_date", "$.event_type", "$.details.execute_date",
          "$.details.event.stage", "$.details.event.action.ex_date")
# SQLite chooses the first duplicate key, while json.loads chooses the last.
# Reject duplicates at every ancestor used for selection, before trusting SQL.
_OBJECT_PATHS = ("$", "$.state", "$.details", "$.details.event", "$.details.event.action")
_META_SQL = "SELECT lqw_runtime_payload_sha(payload),json_extract(payload," + ",".join("'" + path + "'" for path in _PATHS) + ")," + ",".join(
    "(SELECT count(*)=count(DISTINCT key) FROM json_each(payload,'" + path + "'))" for path in _OBJECT_PATHS) + " FROM documents WHERE id=?"


def _load_meta(db, identity, sha, account_id, previous):
    row = db.execute(_META_SQL, (identity,)).fetchone()
    if row is None or row[0] != sha or not all(row[2:]):
        _fail("source_changed")
    try:
        values = json.loads(row[1])
        compact = db.execute("SELECT json_type(payload,'$._account_storage'),"
                             "EXISTS(SELECT 1 FROM json_each(payload,'$.state.corporate_rights') "
                             "WHERE json_type(value,'$._account_right_ref') IS NOT NULL "
                             "OR json_type(value,'$._account_right_component') IS NOT NULL "
                             "OR json_type(value,'$._account_storage') IS NOT NULL) "
                             "FROM documents WHERE id=?", (identity,)).fetchone()
        if compact and (compact[0] is not None or compact[1]):
            # The metadata is useful only after the complete parent and every
            # referenced right have passed their semantic binding checks.
            value = execution._read(db, identity, "v04_account_event")
            state, details = value["state"], value.get("details", {})
            event = details.get("event", {})
            actual = [value["account_id"], value["sequence"], value.get("previous_event_id"), state["account_id"],
                      state["revision"], state["last_event_id"], state.get("latest_balance_date"), value["event_type"],
                      details.get("execute_date"), event.get("stage"), event.get("action", {}).get("ex_date")]
            if actual != values:
                _fail("source_changed")
        return _metadata(identity, sha, values, account_id, previous)
    except (TypeError, ValueError, IndexError, KeyError, AttributeError):
        _fail("metadata")


class _Index:
    def __init__(self, path, file_identity, account_id):
        self.path, self.file_identity, self.account_id = path, file_identity, account_id
        self.records = []
        self.balances, self.economic = _DateTree(), _DateTree()
        self.openings = defaultdict(list)
        self.record_bytes, self.opening_list_bytes = 0, 0
        self.fingerprint_rows, self.metadata_reads = 0, 0

    @property
    def owned_bytes(self):
        # Atomic values may be counted more than once; no retained payload is
        # hidden behind this upper bound. Tree references share these atoms.
        return (sys.getsizeof(self) + sys.getsizeof(self.__dict__) + self.record_bytes
                + sys.getsizeof(self.path) + sys.getsizeof(str(self.path))
                + sys.getsizeof(self.path.parts) + sum(map(sys.getsizeof, self.path.parts))
                + sys.getsizeof(self.file_identity) + sum(map(sys.getsizeof, self.file_identity))
                + sys.getsizeof(self.account_id)
                + sum(sys.getsizeof(value) for value in (self.record_bytes, self.opening_list_bytes,
                                                        self.fingerprint_rows, self.metadata_reads))
                + sys.getsizeof(self.records) + sys.getsizeof(self.openings) + self.opening_list_bytes
                + sum(sys.getsizeof(tree) + sys.getsizeof(tree.__dict__) + sys.getsizeof(tree.minimum)
                      + sum(sys.getsizeof(value) for value in (tree.size, tree.count, tree.query_nodes))
                      for tree in (self.balances, self.economic)))

    def clone(self):
        result = copy(self)
        result.records = self.records.copy()
        result.balances, result.economic = self.balances.clone(), self.economic.clone()
        result.openings = defaultdict(list, ((day, positions.copy()) for day, positions in self.openings.items()))
        result.opening_list_bytes = sum(sys.getsizeof(positions) + sum(map(sys.getsizeof, positions))
                                        for positions in result.openings.values())
        return result

    def append(self, meta):
        cost = sys.getsizeof(meta) + sum(sys.getsizeof(getattr(meta, name)) for name in meta.__slots__)
        # Reserve a conservative upper bound for the next container growth
        # before touching a shared index. Capacity failure leaves old views
        # unchanged; no oversize entry remains retained after rejection.
        growth = sys.getsizeof(self.records) + cost + 256
        growth += sum(sys.getsizeof(tree.minimum) if tree.count == tree.size else 0
                      for tree in (self.balances, self.economic))
        if meta.opening_date is not None:
            positions = self.openings.get(meta.opening_date)
            growth += (sys.getsizeof(self.openings) * 2 + 256 if positions is None
                       else sys.getsizeof(positions) + 128)
        if len(self.records) >= MAX_INDEX_ENTRIES or self.owned_bytes + growth > MAX_INDEX_BYTES:
            _fail("capacity")
        position = len(self.records)
        self.records.append(meta)
        self.record_bytes += cost
        self.balances.append(meta.balance)
        self.economic.append(meta.economic_date)
        if meta.opening_date is not None:
            positions = self.openings.get(meta.opening_date)
            if positions is None:
                positions = self.openings[meta.opening_date] = []
                self.opening_list_bytes += sys.getsizeof(positions)
            old_size = sys.getsizeof(positions)
            positions.append(position)
            self.opening_list_bytes += sys.getsizeof(positions) - old_size + sys.getsizeof(position)


class _IdentityView(Sequence):
    def __init__(self, index, positions):
        self.index, self.positions = index, positions

    def __len__(self):
        return len(self.positions)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return _IdentityView(self.index, self.positions[key])
        return self.index.records[self.positions[key]].identity


class RuntimeAccountHistory(Sequence):
    """Fixed-tip metadata view; returned documents are fresh, caller-owned dicts."""
    def __init__(self, index, *, db=None, positions=None):
        self._index, self._db = index, db
        self.account_id = index.account_id
        self._positions = range(len(index.records)) if positions is None else positions
        self.ids = _IdentityView(index, self._positions)

    def __len__(self):
        return len(self._positions)

    def __eq__(self, other):
        if not isinstance(other, Sequence):
            return NotImplemented
        return len(self) == len(other) and all(left == right for left, right in zip(self, other))

    def _read_from(self, db, position):
        meta = self._index.records[position]
        binding = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (meta.identity,)).fetchone()
        if binding is None or tuple(binding) != ("v04_account_event", meta.sha256):
            _fail("source_changed")
        value = execution._read(db, meta.identity, "v04_account_event")
        try:
            state, details = value["state"], value.get("details", {})
            event = details.get("event", {})
            values = (value["account_id"], value["sequence"], value.get("previous_event_id"), state["account_id"],
                      state["revision"], state["last_event_id"], state.get("latest_balance_date"), value["event_type"],
                      details.get("execute_date"), event.get("stage"), event.get("action", {}).get("ex_date"))
            actual = _metadata(meta.identity, meta.sha256, values, self.account_id,
                               self._index.records[position - 1] if position else None)
            if actual != meta:
                _fail("source_changed")
        except (KeyError, TypeError, AttributeError):
            _fail("metadata")
        return value

    def _read_position(self, position):
        if _file_identity(self._index.path) != self._index.file_identity:
            _fail("source_changed")
        if self._db is not None:
            try:
                return self._read_from(self._db, position)
            except sqlite3.ProgrammingError as error:
                if "closed" not in str(error).lower():
                    raise
                # A caller-owned transaction may outlive the view or finish
                # first. Reopen only after closure; captured hashes still bind.
                self._db = None
        with _reader(self._index.path) as db:
            return self._read_from(db, position)

    def __getitem__(self, key):
        if isinstance(key, slice):
            positions = self._positions[key]
            # Match AccountHistory's historical sequence-ordered slices.
            if positions and positions[0] > positions[-1]:
                positions = positions[::-1]
            return RuntimeAccountHistory(self._index, db=self._db, positions=positions)
        return self._read_position(self._positions[key])

    def registration_context(self, account_id, record_date):
        if account_id != self.account_id or not self:
            _fail("registration_scope")
        day = iso_date(record_date)
        with _lock:
            selected = next(self._index.balances.matching(self._positions[1:], day, latest=True), self._positions[0])
            relevant = tuple(self._index.economic.matching(self._positions, day))
        return {"selected": self._read_position(selected), "genesis": self[0], "tip": self[-1],
                "economic_events": (self._read_position(position) for position in relevant)}

    def tax_fills(self, day):
        return [fill for position in self._index.openings.get(day, ())
                if _intersects(self._positions, position, position + 1)
                for fill in self._read_position(position)["details"]["fills"]]

    def opening_dates(self, after=None, through=None):
        """Opening days within this fixed view, including days with zero fills."""
        with _lock:
            return sorted(day for day, positions in self._index.openings.items()
                          if (after is None or day > after) and (through is None or day <= through)
                          and any(_intersects(self._positions, position, position + 1) for position in positions))


def _snapshot(store, account_id, db, *, borrowed):
    path = Path(store.path).resolve()
    file_identity = _file_identity(path)
    database_path = db.execute("PRAGMA database_list").fetchone()[2]
    if not database_path or Path(database_path).resolve() != path:
        _fail("connection_scope")
    key = (str(path), file_identity, account_id)
    with _lock:
        index = _indexes.get(key)
        if index is None:
            index = _Index(path, file_identity, account_id)
        original = index
        private = False
        db.create_function("lqw_runtime_payload_sha", 1, lambda raw: hashlib.sha256(raw.encode()).hexdigest())
        prefix = execution._prefix(account_id)
        count = 0
        try:
            for identity, kind, sha in db.execute("SELECT id,kind,payload_sha256 FROM documents WHERE id>=? AND id<? ORDER BY id", (prefix, prefix + "~")):
                index.fingerprint_rows += 1
                if kind != "v04_account_event":
                    _fail("source_changed")
                if count < len(original.records):
                    old = original.records[count]
                    if (identity, sha) != (old.identity, old.sha256):
                        _fail("source_changed")
                else:
                    # Never publish an uncommitted extension into the shared
                    # index: a rollback must not poison a later valid view.
                    if borrowed and db.in_transaction and not private:
                        index, private = original.clone(), True
                    meta = _load_meta(db, identity, sha, account_id, index.records[-1] if index.records else None)
                    index.append(meta)
                    index.metadata_reads += 1
                count += 1
            if count < len(original.records):
                _fail("source_changed")
        except Exception:
            # Keep a known old prefix after tampering/deletion. A second call
            # must not silently forget that a longer verified history existed.
            raise
        if len(index.records) > MAX_INDEX_ENTRIES or index.owned_bytes > MAX_INDEX_BYTES:
            _fail("capacity")
        if not private:
            _indexes[key] = index
            _indexes.move_to_end(key)
            while len(_indexes) > MAX_SHARED_INDEXES or sum(item.owned_bytes for item in _indexes.values()) > MAX_SHARED_BYTES:
                _indexes.popitem(last=False)
        return RuntimeAccountHistory(index, db=db if borrowed else None)


def account_events(store, account_id, *, db=None):
    """Return a fixed-tip Sequence without retaining decoded account states.

    A supplied connection is borrowed, including its uncommitted writes; it is
    never committed or closed here. Otherwise a short read transaction supplies
    one consistent prefix. Shared indexes are keyed by real file and account.
    """
    execution._text(account_id, "账户身份")
    if db is not None:
        return _snapshot(store, account_id, db, borrowed=True)
    with _reader(Path(store.path).resolve()) as reader:
        return _snapshot(store, account_id, reader, borrowed=False)
