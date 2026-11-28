"""Resolve rules from retained dated sources, without reading a future bar."""
from copy import deepcopy
from bisect import bisect_left
from datetime import date, timedelta
from decimal import Decimal

from lqw.contracts import iso_date
from lqw.v04_historical_rules import (RuleCatalog, prepare_calendar, resolve_rule,
                                      resolve_next_session_rule)
from lqw.v04_inputs import timestamp


class RuleResolver:
    def __init__(self, panel):
        self.panel = panel
        self.calendar = prepare_calendar(panel.calendar)
        self.day_index = {day: i for i, day in enumerate(panel.calendar)}
        self.securities = {s["security_id"]: s for s in panel.securities}
        self.ordinals = {s["security_id"]: i for i, s in enumerate(panel.securities)}
        self.synthetic = panel.meta.get("evidence_kind") == "synthetic"
        catalog = panel.meta.get("historical_rule_catalog")
        self.catalog = RuleCatalog(deepcopy(catalog)).build_index() if catalog else None
        self.overrides = panel.meta.get("execution_rule_overrides", {})
        if self.catalog is None and not self.synthetic:
            raise ValueError("本数据缺少有日期和原件依据的交易规则，请先运行 enrich_dataset_provenance.py。")
        self._shared_coverage = {}
        if self.catalog:
            specific = {row["security_id"] for key in ("special_listing_rules", "delisting_rules")
                        for row in self.catalog.get(key, [])}
            self._initial_sessions = max([1] + [e["initial_unrestricted_sessions"]
                                                for e in self.catalog["entries"]])
            for sid, security in self.securities.items():
                if sid in specific:
                    continue
                try:
                    listing = iso_date(security.get("list_date"))
                    delisting = iso_date(security["delist_date"]) if security.get("delist_date") else None
                except Exception:
                    continue  # The normal resolver reports malformed identities.
                position = bisect_left(self.calendar, listing)
                if listing >= self.calendar[0] and (position == len(self.calendar) or self.calendar[position] != listing):
                    continue
                self._shared_coverage[sid] = (security.get("market"), security.get("board"), position, delisting)

    def preflight_shared_key(self, day, sid, state, execute_date=None):
        """Equivalence only for the boolean 'a dated rule exists' check.

        Mature ordinary listings depend on board, date and ST state. Identity
        matters for delisting, special listings and IPO ages, so those cases
        never share a result. Actual rule outputs (including listing age) are
        still resolved individually by the engine. Cache only successful checks
        within this resolver's fixed catalog; unknowns keep their exact context.
        """
        if (sid not in self._shared_coverage or set(state) != {"st", "delisting"}
                or type(state.get("st")) is not bool or state.get("delisting") is not False):
            return None
        market, board, listed, delisted = self._shared_coverage[sid]
        if self.day_index[day] - listed + 1 <= self._initial_sessions:
            return None
        if delisted and (execute_date or day) >= delisted:
            return None
        return day, execute_date, market, board, state["st"]

    def _state(self, sid, day, state, known_day):
        result = dict(state)
        if self.catalog:
            if result.get("delisting"):
                entries = [e for e in self.catalog.get("delisting_rules", [])
                           if e["security_id"] == sid and e["delisting_start_date"] <= day
                           and e["announced_date"] < known_day]
                if entries:
                    result["delisting_start_date"] = max(e["delisting_start_date"] for e in entries)
            entries = [e for e in self.catalog.get("special_listing_rules", [])
                       if e["security_id"] == sid and e["event_date"] <= day
                       and e["announced_date"] < known_day]
            if entries:
                event = max(entries, key=lambda e: e["event_date"])
                result.update(special_state=event["kind"], **{event["kind"] + "_date": event["event_date"]})
        return result

    def _profile(self, result):
        if result.get("rule") is None:
            return result
        result = deepcopy(result)
        rule = result["rule"]
        for field, value in self.overrides.get("fees", {}).items():
            rule[field] = value
        if self.overrides.get("quantity_mode") == "jq_100":
            rule.update(buy_step=100, sell_step=100, sell_odd_lot=True,
                        sell_min=max(100, (int(rule.get("sell_min") or rule["sell_step"]) + 99) // 100 * 100))
        if self.overrides:
            result.setdefault("rule_evidence", {})["simulation_overrides"] = deepcopy(self.overrides)
        return result

    def _synthetic(self, day, sid, planning=False):
        ordinal, index = self.ordinals[sid], self.day_index[day]
        rows = self.panel.day_slice(index)
        found = [int(row) for row in rows if int(self.panel.arrays["sid"][row]) == ordinal]
        if not found:
            return {"status": "unknown", "rule": None, "price_limits": None, "gaps": ["synthetic_bar_missing"]}
        row = found[0]
        key = "terms_rule" if planning else "rule"
        ri = int(self.panel.arrays[key][row])
        if planning and ri < 0:
            # A fixture without a separate next-session projection may use
            # its same-day known rule. It must never borrow tomorrow's row.
            ri = int(self.panel.arrays["rule"][row])
        if ri < 0:
            return {"status": "unknown", "rule": None, "price_limits": None, "gaps": ["synthetic_rule_missing"]}
        evidence = {"effective_from": self.calendar[0], "effective_to": self.calendar[-1],
                    "known_at": self.calendar[0] + "T00:00:00+08:00",
                    "source_refs": [self.panel.meta["dataset_identity"]], "purpose": "synthetic_test"}
        limits = self.panel.meta.get("synthetic_price_limits", {}).get(sid, {}).get(day)
        if not limits or limits.get("price_limit_status") not in {"limited", "unlimited"}:
            return {"status": "unknown", "rule": None, "price_limits": None,
                    "gaps": ["synthetic_price_limit_terms_missing"]}
        return self._profile({"status": "known" if limits["limited"] else "known_unrestricted",
                              "rule": deepcopy(self.panel.meta["rules"][ri]),
                              "rule_evidence": evidence, "price_limits": deepcopy(limits), "gaps": []})

    def signal(self, day, execute_date, sid, state):
        if self.synthetic and self.catalog is None:
            return self._synthetic(day, sid, planning=True)
        result = resolve_next_session_rule(self.catalog, self.securities[sid], day, execute_date,
                                          self.calendar, state=self._state(sid, execute_date, state, day),
                                          as_of=day, purpose="historical_reconstruction")
        return self._profile(result)

    def opening(self, day, sid, state):
        if self.synthetic and self.catalog is None:
            return self._synthetic(day, sid)
        result = resolve_rule(self.catalog, self.securities[sid], day, self.calendar,
                              state=self._state(sid, day, state, day), as_of=day,
                              purpose="historical_reconstruction")
        if [gap.get("code") for gap in result.get("gaps", [])] == ["rule_announcement_date_precision"]:
            result = self._unchanged_opening_terms(day, sid, state, result)
        return self._profile(result)

    def _unchanged_opening_terms(self, day, sid, state, unknown):
        """A document revision need not change the already-known order terms.

        Compare both possible intraday regimes at the same execution date.
        This is an ex-post execution proof, never a decision-time projection.
        A real fee, quantity, limit, IPO or risk-rule change remains unknown.
        No future market observation or simulation override enters the proof.
        """
        index = self.day_index[day]
        if index == 0:
            return unknown
        previous = self.calendar[index - 1]
        prior = resolve_next_session_rule(
            self.catalog, self.securities[sid], previous, day, self.calendar,
            state=self._state(sid, day, state, previous), as_of=previous,
            purpose="historical_reconstruction")
        current = resolve_rule(
            self.catalog, self.securities[sid], day, self.calendar,
            state=self._state(sid, day, state, day),
            as_of=(date.fromisoformat(day) + timedelta(days=1)).isoformat(),
            purpose="historical_reconstruction")
        if prior.get("rule") is None or current.get("rule") is None:
            return unknown
        actual_proof = current["rule_evidence"]
        if actual_proof["historical_availability"]["announced_no_later_than_date"] != day:
            return unknown
        def economic_terms(value):
            return {"rule": {k: v for k, v in value["rule"].items() if k != "identity"},
                    **{key: value[key] for key in ("status", "price_limits", "order_model")}}
        if economic_terms(prior) != economic_terms(current):
            return unknown
        # Keep the earlier, genuinely available terms and their publication
        # date. The later original corroborates continuity; it is not assigned
        # a fabricated earlier publication time.
        result = deepcopy(prior)
        evidence = result["rule_evidence"]
        evidence["applicability"] = {
            "kind": "unchanged_terms_across_same_day_document_revision",
            "execution_date": day, "economic_terms": economic_terms(current),
            "replacement_evidence": deepcopy(actual_proof),
            "legal_applicability_at_execution_certified": True}
        evidence["source_refs"] = list(dict.fromkeys([*evidence["source_refs"], *actual_proof["source_refs"]]))
        for key in ("acquired_at", "validated_at"):
            evidence[key] = max(evidence[key], actual_proof[key], key=timestamp)
        result["source_refs"] = evidence["source_refs"]
        result.pop("planning_basis", None)
        return result
