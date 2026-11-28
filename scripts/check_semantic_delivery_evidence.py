"""Adversarial in-memory mutations of the current delivery evidence checks."""
import ast
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import zipfile

import audit_delivery as audit

ROOT = Path(__file__).resolve().parents[1]


def main():
    tree = ast.parse((ROOT / "scripts/package_source.py").read_text())
    patterns = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "patterns" for target in node.targets))
    selected = sorted({path for pattern in patterns for path in ROOT.glob(pattern) if path.is_file()
        and not path.is_symlink() and path.name not in {"release-manifest.json", "final-delivery-audit.json"}})
    contents = {path.relative_to(ROOT).as_posix(): path.read_bytes() for path in selected}
    entries = {name: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in contents.items()}
    prefix = "local-quant-workbench/"
    base = "evidence/round2/pre-launcher-shutdown-fix/"

    def check(changes=None, omitted=None, *, evidence_base=None):
        target_base = evidence_base or base
        values = dict(contents)
        for name, value in (changes or {}).items():
            values[target_base + name] = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
        for name in omitted or ():
            values.pop(target_base + name)
        current_entries = {name: entries[name] for name in values}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, raw in values.items():
                archive.writestr(prefix + name, raw)
        with zipfile.ZipFile(buffer) as archive:
            return audit.final_evidence_audit(archive, prefix, current_entries)

    positive = check()
    rows = []

    def reject(name, changes=None, omitted=None, *, evidence_base=None):
        try:
            check(changes, omitted, evidence_base=evidence_base)
        except (AssertionError, KeyError, ValueError):
            rows.append({"case": name, "status": "rejected"})
        else:
            raise AssertionError("Corrupted evidence was accepted: " + name)

    def changed(name, field, value):
        item = json.loads(contents[base + name])
        item[field] = value
        return {name: item}

    reject("missing_current_semantic_result", omitted=["strategy-semantic-frozen-check.json"])
    reject("old_suite_claimed_for_current_source", changed("pytest-semantic-budget.json", "source_sha256_after", "5f738b324c17b4d258cba50de231402d8537993735930b40de8713bff6b7f1fa"))
    reject("browser_claim_without_access", changed("ui-current-semantic-status.json", "current_browser_tested", True))
    reject("keychain_block_relabelled_as_feature_success", changed("ai-semantic-current-acceptance.json", "status", "passed"))
    reject("invented_new_model_request", changed("ai-semantic-current-acceptance.json", "new_model_requests", 1))
    reject("amendment_silently_raises_money_limit", changed("ai-semantic-current-acceptance.json", "budget_limit_nanos", 20000000000))
    reject("old_calls_count_disappears", changed("ai-semantic-current-acceptance.json", "request_count", 2))
    current = json.loads(contents[base + "ai-semantic-current-acceptance.json"])
    history = deepcopy(current)
    history["historical_features"]["applicable_as_current_real_call"] = True
    reject("historical_ai_adopted_as_current", {"ai-semantic-current-acceptance.json": history})
    # Recompute the direct reference hash, so the independent record checks
    # must reject the falsification after the outer hash binding passes.
    for name, field, value, case in [
        ("strategy-semantic-frozen-check.json", "result_sha256", "0" * 64, "forged_native_result_hash"),
        ("strategy-semantic-frozen-check.json", "fills_checked", 298, "orders_count_used_as_fills_count"),
        ("ai-budget-amendment-readback.json", "previous_four_requests_and_charges_preserved", False, "amendment_loses_prior_history"),
        ("ai-final-native-anchor-permission.json", "status", "passed", "timeout_record_forged_as_allowed"),
    ]:
        item = json.loads(contents[base + name]); item[field] = value
        new_current = deepcopy(current)
        key = {"strategy-semantic-frozen-check.json": "local_semantic_run",
               "ai-budget-amendment-readback.json": "amendment_readback",
               "ai-final-native-anchor-permission.json": "current_native_permission_report"}[name]
        raw = (json.dumps(item, ensure_ascii=False, indent=2) + "\n").encode()
        new_current[key]["sha256"] = hashlib.sha256(raw).hexdigest()
        reject(case, {name: item, "ai-semantic-current-acceptance.json": new_current})
    # New fixed-build claims have their own guards, beyond the preserved
    # historical checks above. Synchronize outer hashes to exercise semantics.
    current_base = "evidence/round2/"
    current_name = "launcher-shutdown-current-acceptance.json"
    current = json.loads(contents[current_base + current_name])
    for field, value in (("current_browser_tested", True),
                         ("current_real_model_features_tested", True),
                         ("current_ai_status", "passed"), ("request_count", 0),
                         ("charged_nanos", 0), ("physical_system_tests_performed", True),
                         ("previous_version_ai_or_ui_promoted", True)):
        forged = deepcopy(current); forged[field] = value
        reject("current_false_claim_" + field, {current_name: forged}, evidence_base=current_base)
    for filename, change, case in (
        ("pytest-launcher-shutdown.json", lambda d: d.update(source_sha256_after="b853816fb81b846f6664d7c1e4c7086e36bfc5e04443cf5931dbdd2e278674bc"), "old_test_source_used_for_new_build"),
        ("launcher-shutdown-frozen.json", lambda d: d["checks"][0].update(worker_alive_after_parent_exit=True), "live_worker_hidden_by_summary"),
        ("launcher-shutdown-frozen.json", lambda d: d["checks"][1].update(state_after_reopen_sha256="0" * 64), "reopen_database_result_forged"),
        ("attended-permission-plan.json", lambda d: d.update(fresh_window_confirmed=True), "new_window_invented"),
        ("attended-permission-inspect.json", lambda d: d.update(keychain_accesses=1), "read_only_check_falsified_as_native_permission"),
        ("fixed-app-install.json", lambda d: d.update(executable_sha256="0" * 64), "installed_app_identity_forged"),
        ("strategy-semantic-frozen-check.json", lambda d: d.update(fills_checked=298), "new_build_order_fill_substitution"),
    ):
        forged = json.loads(contents[current_base + filename]); change(forged)
        outer = deepcopy(current)
        encoded = (json.dumps(forged, ensure_ascii=False, indent=2) + "\n").encode()
        outer["evidence"][filename] = hashlib.sha256(encoded).hexdigest()
        reject(case, {filename: forged, current_name: outer}, evidence_base=current_base)
    report = {"schema": "lqw-semantic-delivery-evidence-preaudit-v1", "status": "passed",
        "checked_at_utc": datetime.now(timezone.utc).isoformat(), "positive": positive,
        "negative_cases": rows, "negative_cases_rejected": len(rows), "actual_files_mutated_by_counterexamples": False,
        "audit_driver_sha256": audit.sha(ROOT / "scripts/audit_delivery.py"),
        "counterexample_driver_sha256": audit.sha(Path(__file__)), "new_independent_reviewer": False}
    (ROOT / "evidence/round2/launcher-final-evidence-preaudit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "negative_cases_rejected": len(rows)}))


if __name__ == "__main__":
    main()
