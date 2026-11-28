"""Bounded account detail recording and exact incremental execution statistics."""
from __future__ import annotations

import json
import sqlite3
import tempfile
from decimal import Decimal

from .contracts import decimal


def plain(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


class Records:
    def __init__(self, table, sink=None, *, keep=True):
        self.table, self.sink, self.keep = table, sink, keep
        self.rows, self.count = [], 0

    def append(self, row):
        self.count += 1
        if self.sink is not None:
            self.sink.append(self.table, plain(row))
        if self.keep:
            self.rows.append(row)

    def __iter__(self):
        return iter(self.rows) if self.keep else iter(self.sink.iter_rows(self.table)) if self.sink is not None else iter(())


class ExecutionSummary:
    def __init__(self):
        self.fees = self.slippage = self.notional = Decimal(0)
        self.executed = self.rejected = self.closed = self.wins = self.losses = 0
        self.win_sum = self.loss_sum = Decimal(0)

    def fill(self, row):
        self.fees += sum((decimal(value) for value in row.get("fees", {}).values()), Decimal(0))
        self.slippage += decimal(row.get("slippage_cost", 0))
        self.notional += decimal(row["notional"])

    def order(self, row):
        if row["status"] in {"filled", "rejected"}:
            self.executed += 1
            self.rejected += row["status"] == "rejected"

    def trade(self, row):
        self.closed += 1
        pnl = decimal(row["pnl"])
        if pnl > 0:
            self.wins += 1
            self.win_sum += pnl
        elif pnl < 0:
            self.losses += 1
            self.loss_sum -= pnl


class TradeJournal:
    """Only active/entitlement-linked cycles remain mutable Python objects."""
    def __init__(self, disk=False):
        self.rows, self.count, self.directory, self.connection = {}, 0, None, None
        if disk:
            self.directory = tempfile.TemporaryDirectory(prefix="lqw-trades-")
            self.connection = sqlite3.connect(self.directory.name + "/trades.sqlite3")
            self.connection.execute("PRAGMA journal_mode=OFF")
            self.connection.execute("CREATE TABLE trades(id INTEGER PRIMARY KEY, body TEXT NOT NULL)")

    def new(self, sid, day):
        self.count += 1
        cycle = {"id": self.count, "security_id": sid, "entry_date": day, "exit_date": None,
                 "buy_cost": Decimal(0), "sell_proceeds": Decimal(0), "dividend_income": Decimal(0), "pnl": None}
        if self.connection is None:
            self.rows[self.count] = cycle
        return cycle

    def save(self, cycle):
        if self.connection is not None:
            self.connection.execute("INSERT OR REPLACE INTO trades VALUES(?, ?)",
                (cycle["id"], json.dumps(plain(cycle), ensure_ascii=False, sort_keys=True, separators=(",", ":"))))

    def final_rows(self, active):
        if self.connection is None:
            source = self.rows.values()
        else:
            for cycle in active.values():
                self.save(cycle)
            source = (json.loads(row[0]) for row in self.connection.execute("SELECT body FROM trades ORDER BY id"))
        for cycle in source:
            if cycle["exit_date"]:
                cycle["pnl"] = decimal(cycle["sell_proceeds"]) + decimal(cycle["dividend_income"]) - decimal(cycle["buy_cost"])
            yield cycle

    def close(self):
        if self.connection is not None:
            self.connection.close()
        if self.directory is not None:
            self.directory.cleanup()
