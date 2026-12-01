"""Read existing results in their original formats and link to their owning views."""
from datetime import datetime, timezone
import json
from pathlib import Path
from fastapi.responses import FileResponse


def _read(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def _archive_document(path):
    # CLI summaries and reports can be observed mid-write after an interruption.
    try:
        document = _read(path)
    except (OSError, ValueError):
        return {}
    return document if isinstance(document, dict) else {}


def _archives(work):
    if work is None:
        return
    for summary in sorted(work.glob("*/summary-*.json")):
        if summary.is_symlink() or summary.parent.is_symlink() or not summary.is_file():
            continue
        tag = summary.stem.removeprefix("summary-")
        if tag and (summary.parent / "run_manifest.json").is_file():
            yield summary.parent.name, tag, summary


def attach_routes(app, store, work=None):
    from .app import ApiError
    work = Path(work).resolve() if work else None
    manager = app.state.daily_backtests
    from .research_report import attach_routes as attach_reports
    attach_reports(app, store, work)

    @app.get("/api/v1/workbench/overview")
    def overview():
        info = manager.info()
        calendar = info["calendar"]
        return {"ready": info["ready"], "securities": info["securities"], "sessions": len(calendar),
                "start": calendar[0] if calendar else None, "end": calendar[-1] if calendar else None,
                "dataset": info.get("dataset_identity"), "held": store.meta("web_held_tasks", [])}

    @app.get("/api/v1/workbench/history")
    def history(q: str = "", source: str = "", offset: int = 0, limit: int = 25):
        from .research_report import latest_v04_conclusion, snapshot_status
        if offset < 0 or not 1 <= limit <= 100:
            raise ApiError("PAGE_RANGE", "请选择有效的记录页。")
        rows = []
        if source in ("", "daily"):
            for path in manager.root.glob("*/job.json"):
                if path.parent.is_symlink() or path.is_symlink():
                    continue
                j = _read(path)
                rows.append({"source":"daily", "id":j["id"], "title":j.get("name") or "日线研究",
                             "type":j.get("kind","strategy"), "question":j.get("research",{}).get("question"),
                             "note":(j.get("conclusion") or {}).get("text"), "status":j["status"],
                             "created_at":j.get("created_at"), "start":j.get("start"), "end":j.get("end")})
        if source in ("", "v04", "snapshot"):
            conclusions = {}
            if source != "snapshot":
                for note in store.iter_documents("v04_conclusion"):
                    conclusions.setdefault(note["run_id"], []).append(note)
            for kind, bucket in (("v04_run","v04"),("run","snapshot")):
                if source and source != bucket:
                    continue
                for item in store.iter_documents(kind):
                    req = item.get("request") or {}
                    study = req.get("study") or {}
                    question = study.get("question") or item.get("question")
                    strategy = item.get("strategy_id")
                    try:
                        name = store.get_document(strategy).get("name") if strategy else None
                    except KeyError:
                        name = None
                    latest = latest_v04_conclusion(conclusions.get(item["id"], [])) or {}
                    rows.append({"source":bucket, "id":item["id"], "title":question or name or "已保存研究",
                                 "question":question, "note":latest.get("conclusion"), "type":item.get("type") or item.get("run_kind"),
                                 "status":snapshot_status(store,item) if bucket=="snapshot" else item.get("status","completed"), "created_at":item["created_at"],
                                 "start":req.get("start"), "end":req.get("end")})
        if source in ("", "research"):
            from .research_runs import list_runs
            for item in list_runs(store):
                rows.append({**item, "source":"research", "title":item.get("name") or item.get("title") or item.get("question") or "研究记录"})
        if source in ("", "archive"):
            for folder, tag, path in _archives(work):
                summary = _archive_document(path)
                rows.append({"source":"archive", "id":folder+"/"+tag, "title":tag,
                             "created_at":datetime.fromtimestamp(path.stat().st_mtime,timezone.utc).isoformat(),
                             "status":"completed" if summary.get("run_complete") else "incomplete",
                             "start":summary.get("start"), "end":summary.get("end")})
        needle = q.strip().casefold()
        if needle:
            rows = [r for r in rows if any(needle in str(v).casefold() for v in r.values() if v is not None)]
        rows.sort(key=lambda r: (r.get("created_at") or "", r["id"]), reverse=True)
        return {"items":rows[offset:offset+limit], "total":len(rows)}

    def archive_source(folder, tag):
        for f, t, path in _archives(work):
            if (f, t) == (folder, tag):
                return path
        raise ApiError("ARCHIVE_UNKNOWN", "工作目录中找不到这份存档。", 404)

    def archive_files(summary, tag):
        from .research_report import archive_manifest_matches
        directory = summary.parent
        manifest_path = directory / "run_manifest.json"
        manifest = _archive_document(manifest_path) if not manifest_path.is_symlink() else {}
        names = [summary.name, "report-"+tag+".json"]
        if archive_manifest_matches(manifest, tag):
            names.append("run_manifest.json")
            names.extend(f["path"] for f in manifest["files"].values()
                         if isinstance(f,dict) and isinstance(f.get("path"),str)
                         and Path(f["path"]).name==f["path"] and Path(f["path"]).suffix in {".json",".jsonl",".csv"}
                         and not f["path"].startswith("."))
        else:
            names.extend(prefix+"-"+tag+".jsonl" for prefix in
                         ("daily","trades","closed-trades","open-positions","corporate","decisions","execution-outcomes","caps"))
        names = dict.fromkeys(names)
        return [n for n in names if (directory/n).is_file() and not (directory/n).is_symlink()]

    @app.get("/api/v1/workbench/archives/{folder}/{tag}")
    def archive(folder: str, tag: str):
        path = archive_source(folder, tag)
        summary = _archive_document(path)
        files = archive_files(path, tag)
        report = "report-"+tag+".json"
        return {"name":tag, "summary":{k:summary.get(k) for k in ("start","end","sessions","fills","run_complete","failure")},
                "files":files, "metrics":_archive_document(path.parent/report).get("metrics",{}) if report in files else {}}

    @app.get("/api/v1/workbench/archives/{folder}/{tag}/files/{name}")
    def archive_file(folder: str, tag: str, name: str):
        path = archive_source(folder, tag)
        if name not in archive_files(path,tag):
            raise ApiError("ARCHIVE_FILE_UNKNOWN", "该存档未提供这份文件。", 404)
        return FileResponse(path.parent/name, filename=name)
