"""Explicit frozen-case scope; never a source-evidence or human-review grant.

The plan is carried with its content hash so a portable collection/snapshot does
not depend on a mutable external filename. Legacy collections remain unscoped.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import re

from .data import canonical

VERSION = "lqw-frozen-case-scope-v1"
PLAN_VERSION = "lqw-real-pilot-plan-v1"
ACCOUNT_FIELDS = ("initial_cash", "commission_rate", "minimum_commission", "slippage_bps",
                  "max_participation", "corporate_action_policy")


class ScopeError(ValueError):
    pass


def checked_scope(value):
    if value is None:
        return None
    try:
        if (type(value) is not dict or set(value) != {"schema_version", "plan", "plan_sha256"}
                or value["schema_version"] != VERSION or type(value["plan"]) is not dict
                or hashlib.sha256(canonical(value["plan"])).hexdigest() != value["plan_sha256"]):
            raise ValueError
        plan = value["plan"]
        if plan["schema_version"] != PLAN_VERSION or not isinstance(plan["id"], str) or not plan["id"]:
            raise ValueError
        selection, dates = plan["selection"], plan["dates"]
        if (selection["scope_kind"] != "fixed_historical_case" or selection["no_substitution"] is not True
                or selection["retain_all_in_scope_delistings_suspensions_code_changes_and_successor_entitlements"] is not True
                or selection["not_a_representative_market_sample"] is not True
                or not isinstance(selection["rule"], str) or not selection["rule"].strip()):
            raise ValueError
        for key in ("security_ids", "vendor_codes"):
            items = selection[key]
            if (not isinstance(items, list) or not 1 <= len(items) <= 100
                    or any(not isinstance(item, str) or not item for item in items)
                    or len(set(items)) != len(items)):
                raise ValueError
        # This first scope format handles mainland SSE/SZSE individual cases.
        # BSE keeps its existing full-market path until its own scope is defined.
        if any(not re.fullmatch(r"[A-Z0-9]{1,12}\.(SH|SZ)", code) for code in selection["vendor_codes"]):
            raise ValueError
        for key in ("raw_start", "raw_end", "warmup_start", "warmup_end", "evaluation_start", "evaluation_end"):
            if date.fromisoformat(dates[key]).isoformat() != dates[key]:
                raise ValueError
        if not (dates["raw_start"] == dates["warmup_start"] <= dates["warmup_end"]
                < dates["evaluation_start"] <= dates["evaluation_end"] == dates["raw_end"]):
            raise ValueError
        if dates["timezone"] != "Asia/Shanghai" or plan["strategy"].get("kind") != "moving_average":
            raise ValueError
        from .strategies import load_strategy, strategy_universe
        load_strategy(plan["strategy"])
        if strategy_universe(plan["strategy"]) != set(selection["security_ids"]):
            raise ValueError
        if (plan["data_acceptance"]["human_review_required"] is not True
                or plan["data_acceptance"]["no_download_time_as_historical_publication"] is not True):
            raise ValueError
        for key in ACCOUNT_FIELDS:
            if key not in plan["account"]:
                raise ValueError
        from .contracts import decision_clock
        decision_clock(plan["signal_contract"]["decision_time"])
        indexes = [item["code"] for item in plan["benchmarks"] if item.get("kind") == "price_index"]
        if len(indexes) != 1 or not re.fullmatch(r"\d{6}\.(SH|SZ)", indexes[0]):
            raise ValueError
        resources = plan["resources"]
        interval = Decimal(str(resources["minimum_request_interval_seconds"]))
        if (type(resources["new_batch_http_attempt_cap"]) is not int
                or not 1 <= resources["new_batch_http_attempt_cap"] <= 10000
                or resources["transport_attempts_per_request"] != 1
                or resources["max_parallel_requests"] != 1
                or resources["stop_on_rate_limit_or_permission_denial"] is not True
                or not interval.is_finite() or not Decimal("0.35") <= interval <= 10):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
        raise ScopeError("FROZEN_CASE_SCOPE_INVALID") from None
    return deepcopy(value)


def make_scope(plan):
    return checked_scope({"schema_version": VERSION, "plan": plan,
                          "plan_sha256": hashlib.sha256(canonical(plan)).hexdigest()})


def collection_scope(config):
    scope = checked_scope(config.get("research_scope"))
    if scope is not None:
        plan = scope["plan"]
        benchmark = [item["code"] for item in plan["benchmarks"] if item.get("kind") == "price_index"]
        if (config["start_date"] != plan["dates"]["raw_start"]
                or config["end_date"] != plan["dates"]["raw_end"]
                or config["benchmark_codes"] != benchmark):
            raise ScopeError("FROZEN_CASE_COLLECTION_MISMATCH")
    return scope


def expected_spec(scope):
    scope = checked_scope(scope)
    plan = scope["plan"]
    return {**{key: deepcopy(plan["account"][key]) for key in ACCOUNT_FIELDS},
            "strategy": deepcopy(plan["strategy"]),
            "start_date": plan["dates"]["evaluation_start"],
            "end_date": plan["dates"]["evaluation_end"],
            "decision_time": plan["signal_contract"]["decision_time"]}


def require_spec(scope, spec):
    if scope is not None and canonical(spec) != canonical(expected_spec(scope)):
        raise ScopeError("FROZEN_CASE_RESEARCH_MISMATCH")


def evidence_scope(pack):
    scope = checked_scope(pack.get("research_scope"))
    if scope is not None:
        selected = set(scope["plan"]["selection"]["security_ids"])
        codes = set(scope["plan"]["selection"]["vendor_codes"])
        if (set(row.get("security_id") for row in pack.get("securities", [])) != selected
                or set(row.get("security_id") for row in pack.get("aliases", [])) != selected
                or not set(row.get("code") for row in pack.get("aliases", [])) <= codes
                or set(row.get("security_id") for row in pack.get("vendor_code_mappings", [])) - selected
                or set(row.get("code") for row in pack.get("vendor_code_mappings", [])) - codes):
            raise ScopeError("FROZEN_CASE_IDENTITY_MISMATCH")
    return scope
