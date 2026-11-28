"""Job integration tests use an artificial child, never publish its metrics as research."""
import json
import hashlib
import io
from pathlib import Path
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from lqw.app import create_app
from lqw.daily_backtests import DailyBacktests
from lqw.security import SessionGuard
from lqw.store import Store


def test_relative_data_config_uses_config_directory(tmp_path, monkeypatch):
    from lqw import daily_backtests
    source = tmp_path / 'source'
    source.mkdir()
    (source / '.daily-research.json').write_text(json.dumps({'data_path': '../data/reviewed'}))
    monkeypatch.setattr(daily_backtests, 'SOURCE', source)
    monkeypatch.delenv('LQW_DAILY_DATA', raising=False)
    for directory in (source, tmp_path):
        monkeypatch.chdir(directory)
        assert daily_backtests.configured_data() == tmp_path / 'data/reviewed'


@pytest.fixture
def daily_api(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "meta.json").write_text(json.dumps({"calendar": ["2024-01-02", "2024-01-03"],
        "securities": [{"code": "000001.SZ"}], "dataset_identity": "artificial-job-test"}))
    for name in ("bars.npz", "day_index.npz", "corporate.json"):
        (data / name).write_text("artificial readiness fixture")
    store = Store(tmp_path / "workspace")
    guard = SessionGuard("127.0.0.1:8765")
    app = create_app(store, guard, daily_data=data)
    manager = app.state.daily_backtests
    manager.runner = tmp_path / "child.py"
    manager.runner.write_text('''import hashlib, json, pathlib, sys
args = sys.argv[1:]
out = pathlib.Path(args[args.index("--out") + 1])
out.mkdir()
(out / "report-run.json").write_text(json.dumps({"summary": {"run_complete": True}, "metrics": {"total_return": 0.01, "max_drawdown": 0, "win_rate": None}}))
(out / "daily-run.jsonl").write_text('{"date":"2024-01-02","equity":"100"}\\n{"date":"2024-01-03","equity":"101"}\\n')
(out / "trades-run.jsonl").write_text('{"raw":"exact 1.00"}\\n')
(out / "run_manifest.json").write_text(json.dumps({"files": {path.stem: {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in out.iterdir()}}))
(out / "verification.json").write_text(json.dumps({"passed": True, "checks": [], "manifest_sha256": hashlib.sha256((out / "run_manifest.json").read_bytes()).hexdigest()}))
''')
    with TestClient(app, base_url=guard.origin) as client:
        assert client.get("/api/v1/daily-backtests").status_code == 403
        response = client.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
        client.headers.update({"Origin": guard.origin, "X-CSRF-Token": response.json()["csrf"]})
        yield client, manager, tmp_path


def body(**changes):
    return dict(template="ma", start="2024-01-02", end="2024-01-03", cash="100",
                profile="jq", universe="custom", codes="000001.SZ", **changes)


def wait_result(api, identity):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = api.get(f"/api/v1/daily-backtests/{identity}").json()
        if result["status"] not in {"queued", "running", "cancelling"}:
            return result
        time.sleep(.02)
    raise AssertionError("child did not finish")


def test_actual_child_lifecycle_outputs_and_session(daily_api):
    api, manager, _ = daily_api
    rejected = api.post("/api/v1/daily-backtests", headers={"X-CSRF-Token": ""}, json=body())
    assert rejected.status_code == 403
    assert manager.list() == []
    response = api.post("/api/v1/daily-backtests", json=body())
    assert response.status_code == 200
    job = wait_result(api, response.json()["id"])
    assert job["status"] == "completed"
    assert job["progress"] == {"sessions": 2, "last_date": "2024-01-03", "total_sessions": 2}
    assert job["metrics"]["win_rate"] is None
    directory = manager.directory(job["id"])
    assert json.loads((directory / "strategy.json").read_text())["kind"] == "price_above_ma"
    assert "--jq-parity" in job["command"] and "jq_100" in job["command"]
    curve = api.get(f'/api/v1/daily-backtests/{job["id"]}/curve').json()
    assert [row["equity"] for row in curve["rows"]] == ["100", "101"]
    raw = api.get(f'/api/v1/daily-backtests/{job["id"]}/files/trades-run.jsonl')
    assert raw.content == (directory / "result/trades-run.jsonl").read_bytes()
    zipped = api.get(f'/api/v1/daily-backtests/{job["id"]}/files/results.zip')
    assert zipped.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zipped.content)) as archive:
        manifest = json.loads(archive.read("run_manifest.json"))
        assert archive.read("run_manifest.json") == (directory / "result/run_manifest.json").read_bytes()
        for entry in manifest["files"].values():
            assert hashlib.sha256(archive.read(entry["path"])).hexdigest() == entry["sha256"]
    assert api.get(f'/api/v1/daily-backtests/{job["id"]}/files/run.log').status_code == 404
    reopened = DailyBacktests(manager.root.parent, data=manager.data)
    assert reopened.status(job["id"])["metrics"] == job["metrics"]


def test_result_archive_rejects_changed_output(daily_api):
    api, manager, _ = daily_api
    identity = api.post("/api/v1/daily-backtests", json=body()).json()["id"]
    assert wait_result(api, identity)["status"] == "completed"
    (manager.directory(identity) / "result/trades-run.jsonl").write_text("changed after completion")
    assert api.get(f"/api/v1/daily-backtests/{identity}/files/results.zip").status_code == 409


def test_retry_retains_original_and_notes_travel_with_export(daily_api):
    api, manager, _ = daily_api
    identity = api.post('/api/v1/daily-backtests', json=body()).json()['id']
    assert wait_result(api, identity)['status'] == 'completed'
    before = (manager.directory(identity) / 'result/run_manifest.json').read_bytes()
    saved = api.post(f'/api/v1/daily-backtests/{identity}/conclusion', json={'text': '负面结果仍保留'})
    assert saved.status_code == 200
    again = api.post(f'/api/v1/daily-backtests/{identity}/retry', json={}).json()
    assert again['id'] != identity and again['retry_of'] == identity
    assert wait_result(api, again['id'])['status'] == 'completed'
    assert (manager.directory(identity) / 'result/run_manifest.json').read_bytes() == before
    response = api.get(f'/api/v1/daily-backtests/{identity}/files/results.zip')
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert json.loads(archive.read('research-record.json'))['conclusion']['text'] == '负面结果仍保留'


def test_resume_relaunches_same_record_and_keeps_log(daily_api):
    api, manager, _ = daily_api
    source = manager.runner.read_text().replace('out.mkdir()', '''out.mkdir(exist_ok=True)
print("attempt", flush=True)
if "--resume" not in args:
    (out / "checkpoint.json").write_text(json.dumps({"date": "2024-01-02", "sessions": 1}))
    raise SystemExit(1)
''')
    manager.runner.write_text(source)
    identity = api.post('/api/v1/daily-backtests', json=body()).json()['id']
    job = wait_result(api, identity)
    assert job['status'] == 'failed' and job['can_resume']
    response = api.post(f'/api/v1/daily-backtests/{identity}/resume', json={})
    assert response.status_code == 200 and response.json()['id'] == identity
    job = wait_result(api, identity)
    assert job['status'] == 'completed' and not job['can_resume']
    assert job['resume_count'] == 1 and len(manager.list()) == 1
    assert (manager.directory(identity) / 'run.log').read_text().count('attempt') == 2


@pytest.mark.parametrize("changes", [{"start": "2024-01-01"}, {"end": "2023-12-29"}, {"cash": "0"},
    {"cash": "NaN"}, {"codes": "999999.SZ"}, {"codes": ""}, {"template": "custom", "strategy": None}])
def test_bad_input_does_not_start_child(daily_api, changes):
    api, manager, _ = daily_api
    response = api.post("/api/v1/daily-backtests", json=body() | changes)
    assert response.status_code == 409
    assert manager.list() == []


def test_running_job_can_be_cancelled_and_does_not_publish_metrics(daily_api):
    api, manager, _ = daily_api
    manager.runner.write_text("import time\ntime.sleep(30)\n")
    identity = api.post("/api/v1/daily-backtests", json=body()).json()["id"]
    assert api.post("/api/v1/daily-backtests", json=body()).status_code == 409
    assert api.post(f"/api/v1/daily-backtests/{identity}/cancel", json={}).status_code == 200
    job = wait_result(api, identity)
    assert job["status"] == "cancelled"
    assert "metrics" not in job and "downloads" not in job


@pytest.mark.parametrize("replacement", ["raise SystemExit(2)\n", "pass\n"])
def test_failed_or_incomplete_child_never_completes(daily_api, replacement):
    api, manager, _ = daily_api
    manager.runner.write_text(replacement)
    identity = api.post("/api/v1/daily-backtests", json=body()).json()["id"]
    job = wait_result(api, identity)
    assert job["status"] == "failed"
    assert "metrics" not in job


def test_service_shutdown_stops_active_child(daily_api):
    api, manager, _ = daily_api
    manager.runner.write_text("import time\ntime.sleep(30)\n")
    identity = api.post("/api/v1/daily-backtests", json=body()).json()["id"]
    child = manager.children[identity]
    manager.close()
    assert child.wait(timeout=5) != 0
    assert wait_result(api, identity)["status"] == "cancelled"
