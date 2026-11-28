"""Offline v0.4 move and poisoned-reference tests with independent ZIP edits."""
from contextlib import closing
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch
import zipfile

import pytest

from lqw import __version__
from lqw import v04_execution as execution
from lqw import v04_service as service
from lqw.migration import MigrationError, export_workspace, import_workspace, seal_v04_files
from lqw.store import Store, canonical, digest


def fake_build():
    files = {"lqw/v04_migration_fixture.py": hashlib.sha256(b"independent-v04-test").hexdigest()}
    return {"app_version": __version__, "files": files,
        "source_sha256": hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "python": "3.14.8", "sqlite": "3.53.4", "architecture": "arm64", "packaged": False}


@pytest.fixture
def populated(tmp_path):
    store = Store(tmp_path / "source")
    sample = service.demo_dataset()
    sample["calendar"] = sample["calendar"][:27]
    sample["bars"] = [row for row in sample["bars"] if row["date"] in sample["calendar"]]
    with patch("lqw.migration.build_identity", return_value=fake_build()), patch("lqw.v04_service.build_identity", return_value=fake_build()):
        dataset = service.save_dataset(store, sample)
        strategy = service.save_strategy(store, service.templates()["momentum"])
        study = service.templates()["study_template"]
        study.update(start_date=sample["calendar"][21], end_date=sample["calendar"][24])
        request = {"type": "backtest", "dataset_id": dataset["id"], "strategy_id": strategy["id"], "study": study, "initial_cash": "10000"}
        task = store.enqueue("v04_research", request)
        claimed = store.claim("v04-migration-test")
        assert claimed["id"] == task["id"]
        service.research_task(store, claimed)
        service.create_strategy_account(store, strategy["id"], "daily-account", "10000")
        plan = service.daily(store, {"account_id": "daily-account", "dataset_id": dataset["id"], "date": sample["calendar"][21]})
        settled = service.execute_day(store, service.load_dataset(store, dataset["id"]), "daily-account", sample["calendar"][22], event_id="opening")
        store.add_document("v04_opening", settled, "fixture-opening")
        assert settled["fills"]
        yield store, dataset, strategy, task, plan, settled


def rewrite_archive(source, destination, edit):
    with zipfile.ZipFile(source) as archive:
        members = {member.filename: archive.read(member) for member in archive.infolist()}
    manifest = json.loads(members.pop("manifest.json"))
    database = destination.with_suffix(".sqlite3")
    database.write_bytes(members["workspace.sqlite3"])
    with closing(sqlite3.connect(database)) as db:
        edit(db, members)
        db.commit()
    members["workspace.sqlite3"] = database.read_bytes()
    manifest["files"] = [{"path": name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in sorted(members.items())]
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
        archive.writestr("manifest.json", canonical(manifest))
    return destination


def change_document(db, identity, mutate):
    payload = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (identity,)).fetchone()[0])
    mutate(payload)
    raw = canonical(payload)
    db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), identity))


def attached_original(store, owner_id, name="release.json", content=None):
    path = store.root / "v04-originals" / owner_id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content or b'{"source":"independent original","value":"1.2"}')
    store.register_files(owner_id, path.parent)
    return path.relative_to(store.root).as_posix()


def test_portable_originals_require_seal_and_preserve_append_only_manifests(tmp_path, populated):
    store, dataset, *_ = populated
    original = deepcopy(store.get_document(dataset["id"]))
    first = attached_original(store, dataset["id"])
    with pytest.raises(MigrationError):
        export_workspace(store)
    manifest1 = seal_v04_files(store, dataset["id"])[0]
    assert seal_v04_files(store, dataset["id"]) == [manifest1]
    second = attached_original(store, dataset["id"], "second.json", b'{"source":"second original"}')
    manifest2 = seal_v04_files(store, dataset["id"])[0]
    assert manifest1["id"] != manifest2["id"]
    assert len(manifest1["files"]) == 1 and len(manifest2["files"]) == 2
    assert store.get_document(dataset["id"]) == original
    moved = import_workspace(Path(export_workspace(store)["path"]), tmp_path / "sealed-destinations")
    restored = Store(moved["path"])
    for name in (first, second):
        assert (restored.root / name).read_bytes() == (store.root / name).read_bytes()
    assert restored.get_document(dataset["id"]) == original
    assert restored.get_document(manifest1["id"]) == manifest1
    assert restored.get_document(manifest2["id"]) == manifest2


@pytest.mark.parametrize("corruption", ["missing_manifest", "missing_file", "file_owner", "rewritten_file", "manifest_owner", "manifest_path"])
def test_original_manifest_rejects_poisoned_rehashed_archive(tmp_path, populated, corruption):
    store, dataset, strategy, *_ = populated
    name = attached_original(store, dataset["id"])
    manifest = seal_v04_files(store, dataset["id"])[0]
    archive = Path(export_workspace(store)["path"])
    def edit(db, members):
        if corruption == "missing_manifest":
            db.execute("DELETE FROM documents WHERE id=?", (manifest["id"],))
        elif corruption == "missing_file":
            members.pop(name)
        elif corruption == "file_owner":
            db.execute("UPDATE files SET owner_id=? WHERE path=?", (strategy["id"], name))
        elif corruption == "rewritten_file":
            raw = b'{"source":"rewritten original","value":"9.9"}'
            members[name] = raw
            db.execute("UPDATE files SET size=?,sha256=? WHERE path=?", (len(raw), hashlib.sha256(raw).hexdigest(), name))
        elif corruption == "manifest_owner":
            change_document(db, manifest["id"], lambda value: value.update(owner_id=strategy["id"]))
        else:
            change_document(db, manifest["id"], lambda value: value["files"][0].update(path="../outside.json"))
    changed = rewrite_archive(archive, tmp_path / "original-poisoned.zip", edit)
    destination = tmp_path / "original-destinations"
    with pytest.raises(MigrationError):
        import_workspace(changed, destination)
    assert list(destination.iterdir()) == []
    assert store.get_document(manifest["id"]) == manifest


def test_original_seal_rejects_credentials_and_changed_registered_bytes(tmp_path, populated):
    store, dataset, *_ = populated
    name = attached_original(store, dataset["id"], content=b'{"access_token":"sentinel-not-a-real-secret"}')
    with pytest.raises(MigrationError, match="凭据"):
        seal_v04_files(store, dataset["id"])
    assert store.documents("v04_file_manifest") == []
    (store.root / name).write_bytes(b'{"source":"changed after registration"}')
    with pytest.raises(MigrationError, match="哈希"):
        seal_v04_files(store, dataset["id"])


@pytest.mark.parametrize("bad_scope", [{"security_ids": [], "dates": ["2026-10-22"], "fields": ["close"]},
    {"security_ids": ["fixture"], "dates": ["2026-02-30"], "fields": ["close"]},
    {"security_ids": ["fixture"], "dates": ["2026-10-22"], "fields": ["unrecognized"]}])
def test_correction_archive_rejects_invalid_local_scope(tmp_path, populated, bad_scope):
    store, dataset, *_ = populated
    correction = service.record_correction(store, {"affected_ids": [dataset["id"]], "reason": "fixture correction",
        "evidence": {"source": "reviewed-original"}, "differences": [{"field": "interpretation", "before": "old", "after": "corrected"}]})
    archive = Path(export_workspace(store)["path"])
    changed = rewrite_archive(archive, tmp_path / "scope-poisoned.zip",
        lambda db, members: change_document(db, correction["id"], lambda value: value.update(scope=bad_scope)))
    with pytest.raises(MigrationError):
        import_workspace(changed, tmp_path / "scope-destinations")


def macro_records(store):
    from lqw import v04_macro_gate as macro
    rule = macro.save_rule(store, {"name": "explicit-rule", "conditions": [{"series_id": "pmi", "operator": "gte", "threshold": "50", "expected_unit": "index"}],
        "combination": "all", "max_age_days": 60, "reason": "explicit-test-definition"})
    source = macro.save_source(store, {"name": "original-release", "observations": [{"series": "pmi", "period": "2026-09", "value": "50.1", "unit": "index",
        "published_at": "2026-09-30T10:00:00+08:00", "acquired_at": "2026-09-30T10:01:00+08:00", "source_url": "https://example.test/release",
        "source_text": "original release text", "evidence_kind": "recorded", "revision": "1"}]})
    decision = macro.decide(store, rule["id"], source["id"], "2026-10-22")
    return rule, source, decision


def test_macro_rule_source_decision_draft_and_research_conclusion_survive_move(tmp_path, populated):
    store, dataset, strategy, task, plan, settled = populated
    rule, source, decision = macro_records(store)
    draft = service.save_strategy_draft(store, {"name": "not-yet-executable"}, "needs exit definition")
    run_id = "v04-run-" + task["id"]
    conclusion = service.save_conclusion(store, run_id, {"conclusion": "continue evaluation", "supporting_evidence": ["one checked run"],
        "opposing_evidence": ["tiny synthetic universe"], "limitations": ["not a real-market claim"], "decision": "continue"})
    archive = Path(export_workspace(store)["path"])
    moved = import_workspace(archive, tmp_path / "macro-destinations")
    restored = Store(moved["path"])
    for original in (rule, source, decision, draft, conclusion):
        assert restored.get_document(original["id"]) == original


@pytest.mark.parametrize("corruption", ["decision_status", "decision_rule", "source_original", "rule_threshold", "missing_source"])
def test_macro_archive_rejects_rehashed_changed_decisions_or_originals(tmp_path, populated, corruption):
    store, *_ = populated
    rule, source, decision = macro_records(store)
    archive = Path(export_workspace(store)["path"])
    def edit(db, members):
        if corruption == "decision_status":
            change_document(db, decision["id"], lambda value: value.update(status="deny"))
        elif corruption == "decision_rule":
            change_document(db, decision["id"], lambda value: value.update(rule_id="missing-rule"))
        elif corruption == "source_original":
            change_document(db, source["id"], lambda value: value["observations"][0].update(source_text="changed original"))
        elif corruption == "rule_threshold":
            change_document(db, rule["id"], lambda value: value["definition"]["conditions"][0].update(threshold="49"))
        else:
            db.execute("DELETE FROM documents WHERE id=?", (source["id"],))
    changed = rewrite_archive(archive, tmp_path / "macro-poisoned.zip", edit)
    with pytest.raises(MigrationError):
        import_workspace(changed, tmp_path / "macro-destinations")
    assert store.get_document(decision["id"]) == decision


def test_research_only_correction_and_application_survive_move_without_fake_account(tmp_path, populated):
    store, _, _, task, *_ = populated
    run_id = "v04-run-" + task["id"]
    correction = service.record_correction(store, {"affected_ids": [run_id], "reason": "明确研究结论录入错误",
        "evidence": {"source": "reviewed-original"}, "differences": [{"field": "interpretation", "before": "old", "after": "corrected"}], "order_ids": []})
    assert correction["cancellation_targets"] == [] and correction["application"]["cancellations"] == []
    assert service.read_run(store, run_id)["review_required"] is True
    moved = import_workspace(Path(export_workspace(store)["path"]), tmp_path / "research-correction-destinations")
    restored = Store(moved["path"])
    assert restored.get_document(correction["id"] + "-applied")["cancellations"] == []
    assert service.read_run(restored, run_id)["review_required"] is True


def test_interrupted_correction_guard_exports_and_resumes_exact_cancellation_after_move(tmp_path, populated):
    store, dataset, strategy, _, plan, _ = populated
    service.create_strategy_account(store, strategy["id"], "pending-correction", "10000")
    pending = service.daily(store, {"account_id": "pending-correction", "dataset_id": dataset["id"], "date": plan["date"]})
    orders = [order["order_id"] for order in pending["publication"]["orders"]]
    assert orders
    body = {"affected_ids": [pending["publication"]["plan_id"]], "reason": "该计划的明确错误", "evidence": {"original": "checked"},
        "differences": [{"field": "entry", "before": "incorrect", "after": "unknown"}]}
    with patch("lqw.v04_execution.invalidate_orders", side_effect=RuntimeError("crash after durable correction")), pytest.raises(RuntimeError):
        service.record_correction(store, body)
    correction = store.documents("v04_correction")[0]
    assert correction["cancellation_targets"] == [{"account_id": "pending-correction", "order_ids": sorted(orders)}]
    assert store.documents("v04_correction_applied") == []
    moved = import_workspace(Path(export_workspace(store)["path"]), tmp_path / "interrupted-correction-destinations")
    restored = Store(moved["path"])
    applied = service.apply_correction(restored, restored.get_document(correction["id"]))
    assert applied["cancellations"][0]["order_ids"] == sorted(orders)
    assert service.apply_correction(restored, restored.get_document(correction["id"])) == applied
    second = import_workspace(Path(export_workspace(restored)["path"]), tmp_path / "applied-correction-destinations")
    assert Store(second["path"]).get_document(applied["id"])["cancellations"] == applied["cancellations"]


def test_export_restore_replays_accounts_input_versions_receivables_and_configuration(tmp_path, populated):
    store, dataset, strategy, task, plan, settled = populated
    current = execution.get_account(store, "daily-account")
    changed = deepcopy(current["execution_config"]); changed["minimum_commission"] = "7"
    execution.configure_account(store, "daily-account", changed, business_event_id="explicit-cost-change", effective_date=settled["execute_date"])
    sid = current["lots"][0]["security_id"]
    execution.record_account_event(store, "daily-account", {"kind": "cash_dividend_entitlement", "event_id": "right",
        "date": settled["execute_date"], "security_id": sid, "source_refs": ["fixture-register"], "entitlement_source": "fixture-register",
        "entitlement_quantity": 100, "cash_per_share": "1"}, business_event_id="right")
    new_definition = deepcopy(strategy["definition"]); new_definition["exit"]["max_hold_days"] = 12
    newer = service.save_strategy(store, new_definition)
    execution.migrate_lots(store, "daily-account", [current["lots"][0]["lot_id"]], newer["version"], newer["version"],
        business_event_id="migrate-one-lot", effective_date=settled["execute_date"], reason="明确迁移指定一批",
        evidence={"review": "old-and-new-exits"})
    before = execution.replay_account(store, "daily-account")
    source_data = service.load_dataset(store, dataset["id"]).data
    settings = store.meta("settings"); settings.update(schedule_enabled=True, ai_enabled=True); store.set_meta("settings", settings)
    archive = Path(export_workspace(store)["path"])
    imported = import_workspace(archive, tmp_path / "destinations")
    restored = Store(imported["path"])
    assert imported["exact_replay_available"] is True and imported["activated"] is False
    assert any(row["run_id"] == "v04-run-" + task["id"] for row in imported["historical_replay_status"])
    assert execution.replay_account(restored, "daily-account") == before
    assert service.load_dataset(restored, dataset["id"]).data == source_data
    assert restored.get_document(strategy["id"])["definition"] == strategy["definition"]
    assert restored.get_document("v04-binding-" + digest("daily-account"))["strategy_id"] == strategy["id"]
    assert restored.meta("settings")["schedule_enabled"] is False and restored.meta("settings")["ai_enabled"] is False
    assert restored.meta("credentials_require_setup") is True
    with restored.connect() as db:
        assert execution.validate_execution_documents(db)["accounts"] == 2


def reviewed_balance_correction(store):
    state = execution.get_account(store, "daily-account")
    return execution.reconcile_account(store, "daily-account", business_event_id="migration-reviewed-ledger-fix",
        expected=execution.reconciliation_baseline(state), adjustments={"cash_delta": "12.34", "receivables": [],
            "lots": [{"lot_id": state["lots"][0]["lot_id"], "quantity_delta": 0, "cost_delta": "-1.00"}]},
        effective_date=state["latest_balance_date"], affected_event_ids=[state["last_event_id"]], reason="独立原件复核后的明确余额差异",
        evidence={"source_refs": ["fixture-original"], "independent_review": {
            "reviewer": "fixture-auditor", "reference": "review-1", "conclusion": "现金和成本差额已经逐项核对"}})


def test_reviewed_ledger_correction_survives_zip_without_rewriting_old_execution(tmp_path, populated):
    store, _, _, _, _, opened = populated
    original = deepcopy(store.get_document(opened["event_id"]))
    correction = reviewed_balance_correction(store)
    assert Decimal(correction["account"]["cash"]) == Decimal(opened["account"]["cash"]) + Decimal("12.34")
    moved = import_workspace(Path(export_workspace(store)["path"]), tmp_path / "ledger-fix-destinations")
    restored = Store(moved["path"])
    assert execution.replay_account(restored, "daily-account")["account"] == correction["account"]
    assert restored.get_document(opened["event_id"]) == original
    assert restored.get_document(correction["event_id"])["details"]["evidence"]["independent_review"]["reference"] == "review-1"


@pytest.mark.parametrize("changed", ["cash", "version", "original_fill_price", "previous_plan", "missing_review"])
def test_reviewed_ledger_correction_rejects_rehashed_unapproved_state_changes(tmp_path, populated, changed):
    store, *_ = populated
    correction = reviewed_balance_correction(store)
    archive = Path(export_workspace(store)["path"])
    def edit(db, members):
        def mutate(value):
            if changed == "cash": value["state"]["cash"] = "99999999"
            elif changed == "version": value["state"]["lots"][0]["exit_version"] = "wrong-version"
            elif changed == "original_fill_price": value["state"]["lots"][0]["fill_price"] = "0.01"
            elif changed == "previous_plan": value["state"]["frozen_days"] = {"2099-01-01": {"pretend": "new"}}
            else: value["details"]["evidence"]["independent_review"] = {}
        change_document(db, correction["event_id"], mutate)
    poisoned = rewrite_archive(archive, tmp_path / "ledger-fix-poison.zip", edit)
    with pytest.raises(MigrationError):
        import_workspace(poisoned, tmp_path / "ledger-fix-poisoned-destinations")
    assert execution.get_account(store, "daily-account") == correction["account"]


@pytest.mark.parametrize("corruption", ["missing_strategy", "strategy_hash", "binding_account", "run_dataset", "dataset_owner", "dataset_content", "missing_plan", "activation_family"])
def test_poisoned_v04_archive_fails_even_when_outer_and_document_hashes_are_rebuilt(tmp_path, populated, corruption):
    store, dataset, strategy, task, plan, settled = populated
    archive = Path(export_workspace(store)["path"])
    def edit(db, members):
        if corruption == "missing_strategy":
            db.execute("DELETE FROM documents WHERE id=?", (strategy["id"],))
        elif corruption == "strategy_hash":
            change_document(db, strategy["id"], lambda value: value["definition"]["entry"].update(threshold="0.99"))
        elif corruption == "binding_account":
            change_document(db, "v04-binding-" + digest("daily-account"), lambda value: value.update(account_id="different-account"))
        elif corruption == "run_dataset":
            change_document(db, "v04-run-" + task["id"], lambda value: value.update(dataset_id="v04-dataset-" + "f" * 64))
        elif corruption == "dataset_owner":
            db.execute("UPDATE files SET owner_id=? WHERE path=?", (strategy["id"], dataset["data_file"]))
        elif corruption == "dataset_content":
            # Forge both file checksums while retaining the original semantic id.
            value = json.loads(members[dataset["data_file"]]); value["bars"][0]["close"] = value["bars"][0]["high"]
            raw = canonical(value).encode(); sha = hashlib.sha256(raw).hexdigest()
            members[dataset["data_file"]] = raw
            change_document(db, dataset["id"], lambda value: value.update(file_sha256=sha))
            db.execute("UPDATE files SET size=?,sha256=? WHERE path=?", (len(raw), sha, dataset["data_file"]))
        elif corruption == "missing_plan":
            db.execute("DELETE FROM documents WHERE id=?", (plan["publication"]["plan_id"],))
        else:
            payload = {"account_id": "daily-account", "action": "activate", "strategy_id": "not-a-saved-strategy",
                "effective_date": settled["execute_date"], "registered_at": "2026-01-01T10:00:00+08:00", "reason": "explicit-test"}
            raw = canonical(payload)
            db.execute("INSERT INTO documents VALUES(?,?,?,?,?)", ("bad-activation", "v04_activation", "2026-01-01T10:00:00+08:00", raw, hashlib.sha256(raw.encode()).hexdigest()))
    poisoned = rewrite_archive(archive, tmp_path / "poisoned.zip", edit)
    before = execution.replay_account(store, "daily-account")
    destination = tmp_path / "destinations"
    with pytest.raises(MigrationError):
        import_workspace(poisoned, destination)
    assert list(destination.iterdir()) == []
    assert execution.replay_account(store, "daily-account") == before
