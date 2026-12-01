"""Download completed migration archives and observations from selected local market data."""
import csv
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat

from fastapi import Query
from starlette.responses import Response, StreamingResponse


EXPORT_FIELDS = ("path", "sha256", "bytes", "file_count", "status")
IMPORT_FIELDS = ("path", "instance_id", "status", "activated", "schedule_enabled", "source_code_matches",
                 "runtime_matches", "exact_replay_available", "imported_at", "archive_sha256", "message")
COLUMNS = "id,kind,status,created_at,updated_at,progress,message,error,result"
ORDER = " ORDER BY created_at DESC,id DESC"
CHUNK = 1024 * 1024


def _open_archive(store, task):
    result = task.get("result") or {}
    if task["kind"] != "export" or task["status"] != "succeeded" or not isinstance(result, dict) or result.get("status") != "completed":
        return None
    if not isinstance(result.get("path"), str) or not re.fullmatch(r"[a-f0-9]{64}", str(result.get("sha256", ""))):
        return None
    path = Path(result["path"])
    if path.parent != store.root / "exports" or not re.fullmatch(r"workspace-[a-f0-9]{32}\.lqw\.zip", path.name):
        return None
    # Keep the same regular file from inspection through transport, including on Windows.
    try:
        if path.resolve(strict=True) != path:
            return None
        expected = path.lstat()
        if (not stat.S_ISREG(expected.st_mode) or type(result.get("bytes")) is not int
                or expected.st_size != result["bytes"]):
            return None
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        try:
            if not os.path.samestat(expected, os.fstat(fd)) or path.resolve(strict=True) != path:
                os.close(fd)
                return None
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _summary(store, row):
    task = dict(row)
    result = json.loads(task["result"]) if task["result"] else None
    fields = EXPORT_FIELDS if task["kind"] == "export" else IMPORT_FIELDS
    task["result"] = {key: result[key] for key in fields if key in result} if isinstance(result, dict) else None
    task["error"] = json.loads(task["error"]) if task["error"] else None
    task["download_url"] = None
    stream = _open_archive(store, task)
    if stream is not None:
        stream.close()
        task["download_url"] = f"/api/v1/migrations/exports/{task['id']}/download"
    return task


class ArchiveDownload(StreamingResponse):
    def __init__(self, stream, result):
        self.archive = stream
        name = Path(result["path"]).name
        super().__init__(iter(lambda: stream.read(CHUNK), b""), media_type="application/zip",
                         headers={"Content-Disposition": f'attachment; filename="{name}"',
                                  "Content-Length": str(result["bytes"])})

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.archive.close()


def attach_routes(app, store):
    from .app import ApiError
    from .research_runs import source_for
    from .research_runs_market import observe, panel_options

    @app.get("/api/v1/workbench/market-csv")
    def market_csv(dataset: str, kind: str, code: str, start: date, end: date):
        if not dataset or kind not in {"stock", "index"}:
            raise ApiError("MARKET_SELECTION", "请选择数据版本以及行情类型。")
        panel = source_for(store, app.state.daily_backtests, dataset)
        first, last = start.isoformat(), end.isoformat()
        if first > last or first < panel["start"] or last > panel["end"]:
            raise ApiError("MARKET_RANGE", "请选择数据版本覆盖范围内的有效起止日期。", 409)
        calendar = panel_options(panel["data_path"])["calendar"]
        dates = [day for day in calendar if first <= day <= last]
        if not dates:
            raise ApiError("MARKET_DAYS", "所选区间内没有交易日。", 409)
        data = observe(panel["data_path"], {"start": dates[0], "end": dates[-1]},
                       [code] if kind == "stock" else [], [code] if kind == "index" else [])
        curve = data["series"][0]
        file = io.StringIO(newline="")
        writer = csv.writer(file)
        writer.writerow(["交易日期", "证券代码", "证券名称",
                         "原始收盘价（元）" if kind == "stock" else "收盘点位（点）", "数据版本"])
        def cell(text):
            value = str(text)
            return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value
        security, name, dataset_name = cell(code), cell(curve["name"]), cell(dataset)
        for point in curve["points"]:
            writer.writerow([point["date"], security, name, point["raw"], dataset_name])
        safe_code = re.sub(r"[^0-9A-Za-z_.-]", "_", code)[:50]
        filename = f"{kind}-{safe_code}-{first}-{last}.csv"
        return Response(file.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                 "X-Row-Count": str(len(dates))})

    @app.get("/api/v1/migrations/tasks")
    def migration_tasks(limit: int = Query(10, ge=1, le=50), offset: int = Query(0, ge=0, le=2**31 - 1)):
        with store.connect() as db:
            rows = db.execute(f"SELECT {COLUMNS} FROM tasks WHERE kind IN ('export','import')" + ORDER +
                              " LIMIT ? OFFSET ?", (limit + 1, offset)).fetchall()
            summaries = [_summary(store, row) for row in rows[:limit]]
            latest = next((task for task in summaries if task["download_url"]), None) if offset == 0 else None
            if latest is None:
                successes = db.execute(f"SELECT {COLUMNS} FROM tasks WHERE kind='export' AND status='succeeded'" + ORDER)
                for row in successes:
                    task = _summary(store, row)
                    if task["download_url"]:
                        latest = task
                        break
        return {"tasks": summaries, "next_offset": offset + limit if len(rows) > limit else None, "latest_export": latest}

    @app.get("/api/v1/migrations/exports/{identity}/download")
    def download(identity: str):
        task = store.task(identity)
        if task["kind"] != "export":
            raise ApiError("EXPORT_NOT_FOUND", "找不到这项备份。", 404)
        if task["status"] != "succeeded":
            raise ApiError("EXPORT_NOT_READY", "这项任务尚未生成可下载的备份。", 409)
        stream = _open_archive(store, task)
        if stream is None:
            raise ApiError("EXPORT_UNAVAILABLE", "工作区中找不到已登记的完整备份，请重新创建。", 404)
        try:
            if hashlib.file_digest(stream, "sha256").hexdigest() != task["result"]["sha256"]:
                raise ApiError("EXPORT_CHANGED", "备份文件与生成时的摘要不符，请重新创建。", 409)
            stream.seek(0)
            return ArchiveDownload(stream, task["result"])
        except BaseException:
            stream.close()
            raise
