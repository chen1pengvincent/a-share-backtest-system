"""Export one saved study, retaining its frozen inputs, accounting evidence and conclusions."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
import csv
import hashlib
import html
import io
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np

from .contracts import ResearchBlocked
from .daily_chart import checked_hash, metadata, stamp
from .research_runs import panel_list
from .workbench_exports import ArchiveDownload


TYPES = {"factor": "独立因子研究", "strategy": "策略回测", "combo": "组合回测", "macro": "宏观时段观察"}
SNAPSHOT_TYPES = {"backtest": "快照策略回测", "macro_compare": "快照宏观对照",
                  "research": "快照统计比较", "rolling": "快照滚动验证",
                  "labels": "快照标签研究", "replay": "快照复算验证"}
ROLES = {"base": "基础策略", "factor_strategy": "策略加因子", "with_macro": "策略加因子和宏观时段", "factor": "独立因子"}
STATUS = {"completed": "已完成", "succeeded": "已完成", "blocked": "预检阻断", "failed": "失败",
          "interrupted": "已中断", "cancelled": "已停止", "not_started": "尚未执行", "incomplete": "未完整结束",
          "partial": "部分完成", "unknown": "状态未记录"}


def blocked(message):
    raise ResearchBlocked("research_report", message)


def json_file(path):
    if path.is_symlink():
        blocked("原件路径已改变，请核对这次研究的保存目录。")
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def save_json(z, name, data):
    z.writestr(name, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def latest_v04_conclusion(conclusions):
    # Each revision lists all prior revisions. The clock alone cannot order two saves within one second.
    return max(conclusions, key=lambda row: (len(row.get("previous_conclusions") or []),
               row.get("recorded_at") or row.get("created_at") or "", row["id"]), default=None)


def snapshot_status(store, doc):
    result_status = (doc.get("result") or {}).get("status")
    if result_status or doc.get("status"):
        return result_status or doc["status"]
    if doc.get("task_id"):
        try:
            return store.task(doc["task_id"])["status"]
        except KeyError:
            pass
    return "unknown"


def archive_manifest_matches(manifest, tag):
    if not isinstance(manifest, dict) or manifest.get("tag") != tag:
        return False
    files = manifest.get("files")
    summary = files.get("summary") if isinstance(files, dict) else None
    return isinstance(summary, dict) and summary.get("path") == f"summary-{tag}.json"


def copy_evidence(z, prefix, output, *, archive_tag=None, job_verification=False):
    """Hash the same bytes put in the report. No paths are accepted from the client."""
    manifest_path = output / "run_manifest.json"
    if not manifest_path.is_file() and archive_tag is None:
        return {}
    if not manifest_path.is_file():
        blocked("历史运行清单已丢失，请恢复原存档。")
    if manifest_path.is_symlink():
        blocked("原始运行清单位置已改变。")
    raw_manifest = manifest_path.read_bytes()
    manifest = json.loads(raw_manifest)
    if archive_tag is not None and not archive_manifest_matches(manifest, archive_tag):
        blocked("当前清单与所选历史运行标签不匹配，请恢复该次运行保存的原始清单。")
    z.writestr(prefix + "/原始文件/run_manifest.json", raw_manifest)
    for entry in manifest["files"].values():
        name = entry["path"]
        if Path(name).name != name or name.startswith(".") or Path(name).suffix not in {".json", ".jsonl", ".csv"}:
            blocked("原始清单含有无法归入这次运行的文件名。")
        src = output / name
        if not src.is_file() or src.is_symlink():
            blocked("运行清单中的原件缺失或已更换：" + name)
        digest = hashlib.sha256()
        with src.open("rb") as source, z.open(prefix + "/原始文件/" + name, "w", force_zip64=True) as target:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
                target.write(chunk)
        if digest.hexdigest() != entry["sha256"]:
            blocked("文件与这次运行的冻结版本不一致，请核对原件：" + name)
    verify = output / "verification.json"
    if job_verification and verify.is_file() and not verify.is_symlink() and "verification.json" not in {x["path"] for x in manifest["files"].values()}:
        z.write(verify, prefix + "/原始文件/verification.json")
    return manifest


def source_record(store, runs, manager, work, source, identity):
    if source == "research":
        row = runs.detail(identity)
        if row["status"] == "completed":
            for arm in row["children"]:
                if arm["status"] == "not_started":
                    arm["status"] = "evidence_missing"
        return row
    if source == "daily":
        if (manager.root / identity).parent != manager.root or (manager.root / identity).is_symlink():
            blocked("请选择工作区内保存的日线研究。")
        return manager.status(identity)
    if source == "archive":
        from .workbench_overview import _archives
        for folder, tag, path in _archives(work):
            if folder + "/" + tag == identity:
                try:
                    manifest = json_file(path.parent / "run_manifest.json")
                    if not archive_manifest_matches(manifest, tag):
                        blocked("当前清单与所选历史运行标签不匹配，请恢复该次运行保存的原始清单。")
                    raw = path.read_bytes()
                    if hashlib.sha256(raw).hexdigest() != manifest["files"]["summary"].get("sha256"):
                        blocked("历史运行摘要与冻结清单不一致，请核对原件：" + path.name)
                    data = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError, FileNotFoundError):
                    blocked("所选历史运行的摘要或清单缺失、无法读取，请恢复原存档。")
                return {**data, "id": identity, "name": tag, "type": "strategy",
                        "status": "completed" if data.get("run_complete") else "incomplete",
                        "_directory": path.parent, "_tag": tag}
        raise KeyError(identity)
    if source == "v04":
        from .v04_service import read_run
        return read_run(store, identity)
    if source == "snapshot":
        doc = store.get_document(identity)
        if doc["kind"] == "run":
            return doc
    raise KeyError(identity)


def format_metric(value, percentage=False):
    if value is None:
        return "未记录"
    n = Decimal(str(value))
    return f"{n*100:.2f}%" if percentage else f"{n:,.2f}"


def save_market_rows(z, root, sids, start, end):
    """Read fixed-point prices and volumes from the original, hash-matched panel."""
    meta = metadata(stamp(root / "meta.json"))
    calendar, securities = meta["calendar"], meta["securities"]
    selected = [i for i,s in enumerate(securities) if s.get("security_id") in sids]
    valid_days = [i for i,d in enumerate(calendar) if start <= d <= end]
    if not selected or not valid_days:
        return 0
    columns = ("open","high","low","close","volume","amount")
    def safe_cell(value):
        text = str(value or "")
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text

    catalogue = io.StringIO(newline="")
    writer = csv.writer(catalogue)
    writer.writerow(["证券代码", "证券名称（版本名录）", "证券标识", "市场", "板块", "上市日期", "退市日期", "其他登记名称", "数据版本"])
    for i in selected:
        sec = securities[i]
        writer.writerow([safe_cell(sec.get(k)) for k in ("code", "name", "security_id", "market", "board", "list_date", "delist_date")] +
                        [safe_cell("、".join(sec.get("aliases") or [])), safe_cell(meta.get("dataset_identity"))])
    z.writestr("股票详情/股票资料.csv", catalogue.getvalue().encode("utf-8-sig"))
    path = "股票详情/区间日线行情.csv"
    with np.load(root/"bars.npz", allow_pickle=False) as arrays, z.open(path, "w", force_zip64=True) as entry:
        ordinals, days = arrays["sid"], arrays["date"]
        mask = np.isin(ordinals, selected) & (days >= valid_days[0]) & (days <= valid_days[-1])
        if "has_bar" in arrays.files:
            mask &= arrays["has_bar"].astype(bool)
        rows = np.flatnonzero(mask)
        values = {k:arrays[k][rows] for k in columns if k in arrays.files}
        suspended = arrays["suspended"][rows] if "suspended" in arrays.files else None
        with io.TextIOWrapper(entry, encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["交易日期","证券代码","证券名称（版本名录）","证券标识","原始开盘价（元）","原始最高价（元）","原始最低价（元）","原始收盘价（元）","成交量（股）","成交额（元）","停牌状态"])
            for j,i in enumerate(rows):
                sec = securities[int(ordinals[i])]
                cells = []
                for k in columns:
                    v = int(values[k][j]) if k in values else -1
                    cells.append(format(Decimal(v).scaleb(-4), "f") if (v >= 0 if k in {"volume","amount"} else v > 0) else "")
                name = safe_cell(sec.get("name"))
                halted = int(suspended[j]) if suspended is not None else -1
                writer.writerow([calendar[int(days[i])],sec["code"],name,sec["security_id"],*cells,{0:"否",1:"是"}.get(halted,"")])
    return len(rows)


def html_index(report, files):
    esc = lambda value: html.escape(str(value), quote=True)
    title = esc(report["title"])
    def link(name, show_folder=False):
        description = report.get("file_descriptions", {}).get(name)
        filename = esc(name if show_folder else Path(name).name)
        label = esc(description) + " <small>（" + filename + "）</small>" if description else filename
        return '<a href="'+quote(name, safe="/")+'">'+label+'</a>'
    sections = []
    for group in report["sections"]:
        paths = group["files"]
        if paths:
            filenames = Counter(Path(p).name for p in paths)
            sections.append("<section><h2>"+esc(group["title"])+"</h2><ul>"+
                            "".join("<li>"+link(p, filenames[Path(p).name] > 1)+"</li>" for p in paths)+"</ul></section>")
    facts = "".join("<dt>"+esc(k)+"</dt><dd>"+esc(v)+"</dd>" for k,v in report["facts"].items() if v)
    comparison = ""
    if report["metrics"]:
        rows = []
        for group, m in report["metrics"].items():
            rows.append([group, str(m.get("fills") if m.get("fills") is not None else "未记录"),
                         format_metric(m.get("initial")), format_metric(m.get("final")),
                         format_metric(m.get("total_return"),True), format_metric(m.get("max_drawdown"),True)])
        comparison = "<section><h2>回测结果</h2><div class='table'><table><thead><tr>"+ "".join("<th>"+s+"</th>" for s in
            ("研究组","模拟成交笔数","期初资金（元）","期末资产（元）","区间收益","最大回撤"))+"</tr></thead><tbody>"+ "".join(
            "<tr>"+"".join("<td>"+esc(c)+"</td>" for c in row)+"</tr>" for row in rows)+"</tbody></table></div></section>"
    if report.get("observations"):
        rows = []
        for curve in report["observations"]:
            rows.append("<tr>" + "".join("<td>"+esc(x)+"</td>" for x in (
                curve.get("name") or curve["code"], curve.get("unit") or "", curve.get("start_value") or "缺行情",
                curve.get("end_value") or "缺行情", format_metric(curve.get("change"), True)))+"</tr>")
        comparison += ("<section><h2>时段表现</h2><div class='table'><table><thead><tr><th>观察标的</th>"
                       "<th>单位</th><th>期初</th><th>期末</th><th>区间涨跌</th></tr></thead><tbody>"+"".join(rows)+"</tbody></table></div></section>")
    raw = [p for p in files if "/原始文件/" in p]
    originals = "<details><summary>查看冻结原件（"+str(len(raw))+" 份）</summary><ul>"+ "".join("<li>"+link(p)+"</li>" for p in raw)+"</ul></details>" if raw else ""
    notes = "".join("<li>"+esc(n)+"</li>" for n in dict.fromkeys(report["notes"]) if n)
    return ("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>"""+title+""" · 研究报告</title><style>
body{font:16px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;color:#213c32;background:#fafbf7;max-width:920px;margin:2rem auto;padding:0 1.2rem}
h1{line-height:1.25;margin:.35rem 0}h2{font-size:1.18rem;margin:1.25rem 0 .4rem}header{border-bottom:3px solid #216149;padding-bottom:1rem}
dt{color:#53665a}dl{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:.25rem 1rem}dd{margin:0;overflow-wrap:anywhere}
a{color:#165d45;text-underline-offset:.15em}li{overflow-wrap:anywhere}ul{padding-left:1.35rem}small{color:#52665a}
table{border-collapse:collapse;font-variant-numeric:tabular-nums;width:100%}.table{overflow:auto}td,th{text-align:left;white-space:nowrap;border-bottom:1px solid #cfddcf;padding:.4rem .6rem}details{margin:1rem 0}summary{cursor:pointer}
</style><header><small>知衡研究工作台 · 本地研究报告</small><h1>"""+title+"</h1><dl>"+facts+"</dl></header>"+
        comparison+"<section><h2>研究结论</h2><p>"+esc(report["conclusion"] or "本次运行尚未保存研究结论。").replace("\n","<br>")+"</p></section>"+
        "".join(sections)+("<section><h2>资料范围与缺项</h2><ul>"+notes+"</ul></section>" if notes else "")+
        originals+"</html>")


def make_report(z, store, manager, runs, work, source, identity):
    from .research_report_definitions import write_definitions
    from .research_report_observations import write_observation_evidence
    from .research_report_trades import write_trading_evidence
    record = source_record(store, runs, manager, work, source, identity)
    status = snapshot_status(store, record) if source == "snapshot" else record.get("status") or "unknown"
    if status in {"queued","pending","running","cancelling"}:
        blocked("这次研究仍在运行。完成或停止后即可导出已保存的结果。")
    config = record.get("config") or record.get("request") or record.get("research") or {}
    study = config.get("study") or {}
    kind = record.get("run_kind") if source == "snapshot" else record.get("type") or record.get("kind")
    panel = record.get("panel") or {}
    title = record.get("name") or study.get("question") or config.get("question") or record.get("question") or identity
    coverage = (record.get("result") or {}).get("coverage") or {} if source == "snapshot" else {}
    first = record.get("start") or config.get("start") or study.get("start_date") or coverage.get("start_date")
    last = record.get("end") or config.get("end") or study.get("end_date") or coverage.get("end_date")
    conclusion = record.get("conclusion")
    if isinstance(conclusion,dict):
        conclusion = conclusion.get("text")
    if not conclusion and isinstance(record.get("result"),dict):
        conclusion = record["result"].get("conclusion")
    revisions = []
    if source == "v04":
        revisions = [d for d in store.iter_documents("v04_conclusion") if d.get("run_id") == identity]
        if latest := latest_v04_conclusion(revisions):
            conclusion = latest["conclusion"]
    study_type = (SNAPSHOT_TYPES.get(kind, "快照研究") if source == "snapshot" else
                  TYPES.get(kind, {"archive":"历史策略回测", "v04":"研究报告", "daily":"日线研究"}.get(source,kind)))
    report = {"title":title, "facts":{"研究类型":study_type,
             "运行状态":STATUS.get(status,status), "研究区间":f"{first} 至 {last}" if first and last else None,
             "研究问题":config.get("question") or study.get("question"), "假设":config.get("hypothesis") or study.get("hypothesis"),
             "行情版本":panel.get("dataset_identity") or record.get("dataset_identity"),
             "研究记录编号":identity}, "metrics":{}, "conclusion":conclusion, "notes":[], "sections":[]}
    if status in {"blocked", "interrupted", "partial", "incomplete", "failed", "cancelled"}:
        report["partial"] = True
        report["notes"].append("运行状态为「" + STATUS.get(status, status) + "」，本报告收录截至该状态已保存的结果。")
    if record.get("observation"):
        report["observations"] = [{k:curve.get(k) for k in ("name","unit","code","start_value","end_value","change")}
                                  for curve in record["observation"].get("series",[])]
    if panel.get("evidence_kind")=="synthetic":
        report["notes"].append("本次使用合成练习行情。")
    safe_record = {k:v for k,v in record.items() if not k.startswith("_") and k!="command"}
    save_json(z,"研究记录.json",safe_record)
    def section(name, paths):
        if paths:
            report["sections"].append({"title":name, "files":list(paths)})
    def evidence(section_name, output):
        section(section_name,[f["path"] for f in output["files"]])
        if output.get("partial"):
            report["partial"] = True
        for item in output["files"]:
            if item.get("description"):
                report.setdefault("file_descriptions", {})[item["path"]] = item["description"]
        report["notes"].extend(output.get("notes",[]))
    if revisions:
        path = "研究结论/已保存的结论与依据.json"
        save_json(z, path, {"latest_id": latest["id"], "revisions": revisions})
        section("研究结论与历次依据", [path])
    if source == "snapshot" and status == "blocked":
        reason = record["result"].get("message") or record["result"].get("reason")
        if reason:
            report["notes"].append("研究受阻原因：" + str(reason))
    if source in {"research","v04","snapshot"}:
        evidence("冻结定义与代码",write_definitions(z,"定义与代码",store=store,record=record))
    if source in {"v04","snapshot"} or kind=="macro":
        data = write_observation_evidence(z,store,kind if kind=="macro" and source=="research" else source,record,prefix="研究明细")
        evidence("研究与股票明细",data)
    groups = []
    if source=="archive":
        groups.append(("历史回测",None,record["_directory"],record["_tag"],"strategy"))
    elif source=="daily":
        directory = manager.directory(identity)
        groups.append(("日线研究",directory,directory/"result","run",record.get("kind") or "strategy"))
    elif source=="research":
        for arm in record["children"]:
            if arm.get("status") == "evidence_missing":
                name = ROLES.get(arm["role"], arm["role"])
                report["partial"] = True
                report["notes"].append(f"{name}已随本次研究完成，当前工作区缺少该组的任务目录与结果原件。"
                                       "恢复原工作区中的 daily-backtests/" + arm["id"] + " 后可导出该组结果。")
                continue
            if arm.get("status")=="not_started":
                report["notes"].append(ROLES.get(arm["role"],arm["role"])+"未找到已保存的任务记录，无法确认是否启动。")
                continue
            directory=manager.directory(arm["id"])
            groups.append((ROLES.get(arm["role"],"研究组"),directory,directory/"result","run",arm.get("kind") or kind))
    available = panel_list(store,manager) if groups else []
    originals = [(Path(p["data_path"]),p["id"]) for p in available]
    if panel.get("id"):
        originals.sort(key=lambda item: item[1]!=panel["id"])
    quote_sets = {}
    for name, job, directory, tag, group_kind in groups:
        if directory.is_symlink() or job and job.is_symlink():
            blocked("这次运行的结果目录已改变。")
        prefix = "研究组/"+name
        manifest = copy_evidence(z,prefix,directory,archive_tag=tag if source=="archive" else None,
                                 job_verification=job is not None)
        evidence(name+" · 实际计算定义",write_definitions(z,prefix+"/计算定义",store=store,record=record,job_dir=job,output_dir=directory,tag=tag))
        if not manifest:
            report["partial"] = True
            report["notes"].append(name+"未保存完整的运行清单，请结合运行状态阅读已有材料。")
        check = directory / ("preflight-"+tag+".json")
        if check.is_file() and not check.is_symlink() and prefix+"/原始文件/"+check.name not in z.namelist():
            z.write(check,prefix+"/预检报告.json")
            section(name+" · 运行预检",[prefix+"/预检报告.json"])
        hashes = manifest.get("input_sha256") or {}
        inventory = directory/("data-inventory-"+tag+".json")
        if inventory.is_file() and not inventory.is_symlink() and manifest:
            if (manifest.get("files", {}).get("data_inventory") or {}).get("path") == inventory.name:
                hashes = {e["path"]:e["sha256"] for e in json_file(inventory)}
        matched = next((p for p,_ in originals if (p/"meta.json").is_file() and
                        hashes.get("meta.json")==checked_hash(stamp(p/"meta.json"))),None)
        if group_kind == "factor":
            observed=write_observation_evidence(z,store,"factor",record,result_dir=directory,prefix=prefix+"/因子明细")
            evidence(name+" · 逐股因子结果",observed)
            ids=observed.get("security_ids",[])
            factor_report = directory / "factor-report.json"
            if factor_report.is_file():
                saved = json_file(factor_report)
                diagnostic = saved.get("diagnostics") or {}
                report["facts"].update({"逐股观察数": str(saved.get("row_count", "未记录")),
                                        "日均秩相关（Rank IC）": str(diagnostic["mean_rank_ic"]) if diagnostic.get("mean_rank_ic") is not None else "未记录",
                                        "可计算秩相关的交易日数": str(diagnostic.get("valid_ic_dates", "未记录"))})
        elif manifest:
            trades=write_trading_evidence(z,prefix+"/交易与股票",directory,tag=tag,panel_dir=matched)
            section(name+" · 模拟交割、账本与股票",trades["files"].values())
            ids=trades.get("security_ids",[])
            if traded := trades.get("counts"):
                report.setdefault("counts", {})[name] = traded
            report["notes"].extend(trades.get("notes",[]))
            if trades.get("missing_sources"):
                report["partial"] = True
                report["notes"].append(name+"缺少原件："+"、".join(trades["missing_sources"]))
            performance=directory/("report-"+tag+".json")
            if (manifest.get("files", {}).get("report") or {}).get("path") == performance.name:
                result=json_file(performance)
                report["metrics"][name]={**(result.get("metrics") or {}),"fills":result.get("summary",{}).get("fills")}
        else:
            ids=[]
        if ids and matched and first and last and (matched/"bars.npz").is_file() and checked_hash(stamp(matched/"bars.npz"))==hashes.get("bars.npz"):
            quote_sets.setdefault(matched,set()).update(ids)
        elif ids:
            report["notes"].append(name+"无法找到与当时指纹相同的原始行情底座，股票明细仅收录运行原件中保存的数据。")
    # Comparison arms normally share one frozen input; never combine different versions into one price table.
    if len(quote_sets)==1:
        root,sids=next(iter(quote_sets.items()))
        count = save_market_rows(z,root,sids,first,last)
        if "股票详情/股票资料.csv" in z.namelist():
            report["facts"]["行情版本"] = metadata(stamp(root/"meta.json")).get("dataset_identity")
            report["facts"]["相关股票行情"] = f"{len(sids)} 只证券，{count:,} 条已保存日线"
            section("相关股票的资料与原始行情",["股票详情/股票资料.csv","股票详情/区间日线行情.csv"])
    elif len(quote_sets)>1:
        report["notes"].append("各组的冻结行情不同，未合并生成跨版本行情表。")
    section("研究参数、版本和结论",["研究记录.json"])
    if report.get("partial"):
        report["facts"]["报告资料"] = "部分资料，缺失项目见资料范围与缺项"
    save_json(z,"报告目录.json",report)
    z.writestr("研究报告.html",html_index(report,z.namelist()).encode())
    return report


def attach_routes(app,store,work):
    from .app import ApiError
    @app.get("/api/v1/workbench/research-report")
    def download(source:str, identity:str):
        if source not in {"research","daily","archive","v04","snapshot"} or not identity:
            raise ApiError("REPORT_SELECTION","请选择要导出的研究记录。")
        stream=tempfile.TemporaryFile()
        try:
            with ZipFile(stream,"w",compression=ZIP_DEFLATED,compresslevel=4,allowZip64=True) as z:
                report=make_report(z,store,app.state.daily_backtests,app.state.research_runs,work,source,identity)
            size=stream.tell()
            stream.seek(0)
            suffix = "_研究报告（部分资料）.zip" if report.get("partial") else "_完整研究报告.zip"
            name=re.sub(r'[/\\|:*?"<>\x00-\x1f]',"_",str(report["title"]))[:80]+suffix
            response=ArchiveDownload(stream,{"path":"research-report.zip","bytes":size})
            response.headers["content-disposition"]="attachment; filename=research-report.zip; filename*=UTF-8''"+quote(name,safe="")
            return response
        except BaseException:
            stream.close()
            raise
