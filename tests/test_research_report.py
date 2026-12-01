"""Read full report downloads through the same authenticated HTTP route used by the workbench."""
from io import BytesIO
import json
from urllib.parse import unquote
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from lqw.app import create_app
from lqw.security import SessionGuard
from lqw.store import Store
from lqw.v04_service import save_conclusion
from test_daily_verified_workflow import workflow, run


URL = "/api/v1/workbench/research-report"


@pytest.fixture
def workbench(tmp_path):
    store = Store(tmp_path / "db", allow_standard_sqlite=True)
    guard = SessionGuard("127.0.0.1:8798")
    app = create_app(store, guard, daily_data=tmp_path / "data", environment={"work_directory": str(tmp_path)})
    with TestClient(app, base_url=guard.origin) as client:
        assert client.get(URL, params={"source": "archive", "identity": "out/run"}).status_code == 403
        client.post("/api/v1/session", json={"nonce": guard.bootstrap_nonce},
                    headers={"Origin": guard.origin}).raise_for_status()
        yield store, client


def download(client, source, identity):
    response = client.get(URL, params={"source": source, "identity": identity})
    response.raise_for_status()
    return response, ZipFile(BytesIO(response.content))


def test_archive_download_requires_its_own_tag_and_byte_exact_frozen_originals(workbench, workflow):
    _, client = workbench
    args, _, folder = workflow
    job = run(args)
    assert job.returncode == 0, job.stderr
    manifest = json.loads((folder / "run_manifest.json").read_text())
    response, archive = download(client, "archive", "out/run")
    with archive:
        assert archive.testzip() is None
        assert "完整研究报告.zip" in unquote(response.headers["content-disposition"])
        assert "模拟交割" in archive.read("研究报告.html").decode()
        index = json.loads(archive.read("报告目录.json"))
        assert index["counts"]["历史回测"]["ledger"] == 5
        for original in manifest["files"].values():
            name = original["path"]
            assert archive.read("研究组/历史回测/原始文件/" + name) == (folder / name).read_bytes()
        assert "研究组/历史回测/原始文件/verification.json" not in archive.namelist()

    # A second published summary from an earlier tag can survive a newer CLI run in the same directory.
    (folder / "summary-earlier.json").write_text('{"tag":"earlier","run_complete":true}')
    stale = client.get(URL, params={"source": "archive", "identity": "out/earlier"})
    assert stale.status_code == 409 and "标签" in stale.json()["error"]["message"]

    # Even a harmless extra newline changes the frozen trading original.
    with (folder / manifest["files"]["trades"]["path"]).open("ab") as stream:
        stream.write(b"\n")
    changed = client.get(URL, params={"source": "archive", "identity": "out/run"})
    assert changed.status_code == 409 and "trades-run.jsonl" in changed.json()["error"]["message"]


def test_old_statistical_snapshot_keeps_its_block_and_reason(workbench):
    store, client = workbench
    record = store.add_document("run", {"task_id": "old-research", "run_kind": "research",
        "result": {"status": "blocked", "message": "缺少足够的共同交易日"}})
    _, archive = download(client, "snapshot", record["id"])
    with archive:
        index = json.loads(archive.read("报告目录.json"))
        assert index["facts"]["研究类型"] == "快照统计比较"
        assert index["facts"]["运行状态"] == "预检阻断"
        assert "缺少足够的共同交易日" in archive.read("研究报告.html").decode()


def test_v04_latest_saved_judgment_and_both_evidence_revisions(workbench, monkeypatch):
    store, client = workbench
    record = store.add_document("v04_run", {"type": "factor", "status": "completed", "request": {}, "result": {}})
    for module in ("lqw.store", "lqw.v04_service"):
        monkeypatch.setattr(module + ".utcnow", lambda: "2025-01-01T00:00:00Z")
    old, latest = [save_conclusion(store, record["id"], {"decision": "continue", "conclusion": note,
        "supporting_evidence": ["排序差异"], "opposing_evidence": ["覆盖有限"], "limitations": ["窗口偏短"]})
        for note in ("样本内有优势", "增加反证后继续观察")]
    _, archive = download(client, "v04", record["id"])
    with archive:
        assert json.loads(archive.read("报告目录.json"))["conclusion"] == latest["conclusion"]
        revisions = json.loads(archive.read("研究结论/已保存的结论与依据.json"))
        assert revisions["latest_id"] == latest["id"]
        assert {row["id"] for row in revisions["revisions"]} == {old["id"], latest["id"]}
        assert latest["opposing_evidence"] == ["覆盖有限"]


def test_restored_completed_three_group_run_explicitly_marks_unavailable_ledgers(workbench):
    store, client = workbench
    roles = ["base", "factor_strategy", "with_macro"]
    arms = [{"id": f"{i:032x}", "role": role} for i, role in enumerate(roles, 1)]
    record = store.add_document("research_run", {"name": "三组比较", "type": "combo", "arms": arms})
    store.add_document("research_run_outcome", {"run_id": record["id"], "status": "completed"})
    response, archive = download(client, "research", record["id"])
    assert "部分资料" in unquote(response.headers["content-disposition"])
    with archive:
        index = json.loads(archive.read("报告目录.json"))
        saved = json.loads(archive.read("研究记录.json"))
        assert index["facts"]["运行状态"] == "已完成" and "部分资料" in index["facts"]["报告资料"]
        assert [arm["status"] for arm in saved["children"]] == ["evidence_missing"] * 3
        for arm in arms:
            assert any(arm["id"] in note for note in index["notes"])
        assert "尚未开始" not in archive.read("研究报告.html").decode()
        assert not any("交割单" in path for path in archive.namelist())
