"""Reference strategies over a dated view of the compact daily dataset.

The adapter owns strategy state and proposals. Execution and account changes
remain in Engine; Python strategies receive ordinary JSON values, never Panel.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal

import numpy as np

from lqw.v04_inputs import Dataset, cutoff
from lqw.v04_service import _position_management
from lqw.v04_strategy import evaluate_strategy, history_window_for_strategy, normalize_strategy
from lqw.research_fields import RESEARCH_FIELDS
from lqw.registered_inputs import registered_case, reads_market, VALUE_CASE, INDICATOR_FAMILIES


class _MetadataView(Dataset):
    """Reuse the source dataset's membership and metadata visibility rules."""

    def __init__(self, securities):
        self.securities = {item["security_id"]: item for item in securities}


class StrategyAdapter:
    def __init__(self, panel, spec, *, kdj_mode="full", table=None, data_requirement=None, history_calendar_window=None, registered_inputs=False):
        self.panel = panel
        self.spec = normalize_strategy(spec)
        self.registered = registered_case(self.spec) if registered_inputs else None
        if registered_inputs and (not self.registered or self.spec["factor_layers"] or self.spec["exit"]["trend_exit"]):
            raise ValueError("按需输入只支持已核对的登记源码和无额外历史依赖的策略")
        self.window = history_window_for_strategy(self.spec)
        self.history_calendar_window = history_calendar_window
        self.requirement_guard = None
        if data_requirement is not None:
            from lqw.data_integrity import RequirementGuard
            self.requirement_guard = RequirementGuard(data_requirement)
        self.metadata = _MetadataView(panel.securities)
        codes = set(self.spec["universe"].get("include_codes") or ())
        self.entry_ids = sorted(item["security_id"] for item in panel.securities
                                if not codes or item.get("code") in codes)
        # Both the production panel and small date-major fixtures are accepted.
        ordered = np.lexsort((panel.arrays["date"], panel.arrays["sid"]))
        counts = np.bincount(panel.arrays["sid"], minlength=len(panel.securities))
        starts = np.r_[0, np.cumsum(counts)]
        self.rows = {item["security_id"]: ordered[starts[i]:starts[i + 1]]
                     for i, item in enumerate(panel.securities)}
        identifier = registered_case(self.spec)
        self.technical = None
        if identifier and identifier['id'] in INDICATOR_FAMILIES:
            from indicators import technical_observations
            self.registered = identifier
            self.technical = technical_observations(panel, self.entry_ids, self.rows)
        self.state = {}
        self.last_evaluation = None
        self.bbi_funnel = None
        if self.spec["kind"] == "bbi_pullback":
            import indicators as I
            import signals as S
            self.bbi_funnel = S.Funnel(panel, I.compute(panel, kdj_mode) if table is None else table, self.spec)

    def membership(self, security_id, day):
        return self.metadata.membership(security_id, day)

    def _bar(self, row):
        arrays = self.panel.arrays
        value = {"security_id": self.panel.securities[int(arrays["sid"][row])]["security_id"],
                 "date": self.panel.calendar[int(arrays["date"][row])]}
        for field in ("open", "high", "low", "close"):
            raw = int(arrays[field][row])
            value[field] = str(Decimal(raw).scaleb(-4)) if raw > 0 else None
        for field in ("volume", "amount"):
            raw = arrays.get(field)
            value[field] = None if raw is None or raw[row] < 0 else str(Decimal(int(raw[row])).scaleb(-4))
        for field in ("adj_factor", "circ_mv"):
            raw = float(arrays[field][row])
            value[field] = repr(raw) if np.isfinite(raw) else None
        units = {0: "wan_yuan", 1: "yi_yuan", 2: "yuan"}
        value["circ_mv_unit"] = units.get(int(arrays["circ_mv_unit"][row]))
        value["adj_known_at"] = None
        for field in RESEARCH_FIELDS:
            column = arrays.get(field)
            raw = float(column[row]) if column is not None else np.nan
            value[field] = repr(raw) if np.isfinite(raw) else None
        for field in ("suspended", "st", "delisting"):
            raw = int(arrays[field][row])
            value[field] = None if raw == -1 else bool(raw)
        return value

    def context(self, day_ordinal, account):
        day = self.panel.calendar[day_ordinal]
        ids = sorted(set(self.entry_ids) | {lot["security_id"] for lot in account["lots"]})
        history, current, gaps = {}, {}, {}
        membership, metadata = {}, {}
        previous = self.panel.calendar[day_ordinal-1] if day_ordinal else None
        active = not self.registered or reads_market(self.spec["parameters"], day, previous, self.registered)
        if not active:
            history.update((sid, []) for sid in ids)
            # Held securities still require all daily fields for valuation and mandatory risk exits.
            ids = sorted({lot["security_id"] for lot in account["lots"]})
        for sid in ids:
            membership[sid] = self.membership(sid, day)
            metadata[sid] = self.metadata._visible_metadata(sid, day)
            all_rows = self.rows[sid]
            stop = np.searchsorted(self.panel.arrays["date"][all_rows], day_ordinal, side="right")
            visible = all_rows[:stop]
            today = (int(visible[-1]) if len(visible)
                     and int(self.panel.arrays["date"][visible[-1]]) == day_ordinal else None)
            current[sid] = self._bar(today) if today is not None else None
            if self.technical is not None:
                if current[sid] is not None:
                    current[sid]['technical'] = self.technical.get(today)
                history[sid] = []
                gaps[sid] = []
                continue
            history_rows = (visible[self.panel.arrays['date'][visible] > day_ordinal - self.history_calendar_window]
                            if self.history_calendar_window else visible)
            effective = history_rows[self.panel.arrays["suspended"][history_rows] != 1][-self.window:]
            if self.registered:
                rows = []
                if active and self.registered["id"] not in (VALUE_CASE, "S05_VALUE", "PXVOL10"):
                    # The original program removes unknown suspension states after the engine window.
                    selected = effective if self.registered["id"] == "S04_MOM_ROT" else effective[self.panel.arrays["suspended"][effective] == 0]
                    selected = selected[-self.registered["window"]:]
                    for row in selected:
                        price = int(self.panel.arrays["close"][row])
                        factor = float(self.panel.arrays["adj_factor"][row])
                        rows.append({"date": self.panel.calendar[int(self.panel.arrays["date"][row])],
                                     "suspended": False, "close": str(Decimal(price).scaleb(-4)) if price > 0 else None,
                                     "adj_factor": repr(factor) if np.isfinite(factor) else None})
                        if self.registered["id"] == "R4_06_VOLUME_EVENT":
                            volume = self.panel.arrays.get("volume")
                            raw = int(volume[row]) if volume is not None else -1
                            rows[-1]["volume"] = str(Decimal(raw).scaleb(-4)) if raw >= 0 else None
                history[sid] = rows
                gaps[sid] = []
                continue
            history[sid] = [self._bar(int(row)) for row in effective]
            start = int(self.panel.arrays["date"][effective[0]]) if len(effective) else day_ordinal
            dates = self.panel.arrays["date"][visible]
            observed = set(int(index) for index in dates[np.searchsorted(dates, start):])
            gaps[sid] = [self.panel.calendar[index] for index in range(start, day_ordinal + 1)
                         if index not in observed]
        account_view = {key: deepcopy(account[key]) for key in ("cash", "lots", "pending_sells")
                        if key in account}
        return {"date": day, "decision_at": cutoff(day).isoformat(),
                "dataset_id": self.panel.meta["dataset_identity"],
                "evidence_kind": self.panel.meta.get("evidence_kind", "latest_exploration"),
                "securities": list(self.entry_ids), "membership": membership,
                "security_metadata": metadata, "current": current, "history": history,
                "history_gaps": gaps, "calendar_through_date": list(self.panel.calendar[:day_ordinal + 1]),
                "account": deepcopy(account_view), **account_view}

    def evaluate(self, day_ordinal, account, *, exit_policy="legacy", last_close=None, macro=None):
        context = self.context(day_ordinal, account)
        frozen = set()
        if exit_policy == "frozen_close":
            for lot in account["lots"]:
                sid = lot["security_id"]
                row = context["current"].get(sid)
                price = (last_close or {}).get(sid)
                if row and row["suspended"] is True and price is not None:
                    # Match the engine's held-position exit policy without
                    # making the halted security available to new entries.
                    context["current"][sid] = dict(row, open=price, high=price, low=price,
                                                   close=price, suspended=False, frozen_price=True)
                    frozen.add(sid)
            # A halt changes tradability, not the declared cross-sectional
            # read universe. Keep frozen marks for built-in exit checks while
            # Python views retain the actual suspension flag.
            context["_frozen_price_securities"] = sorted(frozen)
            if self.spec["kind"] != "python":
                context["securities"] = [sid for sid in context["securities"] if sid not in frozen]
        macro = macro or {"mode": "independent"}
        bound = {self.spec["version"]: self.spec}
        entries, bbi_trace = self.bbi_funnel.entry_results(day_ordinal) if self.bbi_funnel is not None and macro.get("status") != "deny" else (None, None)
        strategy_context = self.requirement_guard.context(context) if self.requirement_guard is not None else context
        evaluated = evaluate_strategy(self.spec, strategy_context, lots=account["lots"],
                                      exit_definitions=bound, macro=macro, state=self.state, _entry_results=entries)
        management, reductions, additions = _position_management(
            self.spec, strategy_context, account, macro, bound)
        combined = {item["lot_id"]: deepcopy(item) for item in evaluated["exits"]}
        for item in reductions:
            old = combined.get(item["lot_id"])
            if old is None or item["quantity"] > old["quantity"]:
                combined[item["lot_id"]] = item
        selling = {lot["security_id"] for lot in account["lots"] if lot["lot_id"] in combined}
        # An unresolved held-position allocation must not re-enter through the
        # candidate path, where rebalance_existing otherwise bypasses the gate.
        blocked = {item["security_id"] for item in management
                   if item["status"] in {"unknown", "blocked_addition"}}
        candidates = [item for item in evaluated["candidates"]
                      if item["security_id"] not in selling | blocked | frozen]
        existing = {item["security_id"] for item in candidates}
        for item in additions:
            sid = item["security_id"]
            if sid in context["securities"] and sid not in existing | selling | blocked | frozen:
                candidates.append(item)
                existing.add(sid)
        evaluated["position_management"] = management
        evaluated["candidates"] = candidates
        evaluated["exits"] = list(combined.values())
        if macro["mode"] == "linked":
            evaluated["macro"] = deepcopy(macro)
        self.state = deepcopy(evaluated["state"])
        self.last_evaluation = evaluated
        trace = {"date": context["date"], "strategy_kind": self.spec["kind"],
                 "strategy_version": self.spec["version"], "rows": len(self.entry_ids),
                 "hits": len(candidates), "unknown": len(evaluated["missing"]),
                 "position_management": management, "frozen_exit_prices": sorted(frozen),
                 "status": evaluated["status"]}
        if bbi_trace is not None:
            trace["base_bbi"] = bbi_trace
        return candidates, trace, evaluated["exit_checks"], evaluated["exits"]
