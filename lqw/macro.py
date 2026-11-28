"""Point-in-time views of human supplied policy regimes; no invented classifier."""
from __future__ import annotations
from datetime import datetime
import hashlib
import json


class MacroError(ValueError):
    pass


def _timestamp(value):
    if not isinstance(value, str):
        raise MacroError("MACRO_TIMESTAMP_REQUIRED")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise MacroError("MACRO_TIMESTAMP_INVALID") from None
    if parsed.tzinfo is None:
        raise MacroError("MACRO_TIMEZONE_REQUIRED")
    return parsed


def validate_macro(value: dict) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("name"), str) or not value["name"].strip() or not isinstance(value.get("label_kind"), str) or value["label_kind"] not in {"retrospective", "replayable", "recorded"}:
        raise MacroError("MACRO_VERSION_INVALID")
    regimes = value.get("regimes")
    if not isinstance(regimes, list) or not regimes:
        raise MacroError("MACRO_REGIMES_REQUIRED")
    ids = set()
    for regime in regimes:
        if not isinstance(regime, dict) or any(not isinstance(regime.get(key), str) or not regime[key].strip() for key in ("id", "label", "source")) or regime["id"] in ids:
            raise MacroError("MACRO_REGIME_INVALID")
        ids.add(regime["id"])
        start = _timestamp(regime.get("start_at"))
        for key in ("published_at", "recorded_at", "confirmed_at"):
            _timestamp(regime.get(key))
        if _timestamp(regime["confirmed_at"]) < _timestamp(regime["recorded_at"]):
            raise MacroError("MACRO_CONFIRMATION_PRECEDES_RECORD")
        end = regime.get("end_at")
        if end:
            if _timestamp(end) < start:
                raise MacroError("MACRO_END_PRECEDES_START")
            if not regime.get("end_published_at"):
                raise MacroError("MACRO_END_PUBLICATION_REQUIRED")
            _timestamp(regime["end_published_at"])
        if value["label_kind"] == "replayable" and (not regime.get("rule_version") or not regime.get("input_evidence")):
            raise MacroError("MACRO_REPLAY_EVIDENCE_REQUIRED")
    result = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    result.pop("id", None)
    result["id"] = hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return result


def as_of(value: dict, at: str, *, for_signal=True) -> list[dict]:
    value = validate_macro(value)
    now = _timestamp(at)
    if for_signal and value["label_kind"] == "retrospective":
        raise MacroError("RETROSPECTIVE_LABEL_IS_NOT_HISTORICAL_SIGNAL")
    output = []
    for regime in value["regimes"]:
        # Actual recording is required for prospective records. Replayable
        # rules may be replayed later, but only with their published inputs.
        knowledge = _timestamp(regime["published_at"])
        if value["label_kind"] == "recorded":
            knowledge = max(knowledge, _timestamp(regime["recorded_at"]), _timestamp(regime["confirmed_at"]))
        if _timestamp(regime["start_at"]) > now or knowledge > now:
            continue
        visible = {key: regime[key] for key in ("id", "label", "start_at", "published_at", "source")}
        visible["label_kind"] = value["label_kind"]
        # Future endpoints are absent, even when stored in the current version.
        if regime.get("end_at") and _timestamp(regime["end_at"]) <= now and _timestamp(regime["end_published_at"]) <= now:
            visible["end_at"] = regime["end_at"]
        output.append(visible)
    return output


def comparison_groups() -> list[str]:
    return ["基础策略", "仅切换因子", "仅调整仓位", "切换因子并调整仓位"]


def regimes_visible_at(value: dict, at: str, *, for_signal=True) -> list[dict]:
    """Named integration entry; same point-in-time rules as as_of()."""
    return as_of(value, at, for_signal=for_signal)
