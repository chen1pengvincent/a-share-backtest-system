"""Compare full persisted decisions, with explicit run-local identifier mapping."""
from __future__ import annotations
from datetime import datetime
from collections import Counter
import hashlib
import json
import math
import re
from itertools import zip_longest

from .v04_objects import iter_daily_records
from .v04_result_rows import iter_table, validate_result_manifest


# Only these fields at a Python invocation's provenance boundary describe this
# execution. Their original values remain saved and are compared separately.
PYTHON_OBSERVATIONS = frozenset("""
input_sha256 output_sha256 wire_sha256 input_bytes input_json_items request_bytes
wire_bytes wire_frames wire_expanded_bytes started_at finished_at elapsed_seconds
input_preparation_seconds peak_rss_sampled_bytes working_directory process_group
""".split())
_BASE_PROVENANCE = frozenset("""
protocol operation source_sha256 input_sha256 output_sha256 helper_sha256
wire_helper_sha256 python executable os architecture dependencies allowed_imports
lifecycle_guard process_group executor_wall_alarm profile_version profile_sha256
sandbox started_at finished_at elapsed_seconds input_preparation_seconds
resource_profile resource_profile_version input_bytes input_json_items request_bytes
input_bytes_limit input_json_items_limit peak_rss_sampled_bytes memory_limit_mb
memory_enforcement rss_poll_seconds timeout_seconds timeout_scope elapsed_clock
output_bytes_limit log_bytes_limit cwd working_directory environment_keys
extra_fds_inherited default_random_seed wall_clock_hidden malicious_python_safety_guaranteed
""".split())
_MARKET_PROVENANCE = frozenset("""
wire_sha256 wire_bytes wire_frames wire_expanded_bytes wire_expanded_bytes_limit
wire_bytes_limit wire_frame_bytes_limit wire_codec mutable_containers
""".split())
_BOOLEAN_FIELDS = frozenset("executor_wall_alarm extra_fds_inherited wall_clock_hidden malicious_python_safety_guaranteed".split())
_NUMBER_FIELDS = frozenset("elapsed_seconds input_preparation_seconds rss_poll_seconds timeout_seconds".split())
_COUNT_FIELDS = frozenset("""
input_bytes input_json_items request_bytes input_bytes_limit input_json_items_limit
peak_rss_sampled_bytes memory_limit_mb output_bytes_limit log_bytes_limit
default_random_seed wire_bytes wire_frames wire_expanded_bytes
wire_expanded_bytes_limit wire_bytes_limit wire_frame_bytes_limit
""".split())
_MISSING = object()


def new_python_execution_evidence():
    return {"schema": "python-execution-evidence-v1", "available": False,
            "valid": True, "business_equal": True, "stable_contract_equal": True,
            "invocation_counts": {"original": 0, "replayed": 0},
            "invocation_counts_complete": True,
            "raw_inputs_equal": None, "raw_outputs_equal": None, "raw_wire_equal": None,
            "observation_differences_count": 0, "validation_errors": [], "invocations": [],
            "interpretation": "业务结果相等不代表 Python 原始输入、输出或传输字节相等；执行差异逐项另列，不推断其原因。"}


def _hash(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _provenance_errors(value):
    if type(value) is not dict:
        return ["provenance must be an object"]
    market = value.get("resource_profile") == "market"
    expected = _BASE_PROVENANCE | (_MARKET_PROVENANCE if market else frozenset())
    errors = ["missing:" + key for key in sorted(expected - value.keys())]
    errors += ["unknown:" + key for key in sorted(value.keys() - expected)]
    for key in sorted(expected & value.keys()):
        item = value[key]
        if key.endswith("_sha256"):
            valid = _hash(item)
        elif key in _BOOLEAN_FIELDS:
            valid = type(item) is bool
        elif key in _NUMBER_FIELDS:
            valid = type(item) in (int, float) and math.isfinite(item) and item >= 0
        elif key in _COUNT_FIELDS:
            valid = type(item) is int and item >= 0
        elif key in {"allowed_imports", "environment_keys"}:
            valid = type(item) is list and bool(item) and all(type(x) is str and x for x in item)
        elif key == "dependencies":
            valid = type(item) is dict and set(item) == {"stdlib"} and type(item["stdlib"]) is str and bool(item["stdlib"])
        elif key == "elapsed_clock":
            valid = (type(item) is dict and set(item) == {"basis", "includes_suspend"}
                     and type(item["basis"]) is str and bool(item["basis"]) and item["includes_suspend"] is True)
        else:
            valid = type(item) is str and bool(item)
        if not valid:
            errors.append("invalid:" + key)
    expected_protocol = "lqw-python-framed-json-v2" if market else "lqw-python-json-v1"
    expected_version = "market-framed-v2" if market else "standard-v1"
    if value.get("resource_profile") not in ("standard", "market") or value.get("protocol") != expected_protocol or value.get("resource_profile_version") != expected_version:
        errors.append("unsupported protocol/resource profile")
    if value.get("operation") != "evaluate":
        errors.append("operation is not evaluate")
    if value.get("process_group") not in ("inherited_task_group", "private_helper_group"):
        errors.append("unsupported process_group")
    for key, expected_value in (("executor_wall_alarm", True), ("extra_fds_inherited", False)):
        if value.get(key) is not expected_value:
            errors.append("invalid protection:" + key)
    fixed = {"lifecycle_guard": "macos_kqueue_owner_exit_and_continuous_deadline",
             "profile_version": "macos-seatbelt-stdlib-v1",
             "sandbox": "macOS Seatbelt; deprecated API; per-run selfcheck",
             "memory_enforcement": "parent RSS sampling; not an instantaneous kernel limit",
             "cwd": "per-invocation empty temporary directory; no file writes allowed",
             "wall_clock_hidden": False, "malicious_python_safety_guaranteed": False}
    if market:
        fixed.update(wire_codec="zlib-independent-canonical-json-frames-v2",
                     mutable_containers="independent plain dict/list; bounded immutable str pooling")
    for key, expected_value in fixed.items():
        if type(value.get(key)) is not type(expected_value) or value.get(key) != expected_value:
            errors.append("unsupported protection:" + key)
    if type(value.get("elapsed_clock")) is dict and value["elapsed_clock"].get("basis") != "mach_continuous_time":
        errors.append("unsupported elapsed_clock basis")
    for key in expected & (_COUNT_FIELDS | _NUMBER_FIELDS):
        if (key.endswith("_limit") or key.endswith("_limit_mb") or key in {"timeout_seconds", "rss_poll_seconds"}) and value.get(key) == 0:
            errors.append("invalid positive limit:" + key)
    for key in ("started_at", "finished_at"):
        try:
            stamp = datetime.fromisoformat(value[key])
            if stamp.tzinfo is None:
                raise ValueError("timezone missing")
        except (KeyError, TypeError, ValueError):
            errors.append("invalid timestamp:" + key)
    return errors


def _summary(value):
    if value is _MISSING:
        return {"present": False}
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return {"present": True, "type": type(value).__name__, "sha256": hashlib.sha256(raw).hexdigest()}


def _raw_equal(left, right, fields):
    for value in (left, right):
        for key in fields:
            item = value.get(key, _MISSING)
            if not (_hash(item) if key.endswith("_sha256") else type(item) is int and item >= 0):
                return None
    return all(left[key] == right[key] for key in fields)


def compare_python_runs(original, replayed, evidence, *, before=lambda x: x, after=lambda x: x, location=None,
                        expected_original=None, expected_replayed=None):
    """Compare invocation contracts, retaining all per-execution observations."""
    lists = []
    complete = True
    for label, value, expected in (("original", original, expected_original), ("replayed", replayed, expected_replayed)):
        if type(value) is not list:
            evidence["validation_errors"].append({"side": label, "location": location, "error": "python_runs must be a list"})
            value = []
            complete = False
        if expected is not None:
            actual = Counter((x.get("phase"), x.get("factor_version", x.get("strategy_version")), x.get("date"))
                for x in value if type(x) is dict and all(type(x.get(k)) is str for k in
                    (("phase", "factor_version", "date") if x.get("phase") == "factor" else ("phase", "strategy_version"))))
            if actual != Counter(expected):
                evidence["validation_errors"].append({"side": label, "location": location,
                    "error": "saved definition requires a different set of Python invocations",
                    "expected_count": len(expected), "saved_count": len(value)})
                complete = False
        evidence["invocation_counts"][label] += len(value)
        lists.append(value)
    equal = complete and type(original) is list and type(replayed) is list
    evidence["invocation_counts_complete"] &= complete and len(lists[0]) == len(lists[1])
    for index, (old, new) in enumerate(zip_longest(*lists, fillvalue=_MISSING)):
        evidence["available"] = True
        old_run = old if type(old) is dict else {}
        new_run = new if type(new) is dict else {}
        left, right = old_run.get("provenance"), new_run.get("provenance")
        errors = {"original": _provenance_errors(left), "replayed": _provenance_errors(right)}
        for label, run in (("original", old_run), ("replayed", new_run)):
            phase = run.get("phase")
            required = {"phase", "provenance", "logs", "factor_version", "date"} if phase == "factor" else {"phase", "provenance", "logs", "strategy_version"}
            if phase not in ("factor", "position_management", "new_opportunities") or set(run) != required:
                errors[label].append("unsupported invocation fields/phase")
            if any(type(run.get(key)) is not str for key in required - {"provenance"}):
                errors[label].append("invalid invocation field type")
        left = left if type(left) is dict else {}
        right = right if type(right) is dict else {}
        stable_left = {key: value for key, value in left.items() if key not in PYTHON_OBSERVATIONS}
        stable_right = {key: value for key, value in right.items() if key not in PYTHON_OBSERVATIONS}
        envelope_equal = before({k: v for k, v in old_run.items() if k != "provenance"}) == after({k: v for k, v in new_run.items() if k != "provenance"})
        stable_equal = stable_left == stable_right and envelope_equal
        valid = not any(errors.values())
        equal = equal and valid and stable_equal
        observations = {}
        applicable = PYTHON_OBSERVATIONS & (left.keys() | right.keys() | _BASE_PROVENANCE)
        if left.get("resource_profile") == "market" or right.get("resource_profile") == "market":
            applicable |= PYTHON_OBSERVATIONS & _MARKET_PROVENANCE
        for key in sorted(applicable):
            a, b = left.get(key, _MISSING), right.get(key, _MISSING)
            observations[key] = {"original_present": a is not _MISSING, "replayed_present": b is not _MISSING,
                                 "original": None if a is _MISSING else a, "replayed": None if b is _MISSING else b,
                                 "equal": None if a is _MISSING or b is _MISSING else type(a) is type(b) and a == b}
        differences = [{"field": key, "original": _summary(stable_left.get(key, _MISSING)),
                        "replayed": _summary(stable_right.get(key, _MISSING))}
                       for key in sorted(stable_left.keys() | stable_right.keys())
                       if stable_left.get(key, _MISSING) != stable_right.get(key, _MISSING)]
        evidence["invocations"].append({"location": location, "index": index,
            "original_phase": old_run.get("phase"), "replayed_phase": new_run.get("phase"),
            "valid": valid, "validation_errors": errors, "stable_contract_equal": stable_equal,
            "invocation_fields_equal": envelope_equal, "stable_differences": differences, "observations": observations,
            "raw_inputs_equal": _raw_equal(left, right, ("input_sha256", "input_bytes", "input_json_items")),
            "raw_outputs_equal": _raw_equal(left, right, ("output_sha256",)),
            "raw_wire_equal": _raw_equal(left, right, ("wire_sha256", "wire_bytes", "wire_frames", "wire_expanded_bytes"))})
    return equal


def finish_python_execution_evidence(evidence, business_equal):
    calls = evidence["invocations"]
    evidence["available"] = bool(calls or evidence["validation_errors"])
    evidence["valid"] = not evidence["validation_errors"] and all(x["valid"] for x in calls)
    evidence["stable_contract_equal"] = evidence["valid"] and all(x["stable_contract_equal"] for x in calls)
    evidence["business_equal"] = bool(business_equal)
    for key in ("raw_inputs_equal", "raw_outputs_equal", "raw_wire_equal"):
        values = [x[key] for x in calls]
        evidence[key] = False if False in values else True if values and all(x is True for x in values) else None
    evidence["observation_differences_count"] = sum(v["equal"] is False for x in calls for v in x["observations"].values())
    return evidence


def _daily_expected_python(store, result, record, definitions):
    """Use saved definitions and saved decisions, never execute user Python."""
    def definition(version):
        if not version or store is None or not hasattr(store, "get_document"):
            return None
        if version not in definitions:
            try:
                definitions[version] = store.get_document("v04-strategy-" + version).get("definition")
            except KeyError:
                definitions[version] = None
        return definitions[version]
    version = result.get("strategy_version")
    spec = definition(version)
    if not spec:
        return None
    evaluation, required, groups = record.get("evaluation", {}), [], set()
    for check in evaluation.get("exit_checks", []):
        bound_version = check.get("exit_version") or version
        bound = definition(bound_version)
        if not bound:
            continue
        if bound.get("kind") == "python":
            groups.add(bound_version)
        for layer in bound.get("factor_layers", []):
            factor = layer.get("factor", {})
            if "exit" in layer.get("uses", []) and factor.get("kind") == "python":
                required.append(("factor", factor.get("version"), record.get("date")))
    required.extend(("position_management", value, None) for value in sorted(groups))
    if evaluation.get("scan_started") is not False:
        if spec.get("kind") == "python":
            required.append(("new_opportunities", version, None))
        for layer in spec.get("factor_layers", []):
            factor = layer.get("factor", {})
            if factor.get("kind") == "python":
                required.append(("factor", factor.get("version"), record.get("date")))
    return required


def _layer_expected_python(layer, parent):
    # Aggregated strategy diagnostics normally only reference factor_version
    # and do not execute Python again. A saved factor-study definition, however,
    # declares its own per-date invocations and cannot omit their evidence.
    factor = layer.get("factor", {})
    if factor.get("kind") != "python":
        return None
    dates = {row.get("date") for row in layer.get("daily_details", [])}
    if not dates:
        dates = {row.get("date") for row in parent.get("daily", [])}
    if not dates:
        dates = {row.get("date") for row in layer.get("rows", [])}
    return [("factor", factor.get("version"), day) for day in sorted(dates or {"<missing-study-date>"})]


class ReplayValues:
    """Map generated identities to their original business positions, not blanks."""
    def __init__(self, store, result):
        self.ids = {}
        account_id = result.get("account_id")
        if account_id:
            from .v04_runtime_history import account_events
            self.ids[account_id] = "<replay-account>"
            # The fixed-tip view yields verified events in sequence order.
            # Keep only the mapping, not every decoded account snapshot.
            for event in account_events(store, account_id):
                self.ids[event["state"]["last_event_id"]] = "<event:%s>" % event["sequence"]
                snapshot = event["state"]
                for field in ("lots", "tax_lots"):
                    values = snapshot.get(field, [])
                    if isinstance(values, dict):
                        values = list(values.values())
                    for index, lot in enumerate(values):
                        for key in ("lot_id", "tax_lot_id"):
                            if lot.get(key) and lot[key] not in self.ids:
                                self.ids[lot[key]] = "<%s:%s:%s:%s>" % (field, event["sequence"], index, key)
        for index, fill in enumerate(result.get("fills", [])):
            if fill.get("fill_id"):
                self.ids[fill["fill_id"]] = "<fill:%s>" % index
            if fill.get("side") == "buy" and fill.get("lot_id"):
                self.ids[fill["lot_id"]] = "<buy-lot:%s>" % index
        for record in iter_daily_records(store, result):
            publication = record.get("publication") or {}
            if publication.get("plan_id"):
                self.ids[publication["plan_id"]] = "<plan:%s>" % record["date"]
            for index, order in enumerate(publication.get("orders", [])):
                self.ids[order["order_id"]] = "<order:%s:%s>" % (record["date"], index)

    def __call__(self, value, path=()):
        if isinstance(value, dict):
            # These observe this execution, not the original market evidence.
            ignored = {"runtime_seconds"}
            if path and path[-1] in {"publication", "execution"}:
                ignored |= {"calculation_completed_at", "computed_at"}
            if path and path[-1] == "commit_proof":
                ignored |= {"proof_recorded_at", "plan_sha256"}
            if path and path[-1] == "input_manifest":
                # Full manifest fields stay compared; its whole-context hash
                # also includes the deliberately separate replay account IDs.
                ignored |= {"id", "input_sha256"}
            if path == ("evaluation", "python_runs", "[]", "provenance"):
                # This exact boundary is validated and reported by the paired
                # invocation comparator; similarly named business fields stay.
                ignored |= PYTHON_OBSERVATIONS
            return {self.ids.get(key, key): self(item, (*path, key)) for key,item in value.items() if key not in ignored}
        if isinstance(value, list):
            return [self(item, (*path, "[]")) for item in value]
        return self.ids.get(value, value) if isinstance(value, str) else value


def _same_rows(left, right, before, after):
    missing = object()
    return all(a is not missing and b is not missing and before(a) == after(b)
               for a,b in zip_longest(left, right, fillvalue=missing))


def compare_full_backtest(store, old, new, *, execution_evidence=None, variant_index=None):
    for result in (old, new):
        validate_result_manifest(store, result)
    before, after = ReplayValues(store, old), ReplayValues(store, new)
    sections = {key: before(old.get(key)) == after(new.get(key)) for key in
                ("strategy_version", "status", "fills", "equity_curve", "metrics", "time_validation", "timeline", "economic_account")}
    evidence = execution_evidence if execution_evidence is not None else new_python_execution_evidence()
    python_equal = compare_python_runs(old.get("python_runs", []), new.get("python_runs", []), evidence,
        before=before, after=after, location={"variant_index": variant_index, "path": "result.python_runs"})
    daily_equal = True
    definitions = {}
    for index, (a, b) in enumerate(zip_longest(iter_daily_records(store, old), iter_daily_records(store, new), fillvalue=_MISSING)):
        left, right = a if type(a) is dict else {}, b if type(b) is dict else {}
        location = {"variant_index": variant_index, "path": "result.daily[].evaluation.python_runs", "daily_index": index,
                    "original_date": left.get("date"), "replayed_date": right.get("date")}
        for side, result in (("original", old), ("replayed", new)):
            summaries = result.get("daily", [])
            location[side + "_record_ref"] = summaries[index].get("record_ref") if index < len(summaries) else None
        contract_equal = compare_python_runs(left.get("evaluation", {}).get("python_runs", []),
            right.get("evaluation", {}).get("python_runs", []), evidence, before=before, after=after, location=location,
            expected_original=_daily_expected_python(store, old, left, definitions) if a is not _MISSING else [],
            expected_replayed=_daily_expected_python(store, new, right, definitions) if b is not _MISSING else [])
        python_equal = python_equal and contract_equal
        daily_equal = (a is not _MISSING and b is not _MISSING and before(a) == after(b) and contract_equal) and daily_equal
    sections["daily_decisions"] = daily_equal
    for table in ("coverage", "execution_constraints"):
        sections[table] = _same_rows(iter_table(store, old, table), iter_table(store, new, table), before, after)
    left, right = old.get("strategy_factor_diagnostics", []), new.get("strategy_factor_diagnostics", [])
    sections["factor_layer_count"] = len(left) == len(right)
    for index,(a,b) in enumerate(zip_longest(left, right, fillvalue=_MISSING)):
        if a is _MISSING or b is _MISSING:
            compare_python_runs(a.get("python_runs", []) if a is not _MISSING else [],
                b.get("python_runs", []) if b is not _MISSING else [], evidence, before=before, after=after,
                location={"variant_index": variant_index, "path": "result.strategy_factor_diagnostics[].python_runs", "layer_index": index})
            evidence["invocation_counts_complete"] = False
            evidence["validation_errors"].append({"location": {"variant_index": variant_index, "layer_index": index},
                "error": "unpaired factor diagnostic layer"})
            python_equal = False
            continue
        for result in (a, b):
            validate_result_manifest(store, result)
        for table in ("rows", "group_members", "split_training", "split_purged_overlap", "split_validation"):
            sections[f"layer_{index}.{table}"] = _same_rows(iter_table(store, a, table), iter_table(store, b, table), before, after)
        contract_equal = compare_python_runs(a.get("python_runs", []), b.get("python_runs", []), evidence,
            before=before, after=after, location={"variant_index": variant_index,
                "path": "result.strategy_factor_diagnostics[].python_runs", "layer_index": index},
            expected_original=_layer_expected_python(a, old), expected_replayed=_layer_expected_python(b, new))
        python_equal = python_equal and contract_equal
        if a.get("python_runs") or b.get("python_runs"):
            sections[f"layer_{index}.python_execution_contract"] = contract_equal
        # Physical descriptors include this run's checkpoint identities. Every
        # row was compared above; all remaining policies and derived summaries
        # must also agree, including training/validation diagnostics.
        physical = {"rows", "detail_refs", "daily_details", "python_runs"}
        for key in sorted((a.keys() | b.keys()) - physical):
            sections[f"layer_{index}.{key}"] = before(a.get(key)) == after(b.get(key))
    if evidence["available"] or evidence["validation_errors"]:
        sections["python_execution_contract"] = python_equal
    finish_python_execution_evidence(evidence, all(sections.values()))
    return sections
