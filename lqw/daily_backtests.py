"""Manual daily research jobs backed by the rebuilt, versioned runner."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import uuid
import zipfile

from fastapi import Request
from fastapi.responses import FileResponse

from .contracts import ResearchBlocked
from .v04_strategy import normalize_strategy, normalize_factor
from .v04_research import validate_study

SOURCE = Path(__file__).resolve().parents[1]
RUNNER = SOURCE / "scripts/run_verified_backtest.py"
TEMPLATES = {"bbi": ("BBI 回踩", SOURCE / "audit/rebuild/strategy.json"),
             "ma": ("20 日均线", SOURCE / "audit/examples/price_above_ma.json"),
             "momentum": ("20 日动量", SOURCE / "audit/examples/momentum.json"),
             "python": ("Python 策略", SOURCE / "audit/examples/python_momentum.json")}
ACTIVE = {"queued", "running", "cancelling"}


def now():
    return datetime.now(timezone.utc).isoformat()


def configured_data():
    if os.environ.get("LQW_DAILY_DATA"):
        return Path(os.environ["LQW_DAILY_DATA"]).expanduser().resolve()
    config = SOURCE / ".daily-research.json"
    if config.is_file():
        payload = json.loads(config.read_text(encoding="utf-8"))
        raw_path = payload.get("data_path") or payload.get("data")
        if raw_path:
            path = Path(raw_path).expanduser()
            return (path if path.is_absolute() else config.parent / path).resolve()
    from .precision_bootstrap import resolve_current_panel
    current = resolve_current_panel(SOURCE / "local-data")
    if current is not None:
        return current
    return SOURCE / "local-data/daily"


class DailyBacktests:
    def __init__(self, root, *, data=None, runner=RUNNER, python=None):
        self.root = Path(root) / "daily-backtests"
        self.root.mkdir(parents=True, exist_ok=True)
        self.data = Path(data) if data else configured_data()
        self.runner = Path(runner)
        self.python = python or sys.executable
        self.lock = threading.RLock()
        self.children = {}
        self.closing = threading.Event()
        self.metadata = None
        self.comparison_file = SOURCE / "audit/reference/acceptance-codes.txt"

    def info(self):
        if self.metadata is None and (self.data / "meta.json").is_file():
            self.metadata = json.loads((self.data / "meta.json").read_text())
        meta = self.metadata or {}
        calendar = meta.get("calendar", [])
        known_codes = sorted({row["code"] for row in meta.get("securities", [])})
        comparison = self.comparison_file.read_text().split() if self.comparison_file.is_file() else []
        return {"ready": bool(calendar) and all((self.data / name).is_file() for name in
                                               ("bars.npz", "day_index.npz", "corporate.json")),
                "data_path": str(self.data), "dataset_identity": meta.get("dataset_identity"),
                "calendar": calendar, "securities": len(meta.get("securities", [])),
                "comparison_codes": comparison, "known_codes": known_codes,
                "comparison_covered": sorted(set(comparison).intersection(known_codes)),
                "templates": [{"id": key, "name": name, "definition": json.loads(path.read_text())}
                              for key, (name, path) in TEMPLATES.items()],
                "sample_codes": [code for code in ["601229.SH", "603218.SH", "603717.SH", "002895.SZ"] if code in {row["code"] for row in meta.get("securities", [])}],
                "defaults": {"start": "2018-05-02", "end": "2018-09-28", "cash": "10000000", "profile": "historical"}}

    def directory(self, identity):
        if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{32}", identity):
            raise KeyError(identity)
        directory = self.root / identity
        if not (directory / "job.json").is_file():
            raise KeyError(identity)
        return directory

    def save(self, job):
        path = self.root / job["id"] / "job.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(job, ensure_ascii=False, indent=2))
        temporary.replace(path)

    def status(self, identity):
        with self.lock:
            directory = self.directory(identity)
            job = json.loads((directory / "job.json").read_text())
            output = directory / "result"
            manifest = output / "run_manifest.json"
            if job["status"] in ACTIVE and identity not in self.children:
                complete = self.completed_output(output, job)
                job["status"] = "completed" if complete else "interrupted"
                job["message"] = "结果已保存。" if complete else "上次运行已中断，可从保存点继续或重新运行。"
                self.save(job)
            checkpoint = output / ("resume-inputs.json" if job.get("kind") == "factor" else "checkpoint.json")
            completed_marker = output / ("run_manifest.json" if job.get("kind") == "factor" else "verification.json")
            job["can_resume"] = (job["status"] not in ACTIVE | {"completed"} and checkpoint.is_file()
                                 and not completed_marker.is_file())
            if job.get("kind") != "factor" and checkpoint.is_file():
                saved = json.loads(checkpoint.read_text())
                job["saved_progress"] = {key: saved.get(key) for key in ("date", "sessions")}
            if job.get("kind") == "factor":
                report = output / "factor-report.json"
                if report.is_file() and job["status"] == "completed":
                    result = json.loads(report.read_text())
                    job["factor_result"] = {key: result[key] for key in ("status", "row_count", "diagnostics", "coverage", "label_split", "scope_evidence_missing", "factor_distributions")}
                    job["factor_result"]["coverage"].pop("rows", None)
                    job["downloads"] = ["results.zip", "factor-report.json", "factor-rows.csv", "factor-rows.jsonl", "factor.json", "study.json", "run_manifest.json"]
                    job["result_path"] = str(output)
                progress = output / "progress.json"
                if progress.is_file():
                    job["factor_progress"] = json.loads(progress.read_text())["fraction"]
                if job["status"] == "failed" and (directory / "run.log").is_file():
                    job["error_detail"] = (directory / "run.log").read_text(errors="replace")[-5000:]
                return job
            preflight = output / "preflight-run.json"
            if preflight.is_file():
                quality = json.loads(preflight.read_text())
                job["quality"] = {key: quality[key] for key in ("status", "passed", "blocking_units", "findings", "coverage", "scope_limits")}
                job["downloads"] = ["preflight-run.json"]
            verification = output / "verification.json"
            if verification.is_file():
                job["verification"] = json.loads(verification.read_text())
            if job["status"] == "completed" and job.get("workflow_version") and not self.completed_output(output, job):
                job.update(status="failed", message="结果与核账记录不一致，请复查原始文件。")
                self.save(job)
            job["phase"] = ("核对账目" if (output / "run_manifest.json").is_file() else
                            "执行回测" if preflight.is_file() and job.get("quality", {}).get("passed") else "检查数据")
            progress = output / "daily-run.jsonl"
            if progress.is_file():
                # One compact daily row per session; file is appended by the runner.
                lines = progress.read_text().splitlines()
                if lines:
                    try:
                        row = json.loads(lines[-1])
                        job["progress"] = {"sessions": len(lines), "last_date": row["date"],
                                           "total_sessions": job["total_sessions"]}
                    except (ValueError, KeyError):
                        pass
            report = output / "report-run.json"
            if job["status"] == "completed" and manifest.is_file() and report.is_file():
                result = json.loads(report.read_text())
                job["metrics"] = result["metrics"]
                job["result_path"] = str(output)
                job["downloads"] = ["results.zip"] + [name for name in ("report-run.json", "run_manifest.json", "daily-run.jsonl",
                    "trades-run.jsonl", "closed-trades-run.jsonl", "open-positions-run.jsonl", "corporate-run.jsonl",
                    "resolved-strategy-run.json", "execution-config-run.json", "final-account-run.json",
                    "data-inventory-run.json", "code-inventory-run.json", "market-rules-run.json", "plans-run.json",
                    "preflight-run.json", "verification.json", "decisions-run.jsonl", "execution-outcomes-run.jsonl")
                    if (output / name).is_file()]
            if job["status"] == "failed" and (directory / "run.log").is_file():
                job["error_detail"] = (directory / "run.log").read_text(errors="replace")[-5000:]
            return job

    @staticmethod
    def completed_output(output, job):
        manifest = output / "run_manifest.json"
        report = output / ("factor-report.json" if job.get("kind") == "factor" else "report-run.json")
        if not manifest.is_file() or not report.is_file():
            return False
        try:
            entries = json.loads(manifest.read_text())["files"].values()
            expected = next(item["sha256"] for item in entries if item["path"] == report.name)
            if hashlib.sha256(report.read_bytes()).hexdigest() != expected:
                return False
        except (ValueError, KeyError, StopIteration):
            return False
        if job.get("kind") == "factor":
            return True
        if not job.get("workflow_version"):
            return True  # Existing exploratory runs retain their original identity.
        verification = output / "verification.json"
        if not verification.is_file():
            return False
        try:
            value = json.loads(verification.read_text())
            return (value.get("passed") is True and value.get("manifest_sha256") == hashlib.sha256(manifest.read_bytes()).hexdigest()
                    and json.loads(report.read_text())["summary"]["run_complete"] is True)
        except (ValueError, KeyError):
            return False

    def archive(self, identity):
        with self.lock:
            directory = self.directory(identity)
            output = directory / "result"
            manifest_path = output / "run_manifest.json"
            manifest_bytes = manifest_path.read_bytes()
            manifest = json.loads(manifest_bytes)
            temporary = directory / "results.zip.tmp"
            archive = directory / "results.zip"
            try:
                with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                    bundle.writestr("run_manifest.json", manifest_bytes)
                    job = self.status(identity)
                    bundle.writestr("research-record.json", json.dumps({key: job.get(key) for key in ("id", "created_at", "retry_of", "research", "conclusion", "dataset_identity", "workflow_version")}, ensure_ascii=False, indent=2))
                    if (output / "verification.json").is_file():
                        bundle.write(output / "verification.json", "verification.json")
                    for entry in manifest["files"].values():
                        path = (output / entry["path"]).resolve()
                        if not path.is_relative_to(output.resolve()):
                            raise ValueError("清单包含结果目录之外的文件")
                        content = path.read_bytes()
                        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
                            raise ValueError("结果文件与复核清单不一致：" + entry["path"])
                        bundle.writestr(entry["path"], content)
                temporary.replace(archive)
            except (OSError, KeyError, ValueError) as exc:
                temporary.unlink(missing_ok=True)
                raise ResearchBlocked("daily_archive", "结果包未生成：" + str(exc)) from exc
            return archive

    def list(self):
        return [self.status(path.parent.name) for path in sorted(self.root.glob("*/job.json"),
                                                               key=lambda path: path.stat().st_mtime, reverse=True)][:30]

    def start(self, body, *, identity=None, historical_window=None):
        info = self.info()
        if not info["ready"]:
            raise ResearchBlocked("daily_data_missing", "尚未找到本次真实数据，请检查本地启动配置中的数据目录。")
        start, end = body.get("start"), body.get("end")
        if start not in info["calendar"] or end not in info["calendar"] or start > end:
            raise ResearchBlocked("daily_dates", "请选择数据内的两个交易日，开始日不能晚于结束日。")
        try:
            cash = Decimal(str(body.get("cash")))
            if not cash.is_finite() or cash <= 0:
                raise InvalidOperation()
        except (InvalidOperation, ValueError):
            raise ResearchBlocked("daily_cash", "初始资金请填大于零的金额。") from None
        profile = body.get("profile", "historical")
        if profile not in {"jq", "historical"}:
            raise ResearchBlocked("daily_profile", "请选择聚宽对照口径或历史费用口径。")
        template = body.get("template", "bbi")
        if template == "custom":
            spec = normalize_strategy(body.get("strategy"))
        elif template in TEMPLATES:
            spec = normalize_strategy(json.loads(TEMPLATES[template][1].read_text()))
        else:
            raise ResearchBlocked("daily_template", "请选择已支持的策略或自定义 JSON。")
        universe = body.get("universe", "comparison")
        if universe == "sample":
            codes = info["sample_codes"]
        elif universe == "comparison":
            codes = info["comparison_codes"]
        elif universe == "custom":
            raw = body.get("codes", "")
            if not isinstance(raw, str):
                raise ResearchBlocked("daily_codes", "股票代码请用逗号、空格或换行分隔。")
            codes = sorted(set(filter(None,re.split(r"[\s,，;；]+", raw.strip().upper()))))
        elif universe == "all":
            codes = None
        else:
            raise ResearchBlocked("daily_universe", "请选择示例、对照股票池、全部股票或自选代码。")
        known = {item["code"] for item in self.metadata["securities"]}
        if codes == []:
            raise ResearchBlocked("daily_codes", "所选股票范围没有可用代码，请明确选择本机覆盖的证券。")
        if codes is not None and set(codes) - known:
            raise ResearchBlocked("daily_codes", "股票代码为空或不在当前数据中：" + ", ".join(sorted(set(codes) - known)))
        with self.lock:
            if any(job["status"] in ACTIVE for job in self.list()):
                raise ResearchBlocked("daily_busy", "已有一项回测正在运行，请等它完成或先停止。")
            identity = identity or uuid.uuid4().hex
            directory = self.root / identity
            directory.mkdir()
            (directory / "strategy.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2))
            command = [self.python, "-u", str(self.runner), "--data", str(self.data), "--strategy", str(directory / "strategy.json"),
                       "--start", start, "--end", end, "--cash", str(cash), "--out", str(directory / "result"), "--tag", "run"]
            if historical_window is not None:
                command += ["--research-window", *historical_window]
            if profile == "jq":
                command += ["--jq-parity", "--dividend-tax", "jq", "--quantity-mode", "jq_100"]
            else:
                command += ["--dividend-tax", "none", "--quantity-mode", "native", "--fill-model", "capped", "--participation", "0.05"]
            options = body.get('execution_options') or {}
            for key, allowed in {'fractional_shares': {'require_evidence', 'account_nearest'},
                                 'delisting_policy': {'require_evidence', 'last_close_cash'}}.items():
                if key in options:
                    if options[key] not in allowed:
                        raise ResearchBlocked('daily_execution', '模拟结算选项无效。')
                    command += ['--' + key.replace('_', '-'), options[key]]
            if options.get('rebalance_at_open'):
                command += ['--rebalance-at-open']
            if options.get('history_calendar_window') is not None:
                window = options['history_calendar_window']
                if type(window) is not int or window < 1:
                    raise ResearchBlocked('daily_execution', '历史交易日窗口必须为正整数。')
                command += ['--history-calendar-window', str(window)]
            if codes is not None:
                (directory / "codes.txt").write_text("\n".join(codes) + "\n")
                command += ["--codes-file", str(directory / "codes.txt")]
            job = {"id": identity, "status": "queued", "name": spec["name"], "created_at": now(),
                   "start": start, "end": end, "cash": str(cash), "profile": profile, "universe": universe,
                   "securities": len(codes) if codes is not None else len(known),
                   "total_sessions": sum(start <= day <= end for day in info["calendar"]),
                   "dataset_identity": info["dataset_identity"], "command": command,
                   "workflow_version": "verified-daily-v1", "account_basis": "simulation_not_broker_certification", "research": body.get("research", {}), "execution_options": options}
            self.save(job)
            return self._launch(job, directory)

    def _launch(self, job, directory):
        if self.closing.is_set():
            raise ResearchBlocked("daily_closing", "本地服务正在关闭。重新打开后可继续研究。")
        identity, command = job["id"], job["command"]
        log = (directory / "run.log").open("a" if job.get("resume_count") else "w")
        try:
            popen_kwargs = {"cwd": SOURCE, "stdout": log, "stderr": subprocess.STDOUT}
            if os.name == "posix":
                popen_kwargs["start_new_session"] = True
            child = subprocess.Popen(command, **popen_kwargs)
        except OSError as exc:
            log.close()
            job.update(status="failed", message="回测进程未能启动：" + str(exc), finished_at=now())
            self.save(job)
            return job
        log.close()
        self.children[identity] = child
        job.update(status="running", pid=child.pid, message="正在读取数据和计算。")
        self.save(job)
        threading.Thread(target=self._watch, args=(identity, child), daemon=True).start()
        return job

    def resume(self, identity):
        with self.lock:
            job = self.status(identity)
            if any(item["status"] in ACTIVE for item in self.list()):
                raise ResearchBlocked("daily_busy", "已有研究正在运行，请等待完成或先停止。")
            if not job.get("can_resume"):
                raise ResearchBlocked("daily_resume", "本次运行没有可继续的保存点。")
            job["command"] = [arg for arg in job["command"] if arg != "--resume"] + ["--resume"]
            job["resume_count"] = job.get("resume_count", 0) + 1
            job["resumed_at"] = now()
            for key in ("finished_at", "return_code"):
                job.pop(key, None)
            return self._launch(job, self.directory(identity))

    def retry(self, identity):
        old = self.status(identity)
        if old['status'] in ACTIVE:
            raise ResearchBlocked('daily_busy', '请先停止当前运行。')
        directory = self.directory(identity)
        from copy import copy
        runner = copy(self)
        command = old.get('command', [])
        if '--data' in command:
            runner.data = Path(command[command.index('--data') + 1])
            runner.metadata = None
        if runner.info().get('dataset_identity') != old.get('dataset_identity'):
            raise ResearchBlocked('daily_retry_data', '原始数据版本不可用，无法按原输入重跑。')
        if old.get('kind') == 'factor':
            body = {name: json.loads((directory / (name + '.json')).read_text()) for name in ('factor', 'study')}
            if (directory / 'codes.txt').is_file():
                body['codes'] = (directory / 'codes.txt').read_text()
            job = runner.start_factor(body)
        else:
            body = {key: old[key] for key in ('start', 'end', 'cash', 'profile', 'universe')}
            body.update(template='custom', strategy=json.loads((directory / 'strategy.json').read_text()), research=old.get('research', {}), execution_options=old.get('execution_options', {}))
            if (directory / 'codes.txt').is_file():
                body['universe'] = 'custom'
                body['codes'] = (directory / 'codes.txt').read_text()
            window = None
            if '--research-window' in command:
                pos = command.index('--research-window') + 1
                window = command[pos:pos + 3]
            job = runner.start(body, historical_window=window)
        with self.lock:
            job = json.loads((self.directory(job['id']) / 'job.json').read_text())
            job['retry_of'] = identity
            self.save(job)
        return job
    def start_factor(self, body, *, identity=None):
        info = self.info()
        if not info["ready"]:
            raise ResearchBlocked("factor_data", "请先配置本地历史数据。")
        factor = normalize_factor(body.get("factor"))
        study = validate_study(body.get("study"))
        start, end = study["start_date"], study["end_date"]
        if start not in info["calendar"] or end not in info["calendar"]:
            raise ResearchBlocked("factor_dates", "请选择数据内交易日。")
        codes = None if study["scope"] == "declared_full_shsz" else sorted(set(re.split(r"[\s,，;；]+", str(body.get("codes", "")).strip())))
        known = {item["code"] for item in self.metadata["securities"]}
        if codes == []:
            raise ResearchBlocked("daily_codes", "所选股票范围没有可用代码，请明确选择本机覆盖的证券。")
        if codes is not None and set(codes) - known:
            raise ResearchBlocked("factor_codes", "局部研究须填写数据内的股票代码。")
        with self.lock:
            if any(job["status"] in ACTIVE for job in self.list()):
                raise ResearchBlocked("daily_busy", "已有研究正在运行，请等待完成或先停止。")
            identity = identity or uuid.uuid4().hex
            directory = self.root / identity
            directory.mkdir()
            for name, value in (("factor", factor), ("study", study)):
                (directory / (name + ".json")).write_text(json.dumps(value, ensure_ascii=False, indent=2))
            command = [self.python, "-u", str(SOURCE / "scripts/run_factor_study.py"), "--data", str(self.data),
                       "--factor", str(directory / "factor.json"), "--study", str(directory / "study.json"), "--out", str(directory / "result")]
            if codes is not None:
                (directory / "codes.txt").write_text("\n".join(codes) + "\n")
                command += ["--codes-file", str(directory / "codes.txt")]
            job = {"id": identity, "kind": "factor", "status": "queued", "name": factor.get("name", factor["kind"]) + " · 因子研究",
                   "created_at": now(), "start": start, "end": end, "securities": len(codes) if codes else len(known),
                   "total_sessions": sum(start <= day <= end for day in info["calendar"]), "command": command,
                   "dataset_identity": info["dataset_identity"], "workflow_version": "compact-factor-v1"}
            self.save(job)
            return self._launch(job, directory)

    def _watch(self, identity, child):
        code = child.wait()
        with self.lock:
            directory = self.directory(identity)
            job = json.loads((directory / "job.json").read_text())
            complete = self.completed_output(directory / "result", job)
            if job["status"] == "cancelling":
                job.update(status="cancelled", message="已停止。")
            elif code == 0 and complete:
                job.update(status="completed", message="回测完成，原始结果已保存。")
            elif (directory / "result/preflight-run.json").is_file() and not json.loads((directory / "result/preflight-run.json").read_text())["passed"]:
                job.update(status="blocked", message="数据检查发现缺项，请查看明细；本次没有生成收益结论。")
            else:
                job.update(status="failed", message="回测或独立核账未完成，请查看运行信息。")
            job.update(return_code=code, finished_at=now())
            self.save(job)
            self.children.pop(identity, None)

    def cancel(self, identity):
        with self.lock:
            job = self.status(identity)
            child = self.children.get(identity)
            if child is not None and child.poll() is None:
                job.update(status="cancelling", message="正在停止。")
                self.save(job)
                try:
                    if os.name == "posix" and hasattr(os, "killpg"):
                        os.killpg(child.pid, signal.SIGTERM)
                    else:
                        child.terminate()
                except ProcessLookupError:
                    pass
            return job

    def close(self):
        self.closing.set()
        for identity in list(self.children):
            self.cancel(identity)


def attach_routes(app, store, *, data=None):
    from .app import payload
    manager = DailyBacktests(store.root, data=data)
    app.state.daily_backtests = manager

    @app.get("/api/v1/daily-backtests")
    def state():
        return {"info": manager.info(), "runs": manager.list()}

    @app.post("/api/v1/daily-backtests")
    async def start(request: Request):
        body = await payload(request, allowed={"template", "strategy", "start", "end", "cash", "profile", "universe", "codes", "research"})
        return manager.start(body)

    @app.post('/api/v1/daily-backtests/{identity}/retry')
    async def retry(identity: str, request: Request):
        await payload(request, allowed=set())
        return manager.retry(identity)

    @app.post('/api/v1/daily-backtests/{identity}/resume')
    async def resume(identity: str, request: Request):
        await payload(request, allowed=set())
        return manager.resume(identity)

    @app.get('/api/v1/daily-backtests/{identity}/trace')
    def detail_day(identity: str, day: str):
        from .daily_trace import trace
        job = manager.status(identity)
        if job['status'] != 'completed' or job.get('kind') == 'factor':
            raise ResearchBlocked('daily_trace', '请选择已完成的策略回测。')
        return trace(manager.directory(identity) / 'result', day)

    @app.get('/api/v1/daily-backtests/{identity}/chart-securities')
    def chart_securities(identity: str):
        from .daily_chart import context, catalog
        job = manager.status(identity)
        if job['status'] != 'completed':
            raise ResearchBlocked('daily_chart', '请选择已完成的研究。')
        _, meta, _ = context(manager.directory(identity) / 'result', job, manager.data)
        return {'securities': catalog(meta)}

    @app.get('/api/v1/daily-backtests/{identity}/chart')
    def chart(identity: str, security_id: str, basis: str = 'raw'):
        from .daily_chart import chart
        job = manager.status(identity)
        if job['status'] != 'completed':
            raise ResearchBlocked('daily_chart', '请选择已完成的研究。')
        return chart(manager.directory(identity) / 'result', job, manager.data, security_id, basis)

    @app.post('/api/v1/daily-backtests/{identity}/conclusion')
    async def conclusion(identity: str, request: Request):
        body = await payload(request, allowed={'text'})
        if not isinstance(body.get('text'), str):
            raise ResearchBlocked('daily_conclusion', '请填写研究结论。')
        with manager.lock:
            job = json.loads((manager.directory(identity) / 'job.json').read_text())
            job['conclusion'] = {'text': body['text'], 'saved_at': now()}
            manager.save(job)
        return job

    @app.post("/api/v1/daily-comparison")
    async def comparison(request: Request):
        from .daily_comparison import compare
        body = await payload(request, allowed={"left", "right"})
        jobs = [manager.status(body[key]) for key in ("left", "right")]
        if any(job["status"] != "completed" or job.get("kind") == "factor" for job in jobs):
            raise ResearchBlocked("comparison_incomplete", "请选择两项已完成的策略回测。")
        return compare(*(manager.directory(job["id"]) / "result" for job in jobs))

    @app.post("/api/v1/daily-factor-studies")
    async def start_factor(request: Request):
        body = await payload(request, allowed={"factor", "study", "codes"})
        return manager.start_factor(body)

    @app.get("/api/v1/daily-backtests/{identity}")
    def detail(identity: str):
        return manager.status(identity)

    @app.get("/api/v1/daily-backtests/{identity}/curve")
    def curve(identity: str):
        if manager.status(identity)["status"] != "completed":
            return {"rows": []}
        path = manager.directory(identity) / "result/daily-run.jsonl"
        return {"rows": [{"date": row["date"], "equity": row.get("equity")}
                         for line in path.read_text().splitlines() if (row := json.loads(line))]}

    @app.post("/api/v1/daily-backtests/{identity}/cancel")
    async def cancel(identity: str, request: Request):
        await payload(request, allowed=set())
        return manager.cancel(identity)

    @app.get("/api/v1/daily-backtests/{identity}/files/{filename}")
    def download(identity: str, filename: str):
        job = manager.status(identity)
        if filename not in job.get("downloads", []):
            raise KeyError(filename)
        if filename == "results.zip":
            return FileResponse(manager.archive(identity), filename=f"daily-backtest-{identity[:8]}.zip")
        return FileResponse(manager.directory(identity) / "result" / filename, filename=filename)
