"""A permission report is a narrow transport exception, never a credential bypass."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json

import pytest

from lqw import migration, native_notifications as native
from lqw import v04_execution as execution, v04_scheduler as scheduler, v04_service as service
from lqw.store import Store, canonical, digest
from lqw.v04_strategy import execution_configuration


@pytest.fixture
def notified_store(tmp_path):
    store = Store(tmp_path / "source")
    strategy = service.save_strategy(store, service.templates()["momentum"])
    execution.create_account(store, account_id="account", initial_cash="1000",
        execution_config=execution_configuration(strategy["definition"]),
        strategy_family_id=strategy["definition"]["family_id"], mode="live", evidence="recorded")
    store.add_document("v04_account_binding", {"account_id": "account", "strategy_id": strategy["id"],
        "mode": "live", "initial_cash": "1000.00"}, "v04-binding-" + digest("account"))
    now = datetime.fromisoformat("2026-10-24T21:30:00+08:00")
    config = scheduler.configure_schedule(store, "account", {
        "enabled": True, "source_family": "synthetic-audit-only", "reason": "Explicit test fixture"}, now=now)
    alert = scheduler._alert(store, config, "2026-10-24", "synthetic_audit", "Synthetic alert", now)
    identity = "v04-notification-" + digest(alert["id"])
    report = {"schema_version": native.SCHEMA, "bundle_id": native.BUNDLE_ID,
        "action": "send", "request_id": identity, "request_nonce": "a" * 32,
        "authorization": "authorized", "alert_setting": "enabled", "sound_setting": "enabled",
        "notification_center_setting": "enabled", "alert_style": "banner",
        "request_accepted": True, "delivery_confirmed": False, "status": "request_accepted_delivery_unknown"}
    receipt = {"schema_version": "v04-notification-attempt-1", "alert_id": alert["id"],
        "attempted_at": now.isoformat(), "delivery_confirmed": False,
        "status": "request_accepted_delivery_unknown", "return_code": 0,
        "notification_error": None, "native_notification": report}
    store.add_document("v04_notification_attempt", receipt, identity)
    migration._validate_db(store.path.resolve())
    return store, identity, receipt


def test_complete_permission_receipt_survives_real_export_and_import(tmp_path, notified_store):
    store, identity, receipt = notified_store
    package = migration.export_workspace(store)
    restored = Store(migration.import_workspace(package["path"], tmp_path / "destinations")["path"])
    actual = restored.get_document(identity)
    assert {key: actual[key] for key in receipt} == receipt
    assert actual["delivery_confirmed"] is False
    assert scheduler.schedule_state(restored)["schedules"][0]["requires_reconfirmation"] is True


@pytest.mark.parametrize("corruption", [
    "wrong_schema", "incomplete_schema", "token_extra", "bearer_value",
    "unrelated_authorization", "sibling_api_key", "nested_secret", "foreign_request",
    "error_credentials", "contradictory_authorization", "delivery_claim",
])
def test_rehashed_receipts_cannot_expand_permission_exception(notified_store, corruption):
    store, identity, original = notified_store
    value = deepcopy(original)
    report = value["native_notification"]
    if corruption == "wrong_schema":
        report["schema_version"] = "lqw-native-notification-2"
    elif corruption == "incomplete_schema":
        value["native_notification"] = {"schema_version": native.SCHEMA, "authorization": "authorized"}
    elif corruption == "token_extra":
        report["token"] = "synthetic-private-sentinel"
    elif corruption == "bearer_value":
        report["authorization"] = "Bearer synthetic-private-sentinel"
    elif corruption == "unrelated_authorization":
        value["Authorization"] = "authorized"
    elif corruption == "sibling_api_key":
        value["outside_report"] = [{"api-key": "synthetic-private-sentinel"}]
    elif corruption == "nested_secret":
        value["outside_report"] = [{"context": {"secret": "synthetic-private-sentinel"}}]
    elif corruption == "foreign_request":
        report["request_id"] = "another-perfectly-valid-request-id"
    elif corruption == "error_credentials":
        report["error"] = {"domain": "NSCocoaErrorDomain", "code": 1, "token": "synthetic-private-sentinel"}
    elif corruption == "contradictory_authorization":
        report["authorization"] = "denied"
    else:
        report["delivery_confirmed"] = True
    # Re-sign the storage checksum so rejection must come from business/schema
    # checks, not an incidental unchanged hash.
    raw = canonical(value)
    with store.connect() as db:
        db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?",
                   (raw, hashlib.sha256(raw.encode()).hexdigest(), identity))
    with pytest.raises(migration.MigrationError):
        migration._validate_db(store.path.resolve())
    with pytest.raises(migration.MigrationError):
        migration.export_workspace(store)
    assert list((store.root / "exports").iterdir()) == []
    with store.connect() as db:
        assert json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (identity,)).fetchone()[0]) == value
