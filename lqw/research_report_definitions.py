"""Export immutable research definitions and their source text without loading user code."""
from hashlib import sha256
import json
import os
import subprocess
from pathlib import Path, PurePosixPath

from .research_assets import resolve_asset
from .store import StoreError, digest


SOURCE = Path(__file__).resolve().parents[1]
CALCULATORS = ("lqw/v04_strategy.py", "audit/rebuild/strategy_adapter.py", "lqw/factors.py", "lqw/strategies.py")
FILE_ERRORS = (OSError, ValueError, TypeError, KeyError)


def _calculator_bytes(name, expected):
    """Resolve only known calculator paths in this checkout, without fetching missing Git objects."""
    if name not in CALCULATORS:
        return None, None
    path = SOURCE / name
    try:
        content = path.read_bytes() if path.is_file() and not path.is_symlink() else None
    except OSError:
        content = None
    if content is not None and sha256(content).hexdigest() == expected:
        return content, "工作区文件"
    # A package extracted into a parent repository must not use that repository's HEAD.
    if not (SOURCE / ".git").exists():
        return None, None
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(["git", "--no-pager", "--no-replace-objects", "show", "--no-color",
                                 "--no-ext-diff", "--no-textconv", "HEAD:" + name], cwd=SOURCE, env=environment,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    if result.returncode == 0 and sha256(result.stdout).hexdigest() == expected:
        return result.stdout, "本机 Git HEAD"
    return None, None


def _json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def _read(folder, name):
    path = folder / name
    if folder.is_symlink() or path.is_symlink():
        raise ValueError(f"{name} 是符号链接，未作为冻结原件")
    return path.read_bytes()


def _checked(folder, name, manifest):
    raw = _read(folder, name)
    if manifest is not None:
        entries = [x for x in manifest["files"].values() if isinstance(x, dict) and x.get("path") == name]
        if len(entries) != 1 or entries[0].get("sha256") != sha256(raw).hexdigest():
            raise ValueError(f"{name} 未通过本次运行的文件摘要校验")
    value = json.loads(raw)
    return value, raw


def _expression(definition, role):
    """Notation for the declared DSL. Archived implementation bytes carry separate provenance."""
    kind = definition.get("kind")
    n = definition.get("window", definition.get("lookback"))
    if role == "strategy":
        entry = definition.get("entry") or {}
        window, threshold = entry.get("window"), entry.get("threshold")
        if window is not None and threshold is not None:
            if kind == "momentum":
                return f"基础入场判断：P[t] / P[t-{window}] - 1 > {threshold}"
            if kind == "price_above_ma":
                return f"基础入场判断：P[t] / mean(P[t-{window}+1 … t]) - 1 > {threshold}"
        if kind == "bbi_pullback" and entry.get("j_threshold") is not None:
            return f"基础入场判断：BBI = (MA3 + MA6 + MA12 + MA24) / 4；BBI > MA60 且 J < {entry['j_threshold']}"
    if role == "factor":
        if kind == "field":
            return f"读取当日字段 {definition.get('field')}。"
        if n is None:
            return None
        return {
            "momentum": f"P[t] / P[t-{n}] - 1",
            "ma_gap": f"P[t] / mean(P[t-{n}+1 … t]) - 1",
            "moving_average_gap": f"P[t] / mean(P[t-{n}+1 … t]) - 1",
            "volatility": f"r[i] = P[i] / P[i-1] - 1；取最近 {n} 个收益的样本标准差（分母 {n} - 1）。",
            "volume_ratio": f"V[t] / mean(V[t-{n} … t-1])",
        }.get(kind)
    return None


class _Definitions:
    def __init__(self, archive, prefix, store, record):
        self.archive = archive
        self.prefix = prefix
        self.store = store
        self.record = record
        self.files = []
        self.entries = []
        self.notes = []
        self.implementations = {}
        self.registration = False

    def file(self, name, raw, description):
        path = f"{self.prefix}/{name}" if self.prefix else name
        self.archive.writestr(path, raw)
        self.files.append({"path": path, "description": description, "sha256": sha256(raw).hexdigest()})
        return path

    def note(self, message):
        if message not in self.notes:
            self.notes.append(message)

    def definition(self, role, spec, origin, *, identity=None, name=None, version=None, raw=None, bindings=None):
        if not isinstance(spec, dict):
            self.note(origin + " 缺少可读取的结构化定义。")
            return
        number = len(self.entries) + 1
        base = f"{number:02d}-{role}"
        entry = {"role": role, "name": name or spec.get("name") or spec.get("id") or role,
                 "source": origin, "id": identity, "kind": spec.get("kind"), "version": version or spec.get("version"),
                 "definition_sha256": digest(spec)}
        self.entries.append(entry)
        entry["path"] = self.file(base + ".json", raw if raw is not None else _json(spec), entry["name"] + " · 完整定义")
        source = spec.get("source")
        if spec.get("kind") == "python":
            if isinstance(source, str) and source.strip():
                entry["python"] = self.file(base + ".py", source.encode("utf-8"), entry["name"] + " · 原始 Python 源码")
            else:
                self.note(origin + " 声明了 Python，保存记录中缺少原始源码。")
        expression = _expression(spec, role)
        if expression:
            entry["formula"] = expression
        # The role keys are the actual engine contracts, never arbitrary strings in user parameters.
        if isinstance(spec.get("strategy"), dict):
            self.definition("strategy", spec["strategy"], origin + " / strategy")
        if isinstance(spec.get("base_strategy"), dict):
            self.definition("strategy", spec["base_strategy"], origin + " / base_strategy")
        if role == "protocol":
            models = [("baseline", spec.get("baseline"))]
            models.extend((f"candidates[{i}]", model) for i, model in enumerate(spec.get("candidates") or []))
            for key, model in models:
                if isinstance(model, dict) and isinstance(model.get("strategy"), dict):
                    self.definition("strategy", model["strategy"], f"{origin} / {key}.strategy", name=model.get("id"))
        for i, segment in enumerate(spec.get("segments") or []):
            if isinstance(segment, dict) and isinstance(segment.get("strategy"), dict):
                self.definition("strategy", segment["strategy"], f"{origin} / segments[{i}].strategy")
        for i, factor in enumerate(spec.get("factors") or []):
            self.definition("factor", factor, f"{origin} / factors[{i}]")
        for i, layer in enumerate(spec.get("factor_layers") or []):
            if not isinstance(layer, dict) or not isinstance(layer.get("factor"), dict):
                self.note(f"{origin} 的第 {i + 1} 个因子层没有完整定义。")
                continue
            factor = layer["factor"]
            bound = (bindings or {}).get(i)
            if bound:
                doc = self.asset(bound, "factor")
                if not doc or doc["definition"] != factor:
                    self.note(f"第 {i + 1} 个因子层与登记引用 {bound} 未核对一致，仅导出策略内冻结的定义。")
                    bound = None
            self.definition("factor", factor, f"{origin} / factor_layers[{i}].factor", identity=bound)

    def asset(self, identity, expected, version=None):
        try:
            doc = resolve_asset(self.store, identity)
        except (KeyError, TypeError, StoreError, ValueError):
            self.note(f"无法核对固定引用 {identity}，未用同名版本替代。")
            return None
        if doc.get("asset_type") != expected or (version is not None and version != doc.get("version")):
            self.note(f"固定引用 {identity} 的类型或版本与运行登记不一致。")
            return None
        return doc

    def research(self):
        self.registration = True
        labels = {"factor": "factor", "strategy": "strategy", "combo": "combo", "macro": "macro-period"}
        for role, ref in (self.record.get("assets") or {}).items():
            if role not in labels or not isinstance(ref, dict):
                continue
            doc = self.asset(ref.get("id"), labels[role], ref.get("version"))
            if doc:
                bindings = {r["index"]: r["factor_id"] for r in doc.get("factor_refs", [])}
                self.definition(role, doc["definition"], "本次研究登记的不可变资产 " + doc["id"],
                                identity=doc["id"], version=doc.get("version"), name=doc.get("name"), bindings=bindings)
        if self.record.get("type") == "macro":
            self.note("独立宏观时段观察绑定了日期与观察对象，此类研究没有选股因子。")

    def archived_code(self, hashes):
        for name in CALCULATORS:
            expected = hashes.get(name)
            if not expected or name in self.implementations:
                continue
            content, provenance = _calculator_bytes(name, expected)
            if content is None:
                self.note(name + " 缺少与历史清单 SHA-256 一致的本地源码，未收录该计算模块。")
                continue
            self.implementations[name] = provenance
            self.file("计算实现/" + name, content, f"与当次清单 SHA-256 一致的计算模块 {name}（{provenance}）")

    def disk(self, job, output, tag):
        manifest = None
        if (output / "run_manifest.json").exists() or (output / "run_manifest.json").is_symlink():
            try:
                manifest = json.loads(_read(output, "run_manifest.json"))
                if not isinstance(manifest["files"], dict):
                    raise ValueError("文件清单格式有误")
            except FILE_ERRORS as exc:
                self.note(f"运行文件清单无法核验（{exc}），没有将当前文件作为当次定义导出。")
                return
        role = "factor" if (manifest or {}).get("schema_version") == "compact-factor-study-v1" or (
            not manifest and ((output / "factor.json").exists() or (job and (job / "factor.json").exists()))) else "strategy"
        name = "factor.json" if role == "factor" else f"resolved-strategy-{tag}.json"
        try:
            if manifest is not None or (output / name).exists() or (output / name).is_symlink():
                value, raw = _checked(output, name, manifest)
                if not isinstance(value, dict):
                    raise ValueError("冻结定义格式有误")
                if role == "strategy" and manifest and manifest.get("strategy_sha256") and manifest["strategy_sha256"] != digest(value):
                    raise ValueError("冻结策略的内容与当次运行身份不一致")
                location = "结果文件 " + name
                if manifest:
                    location += "（通过运行清单 SHA-256 校验）"
                else:
                    self.note("当前结果目录缺少完成清单，无法核验此定义对应的最终执行。")
            elif job:
                name = role + ".json"
                value, raw = _checked(job, name, None)
                location = "任务提交文件 " + name
                self.note("保留的是提交给任务的定义；未找到已完成运行的冻结定义和清单。")
            else:
                self.note("历史结果未保存独立定义文件，无法还原对应代码。")
                return
            self.definition(role, value, location, raw=raw)
        except FILE_ERRORS as exc:
            self.note(f"无法核验 {name}（{exc}）；没有导出替代定义。")
            return
        if manifest:
            config_name = f"execution-config-{tag}.json"
            recorded = [entry.get("path") for entry in manifest["files"].values() if isinstance(entry, dict)]
            if role == "strategy" and config_name in recorded:
                try:
                    config, original = _checked(output, config_name, manifest)
                    self.definition("execution", config, "本次执行配置与时段门控 " + config_name,
                                    raw=original, name="本次执行配置")
                except FILE_ERRORS:
                    self.note(config_name + " 未通过文件校验，无法从中核验时段门控与执行设置。")
            hashes = manifest.get("code_sha256")
            if isinstance(hashes, dict):
                self.archived_code({k: hashes.get(k) for k in CALCULATORS[:2]})
            elif role == "strategy":
                try:
                    inventory, _ = _checked(output, f"code-inventory-{tag}.json", manifest)
                    hashes = {r["path"]: r["sha256"] for r in inventory}
                    self.archived_code({k: hashes.get("source/" + k) or hashes.get("rebuild/" + k.removeprefix("audit/rebuild/"))
                                        for k in CALCULATORS[:2]})
                except FILE_ERRORS:
                    self.note("运行冻结的计算器代码清单缺失或校验未通过。")

    def old(self, record, visited):
        identity = record.get("id")
        if identity in visited:
            return
        visited.add(identity)
        v04 = record.get("kind") == "v04_run"
        request = record.get("request", {}) if v04 else record
        context = f"固定运行 {identity}"
        frozen_factor = (record.get("result") or {}).get("factor") if v04 else None
        if isinstance(frozen_factor, dict):
            self.definition("factor", frozen_factor, context + " / result.factor（实际计算定义）")
        elif isinstance(request.get("factor"), dict):
            self.definition("factor", request["factor"], context + " / request.factor（保存的研究输入）")
        strategy_ids = [request.get("strategy_id"), *(request.get("variant_strategy_ids") or [])]
        for strategy_id in dict.fromkeys(i for i in strategy_ids if i):
            doc = self.asset(strategy_id, "strategy")
            if doc:
                self.definition("strategy", doc["definition"], context + " / " + strategy_id, identity=strategy_id,
                                version=doc.get("version"), name=doc.get("name"))
        if v04 and isinstance(request.get("macro_by_date"), dict) and request["macro_by_date"]:
            self.definition("macro", request["macro_by_date"], context + " / request.macro_by_date", name="逐日宏观放行定义")
        if not v04 and request.get("macro_version_id"):
            macro_id = request["macro_version_id"]
            try:
                macro = self.store.get_document(macro_id)
                if macro["kind"] != "macro":
                    raise ValueError("类型不符")
                self.definition("macro", {k:v for k,v in macro.items() if k not in {"id","kind","created_at"}},
                                context + " / " + macro_id, identity=macro_id, name=macro.get("name") or "宏观规则")
            except (KeyError, StoreError, ValueError):
                self.note(f"无法核对固定的宏观版本 {macro_id}。")
        if not v04 and request.get("strategy_id") and request.get("parameters"):
            self.definition("account-parameters", request["parameters"], context + " / 运行覆盖的账户参数")
        if not v04 and isinstance(request.get("protocol"), dict):
            self.definition("protocol", request["protocol"], context + " / 冻结的研究协议")
        for linked in [request.get("baseline_run_id"), *(request.get("candidate_run_ids") or [])]:
            if not linked:
                continue
            try:
                previous = self.store.get_document(linked)
                if previous["kind"] != "run":
                    raise ValueError("记录类型不相符")
            except (KeyError, StoreError, ValueError):
                self.note(f"无法核对比较所引用的历史运行 {linked}。")
                continue
            self.old(previous, visited)
        provenance = record.get("provenance") or {}
        hashes = provenance.get("files") or {}
        allowed = CALCULATORS[:1] if v04 else CALCULATORS[2:]
        if isinstance(hashes, dict):
            self.archived_code({k: hashes.get(k) for k in allowed})

    def finish(self):
        if not self.entries:
            self.note("此记录未提供可追溯的因子或策略定义。")
        elif not self.implementations and any(e["kind"] != "python" and e["role"] in {"factor","strategy"} for e in self.entries):
            if not self.registration:
                self.note("内置规则保留结构化定义。现有材料无法核验本次计算器的历史源码字节。")
            elif not self.record.get("arms"):
                self.note("本次登记缺少执行组引用，无法定位当时的计算器代码清单。")
        lines = ["# 本次研究的定义与代码", "", "公式中的 P 表示定义所选价格口径的收盘价，V 表示成交量。每个 JSON 保留对应规则的参数与输入口径。", ""]
        if self.registration and self.record.get("arms"):
            lines.extend(["这里收录运行登记时绑定的资产版本。各研究组的“计算定义”目录记录实际执行的定义、计算器源码与校验情况。", ""])
        for entry in self.entries:
            lines.extend([f"## {entry['name']}", "", f"来源：{entry['source']}", f"完整定义：{entry['path']}",
                          f"版本：{entry.get('version') or entry['definition_sha256']}"])
            if entry.get("formula"):
                lines.append("结构化规则的表达式：" + entry["formula"].rstrip("。") + "。")
            if entry.get("python"):
                lines.append("冻结的 Python 原文：" + entry["python"])
            lines.append("")
        lines.extend(self.notes)
        self.file("说明.md", ("\n".join(lines) + "\n").encode(), "定义版本、计算表达式和源码出处")
        self.file("index.json", _json({"record_id": self.record.get("id"), "definitions": self.entries,
                  "notes": self.notes, "verified_implementations": sorted(self.implementations),
                  "implementation_sources": self.implementations}), "定义和来源索引")
        return {"files": self.files, "definitions": self.entries, "notes": self.notes}


def write_definitions(archive, prefix, *, store, record=None, job_dir=None, output_dir=None, tag="run"):
    """Write files beneath prefix in an open ZipFile, with no code compilation or execution."""
    prefix = str(prefix).rstrip("/")
    if prefix and (PurePosixPath(prefix).is_absolute() or ".." in PurePosixPath(prefix).parts or "\\" in prefix):
        raise ValueError("报告包内目录无效")
    if not isinstance(tag, str) or not tag or tag in {".",".."} or "/" in tag or "\\" in tag or any(ord(c) < 32 for c in tag):
        raise ValueError("运行标签无效")
    writer = _Definitions(archive, prefix, store, record or {})
    if job_dir is not None or output_dir is not None:
        job = Path(job_dir) if job_dir is not None else None
        output = Path(output_dir) if output_dir is not None else job / "result"
        if job is not None and job.is_symlink():
            writer.note("任务目录为符号链接，无法核验其原件归属。")
        else:
            writer.disk(job, output, tag)
    elif writer.record.get("kind") == "research_run":
        writer.research()
    elif writer.record.get("kind") in {"v04_run", "run"}:
        writer.old(writer.record, set())
    return writer.finish()
