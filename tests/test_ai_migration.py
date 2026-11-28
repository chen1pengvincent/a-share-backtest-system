"""AI mock artifacts stay closed while machine-local credential refs do not travel."""
from pathlib import Path
from unittest.mock import patch

import pytest

from lqw.ai_workflow import create_preview
from lqw.migration import MigrationError, export_workspace, import_workspace
from lqw.store import Store
from tests.test_migration import fake_build


def artifacts(root):
    store = Store(root)
    preview = create_preview(store, {"purpose": "strategy_draft", "text": "持有合成证券 DEMO_SH，目标仓位50%。"})
    task = store.enqueue("ai", {"preview_id": preview["id"], "external_send_confirmed": True})
    store.claim("mock-no-network")
    first = store.add_document("draft", {"preview_id": preview["id"], "suggested_spec": None, "unresolved": ["合成测试"]})
    resolved = store.add_document("draft", {"preview_id": preview["id"], "parent_draft_id": first["id"],
        "suggested_spec": {"strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": "0.5"}}}, "unresolved": []})
    store.add_document("strategy", {"draft_id": resolved["id"], "spec": resolved["suggested_spec"]})
    store.publish_result(task["id"], {"id": first["id"], "purpose": "strategy_draft"})
    candidate = store.enqueue("ai_credential", {"candidate_account": "candidate-" + "a" * 32})
    return store, preview, first, resolved, candidate


def test_ai_graph_survives_migration_but_candidate_key_reference_is_removed(tmp_path):
    store, preview, first, resolved, candidate = artifacts(tmp_path / "source")
    with patch("lqw.migration.build_identity", return_value=fake_build("ai")):
        exported = export_workspace(store)
        imported = import_workspace(exported["path"], tmp_path / "imports")
    restored = Store(Path(imported["path"]))
    assert restored.get_document(resolved["id"])["parent_draft_id"] == first["id"]
    assert restored.get_document(first["id"])["preview_id"] == preview["id"]
    moved = restored.task(candidate["id"])
    assert moved["status"] == "interrupted"
    assert moved["payload"]["requires_reconfiguration"] is True
    assert "candidate_account" not in moved["payload"]
    assert store.task(candidate["id"])["payload"]["candidate_account"].startswith("candidate-")
    assert restored.meta("settings")["ai_enabled"] is False


@pytest.mark.parametrize("missing", ["preview", "first", "resolved"])
def test_missing_ai_graph_references_reject_export(tmp_path, missing):
    store, preview, first, resolved, _ = artifacts(tmp_path / "source")
    target = {"preview": preview, "first": first, "resolved": resolved}[missing]
    with store.connect() as db:
        db.execute("DELETE FROM documents WHERE id=?", (target["id"],))
    with patch("lqw.migration.build_identity", return_value=fake_build("ai")):
        with pytest.raises(MigrationError):
            export_workspace(store)
