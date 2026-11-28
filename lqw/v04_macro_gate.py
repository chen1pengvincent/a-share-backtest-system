"""Explicit, immutable macro rules and their reproducible daily decisions.

Research findings never become rules automatically. Only an explicitly saved
rule may be bound to an account; each decision retains its exact source set.
"""
from __future__ import annotations

from calendar import monthrange
from copy import deepcopy
from datetime import date, datetime
import operator
import re

from .contracts import ResearchBlocked, decimal, iso_date
from .store import digest
from .v04_inputs import ZONE, cutoff, timestamp
from .v04_research import validate_macro_observations, macro_as_of

OPERATORS = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le, "eq": operator.eq}
RULE_SCHEMA = "v04-macro-rule-1"
SOURCE_SCHEMA = "v04-macro-source-1"
DECISION_SCHEMA = "v04-macro-decision-1"


def normalize_rule(value):
    fields = {"name", "conditions", "combination", "max_age_days", "reason"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ResearchBlocked("v04_macro_rule", "宏观规则须明确名称、条件、组合方式、最长资料年龄和采用理由。")
    if not all(isinstance(value[key], str) and value[key].strip() for key in ("name", "reason")):
        raise ResearchBlocked("v04_macro_rule", "宏观规则名称与采用理由不能为空。")
    if value["combination"] != "all" or type(value["max_age_days"]) is not int or not 0 <= value["max_age_days"] <= 3660:
        raise ResearchBlocked("v04_macro_rule", "宏观规则须全部条件满足，资料最长年龄须为0至3660的整数天。")
    if not isinstance(value["conditions"], list) or not 1 <= len(value["conditions"]) <= 100:
        raise ResearchBlocked("v04_macro_rule", "宏观规则须有1至100项明确条件。")
    conditions, seen = [], set()
    for condition in value["conditions"]:
        if not isinstance(condition, dict) or set(condition) != {"series_id", "operator", "threshold", "expected_unit"}:
            raise ResearchBlocked("v04_macro_condition", "每个宏观条件须明确指标、比较方式、门槛和原始单位。")
        if not all(isinstance(condition[key], str) and condition[key].strip() for key in ("series_id", "expected_unit", "operator")) or condition["operator"] not in OPERATORS:
            raise ResearchBlocked("v04_macro_condition", "宏观条件的指标、单位或比较方式无效。")
        normalized = deepcopy(condition)
        normalized["threshold"] = str(decimal(condition["threshold"]))
        key = digest(normalized)
        if key in seen:
            raise ResearchBlocked("v04_macro_condition", "宏观规则包含重复条件。")
        seen.add(key); conditions.append(normalized)
    return {**deepcopy(value), "conditions": conditions}


def save_rule(store, definition):
    rule = normalize_rule(definition)
    version = digest(rule)
    return store.add_document("v04_macro_rule", {"schema_version": RULE_SCHEMA, "definition": rule,
        "version": version, "origin": "explicit_user_definition", "automatic_adoption": False,
        "enabled": False}, "v04-macro-rule-" + version)


def normalize_source(value):
    if not isinstance(value, dict) or set(value) != {"name", "observations"} or not isinstance(value["name"], str) or not value["name"].strip():
        raise ResearchBlocked("v04_macro_source", "宏观来源须有名称与保留原文的观察资料。")
    return {"name": value["name"], "observations": validate_macro_observations(value["observations"])}


def save_source(store, value):
    source = normalize_source(value)
    return store.add_document("v04_macro_source", {"schema_version": SOURCE_SCHEMA, **source,
        "source_sha256": digest(source)}, "v04-macro-source-" + digest(source))


def _document(store, identity, kind):
    try:
        record = store.get_document(identity)
    except (KeyError, TypeError):
        raise ResearchBlocked("v04_macro_reference", "宏观规则或来源未登记，请先保存对应原件。") from None
    if record["kind"] != kind:
        raise ResearchBlocked("v04_macro_reference", "宏观规则或来源引用类型不匹配。")
    return record


def _period_end(period):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", period):
        return date.fromisoformat(period)
    if re.fullmatch(r"\d{4}-\d{2}", period):
        year, month = map(int, period.split("-"))
        return date(year, month, monthrange(year, month)[1])
    if re.fullmatch(r"\d{4}-Q[1-4]", period):
        year, quarter = int(period[:4]), int(period[-1])
        month = quarter * 3
        return date(year, month, monthrange(year, month)[1])
    raise ValueError("unsupported macro observation period")


def evaluate(rule, source, day, *, mode, rule_created_at=None, source_created_at=None):
    """Pure decision, usable again after archive import without the current clock."""
    definition = normalize_rule(rule)
    signal_date = date.fromisoformat(iso_date(day)); at = cutoff(day)
    if mode not in {"live", "historical_replay"}:
        raise ResearchBlocked("v04_macro_mode", "宏观闸门只支持正式日常或历史重放。")
    reason = None
    if source is None:
        observations = []; reason = "macro_source_missing"
    else:
        observations = normalize_source(source)["observations"]
    if mode == "live":
        if rule_created_at is None or timestamp(rule_created_at) > at:
            reason = "macro_rule_registered_after_cutoff"
        elif source is not None and (source_created_at is None or timestamp(source_created_at) > at):
            reason = "macro_source_registered_after_cutoff"
    # Latest revised series are useful for exploration, but cannot prove what
    # was available at an old business cutoff. Neither daily mode accepts them.
    eligible = [item for item in observations if item["evidence_kind"] != "latest_series"]
    selected = []
    if eligible and reason is None:
        try:
            selected = macro_as_of(eligible, at.isoformat(), require_recorded=mode == "live")
        except ResearchBlocked as exc:
            if exc.code != "macro_revision_conflict":
                raise
            reason = exc.code
    checks = []
    for condition in definition["conditions"]:
        row = {**deepcopy(condition), "status": "unknown", "satisfied": None, "observation_id": None,
               "reason": reason, "period_end": None, "age_days": None, "value": None}
        candidates = [item for item in selected if item["series"] == condition["series_id"]]
        if row["reason"] is None:
            if not candidates:
                row["reason"] = "macro_series_unavailable_at_cutoff"
            else:
                try:
                    dated = [(_period_end(item["period"]), item) for item in candidates]
                    if any(end > signal_date for end, _ in dated):
                        row["reason"] = "macro_future_observation_period"
                    else:
                        latest = max(end for end, _ in dated)
                        originals = [item for end, item in dated if end == latest]
                        # Monthly and daily labels with an equal endpoint are
                        # not implicitly interchangeable observations.
                        if len(originals) != 1:
                            row["reason"] = "macro_period_ambiguous"
                        else:
                            observation = originals[0]
                            age = (signal_date - latest).days
                            row.update(observation_id=observation["id"], period_end=latest.isoformat(),
                                       age_days=age, value=observation["value"], unit=observation["unit"],
                                       published_at=observation["published_at"], acquired_at=observation["acquired_at"],
                                       evidence_kind=observation["evidence_kind"], revision=observation["revision"])
                            if observation["unit"] != condition["expected_unit"]:
                                row["reason"] = "macro_unit_mismatch"
                            elif age > definition["max_age_days"]:
                                row["reason"] = "macro_observation_stale"
                            else:
                                satisfied = OPERATORS[condition["operator"]](decimal(observation["value"]), decimal(condition["threshold"]))
                                row.update(status="known", satisfied=satisfied, reason="condition_satisfied" if satisfied else "condition_not_satisfied")
                except (ValueError, OverflowError):
                    row["reason"] = "macro_period_unsupported"
        checks.append(row)
    status = "unknown" if any(row["status"] == "unknown" for row in checks) else "allow" if all(row["satisfied"] for row in checks) else "deny"
    return {"schema_version": DECISION_SCHEMA, "mode": "linked", "execution_mode": mode, "date": day,
        "as_of": at.isoformat(), "status": status, "conditions": checks,
        "reason": "宏观资料完整且全部明确条件满足。" if status == "allow" else "宏观条件未全部满足，停止新增并继续旧仓管理。" if status == "deny" else "宏观资料缺失、过期或无法证明当时可用，停止新增并继续旧仓管理。",
        "evidence_policy": "recorded_before_cutoff" if mode == "live" else "published_original_reconstruction",
        "automatic_adoption": False}


def decide(store, rule_id, source_id, day, *, mode="historical_replay"):
    rule = _document(store, rule_id, "v04_macro_rule")
    source = _document(store, source_id, "v04_macro_source") if source_id is not None else None
    if mode == "live" and datetime.now(ZONE) < cutoff(day):
        raise ResearchBlocked("v04_macro_before_cutoff", "正式宏观日常判断须等到当日21:30资料截止后。")
    key = {"rule_id": rule_id, "source_id": source_id, "date": day, "execution_mode": mode}
    identity = "v04-macro-decision-" + digest(key)
    with store.freeze():
        try:
            return _document(store, identity, "v04_macro_decision")
        except ResearchBlocked:
            pass
        result = evaluate(rule["definition"], {"name": source["name"], "observations": source["observations"]} if source else None,
            day, mode=mode, rule_created_at=rule["created_at"], source_created_at=source["created_at"] if source else None)
        return store.add_document("v04_macro_decision", {**result, **key, "rule_version": rule["version"]}, identity)
