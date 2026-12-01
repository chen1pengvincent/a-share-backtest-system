import json
from pathlib import Path

from fastapi.testclient import TestClient

from lqw.app import create_app
from lqw.security import SessionGuard
from lqw.store import Store


def test_cli_cutover_keeps_only_existing_unapproved_tasks_held(tmp_path):
    store = Store(tmp_path, allow_standard_sqlite=True)
    old = store.enqueue("data_collect", {"scope": "old"})
    store.hold_previous_web_queue()
    new = store.enqueue("backtest", {"scope": "new"})
    store.hold_previous_web_queue()
    assert store.claim("owner")["id"] == new["id"]
    assert store.claim("owner") is None
    store.release_web_task(old["id"])
    assert store.claim("owner")["id"] == old["id"]


def test_history_finds_older_daily_jobs_and_searches_saved_questions(tmp_path):
    store = Store(tmp_path / "db", allow_standard_sqlite=True)
    guard = SessionGuard("127.0.0.1:8798")
    app = create_app(store, guard)
    root = app.state.daily_backtests.root
    for i in range(35):
        key = f"{i:032x}"
        path = root/key
        path.mkdir()
        (path/"job.json").write_text(json.dumps({"id":key,"name":f"研究{i}","status":"completed",
            "created_at":f"2025-01-{1+i%28:02}","research":{"question":f"假设{i}"}}))
    with TestClient(app, base_url=guard.origin) as client:
        client.post("/api/v1/session", json={"nonce":guard.bootstrap_nonce}, headers={"Origin":guard.origin}).raise_for_status()
        all_rows = client.get("/api/v1/workbench/history",params={"source":"daily","offset":30}).json()
        assert all_rows["total"]==35 and len(all_rows["items"])==5
        exact = client.get("/api/v1/workbench/history",params={"q":"假设0"}).json()
        assert [r["title"] for r in exact["items"]]==["研究0"]


def test_interrupted_cli_summary_keeps_archive_history_and_originals_available(tmp_path):
    work = tmp_path / "local-data"
    archive = work / "replay"
    archive.mkdir(parents=True)
    (archive / "run_manifest.json").write_text("{}")
    (archive / "summary-done.json").write_text('{"run_complete": true}')
    (archive / "summary-stopped.json").write_text('{"run_complete":')
    guard = SessionGuard("127.0.0.1:8798")
    app = create_app(Store(tmp_path / "db", allow_standard_sqlite=True), guard,
                     environment={"work_directory": str(work)})
    with TestClient(app, base_url=guard.origin) as client:
        client.post("/api/v1/session", json={"nonce": guard.bootstrap_nonce}, headers={"Origin": guard.origin}).raise_for_status()
        rows = client.get("/api/v1/workbench/history", params={"source": "archive"}).json()["items"]
        assert {row["title"]: row["status"] for row in rows} == {"done": "completed", "stopped": "incomplete"}
        record = client.get("/api/v1/workbench/archives/replay/stopped").json()
        assert record["summary"]["run_complete"] is None
        assert "summary-stopped.json" in record["files"]
def test_empty_dev_work_directory_does_not_use_checkout_market_data(tmp_path, monkeypatch):
    from lqw import cli, launcher
    from lqw.daily_backtests import configured_data

    seen = []
    monkeypatch.delenv("LQW_DAILY_DATA", raising=False)
    monkeypatch.setattr(launcher, "serve", lambda *args, **kwargs: seen.append(configured_data()))
    args = cli.build_parser().parse_args(["web", "--work", str(tmp_path), "--no-browser"])
    assert args.func(args) == 0
    assert seen == [tmp_path / "current"]
