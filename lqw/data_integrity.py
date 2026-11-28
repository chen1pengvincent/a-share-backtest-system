"""Strategy-derived data requirements, evidence and fail-closed quality gates.

This module plans and checks inputs only. It deliberately contains no account,
order, corporate-allocation or return-calculation logic.
"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field as dc_field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
import hashlib
import json
from pathlib import Path
import shutil
from typing import Any

import numpy as np


CLAIM_DECIMAL_FIELDS = {"cash_gross_per_share", "bonus_ratio", "retained_ratio", "cash_per_old_share",
                       "shares_per_old_share", "price_share_change_ratio", "price_cash_per_share", "reference_price"}


def _decimal_or_zero(value) -> Decimal:
    """判断字段是否需要证明时的零值兜底；真正的空条款由 corporate_terms_null 阻断。"""
    if value is None or str(value).strip() == "":
        return Decimal(0)
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return Decimal(0)


def _claim_matches(field: str, claimed, actual) -> bool:
    """结构化复核值与事件值的比较：金额/比例按数值相等，日期与身份按字符串相等。"""
    if field in CLAIM_DECIMAL_FIELDS:
        try:
            return Decimal(str(claimed)) == Decimal(str(actual))
        except InvalidOperation:
            return False
    return str(claimed) == str(actual)


class QualityStatus(str, Enum):
    VERIFIED = "VERIFIED"
    MISSING = "MISSING"
    CONFLICT = "CONFLICT"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    ACCOUNT_UNKNOWN = "ACCOUNT_UNKNOWN"
    UNSUPPORTED = "UNSUPPORTED"
    DEFERRED = "DEFERRED"


from .research_fields import RESEARCH_FIELDS, OBSERVATION_FLAGS

BLOCKING = {QualityStatus.MISSING, QualityStatus.CONFLICT,
            QualityStatus.ACCOUNT_UNKNOWN, QualityStatus.UNSUPPORTED}
SUPPORTED_FIELDS = {
    "current": {"security_id", "date", "open", "high", "low", "close", "volume", "amount",
                "adj_factor", "adj_known_at", "circ_mv", "circ_mv_unit", "circ_mv_yuan",
                "suspended", "st", "delisting"},
    "history": {"security_id", "date", "open", "high", "low", "close", "volume", "amount",
                "adj_factor", "adj_known_at", "circ_mv", "circ_mv_unit", "circ_mv_yuan",
                "suspended", "st", "delisting"},
    "membership": {"status", "reason"},
    "security_metadata": {"security_id", "code", "market", "list_date", "delist_date", "name",
                          "code_history", "name_history"},
}
for _area in ("current", "history"):
    SUPPORTED_FIELDS[_area].update(RESEARCH_FIELDS)
TOP_LEVEL = {"date", "decision_at", "phase", "dataset_id", "evidence_kind", "securities",
             "calendar_through_date", "history_gaps", "account", "cash", "lots", "pending_sells",
             "current", "history", "membership", "security_metadata", "state", "parameters"}


def sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def value_hash(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _time(value: str | None, name: str, *, nullable=False) -> datetime | None:
    if value is None and nullable:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed
    except (TypeError, ValueError, AttributeError):
        raise DataIntegrityError("INVALID_EVIDENCE_TIME", f"{name} 必须是带时区的 ISO 时间", field=name) from None


class DataIntegrityError(RuntimeError):
    """Structured, serializable data-contract failure."""
    def __init__(self, code: str, message: str, **context):
        super().__init__(message)
        self.code = code
        self.message = message
        self.context = context

    @property
    def status(self):
        return QualityStatus.UNSUPPORTED if self.code == "UNSUPPORTED" else QualityStatus.MISSING

    def to_dict(self):
        return {"code": self.code, "message": self.message, "status": self.status.value,
                "context": self.context}


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    source_type: str
    original_url: str | None
    local_path: str
    sha256: str
    acquired_at: str
    published_at: str | None
    earliest_visible_at: str | None
    security_ids: tuple[str, ...] = ()
    event_ids: tuple[str, ...] = ()
    proves: tuple[str, ...] = ()
    not_certified: tuple[str, ...] = ()
    parser_version: str = "unparsed-original-v1"
    review_version: str = "unreviewed-v1"

    def __post_init__(self):
        if not self.evidence_id or not self.source_type or not self.local_path:
            raise DataIntegrityError("INVALID_EVIDENCE", "证据身份、来源类型和本地路径不能为空")
        if not self.proves or not self.not_certified:
            raise DataIntegrityError("INVALID_EVIDENCE_SCOPE", "证据必须同时写明能证明和不能证明的事项",
                                     evidence_id=self.evidence_id)
        acquired = _time(self.acquired_at, "acquired_at")
        published = _time(self.published_at, "published_at", nullable=True)
        visible = _time(self.earliest_visible_at, "earliest_visible_at", nullable=True)
        if published and visible and visible < published:
            raise DataIntegrityError("INVALID_EVIDENCE_TIME", "最早可见时间不能早于发布时间")
        if visible and visible > acquired:
            raise DataIntegrityError("INVALID_EVIDENCE_TIME", "历史可见时间不能晚于实际取得时间；不能把下载时间回填成历史时间")
        path = Path(self.local_path)
        if not path.is_file():
            raise DataIntegrityError("EVIDENCE_ORIGINAL_MISSING", "证据原件不存在", local_path=str(path))
        if len(self.sha256) != 64 or sha256(path) != self.sha256:
            raise DataIntegrityError("EVIDENCE_HASH_MISMATCH", "证据原件 SHA-256 不匹配",
                                     evidence_id=self.evidence_id, local_path=str(path))

    def visible_as_of(self, value: str) -> bool:
        if self.earliest_visible_at is None:
            return False
        return _time(self.earliest_visible_at, "earliest_visible_at") <= _time(value, "as_of")

    def to_dict(self):
        result = asdict(self)
        for key in ("security_ids", "event_ids", "proves", "not_certified"):
            result[key] = list(result[key])
        return result


class EvidenceStore:
    """Append-only original-byte store; existing evidence is never overwritten."""
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def add(self, record: EvidenceRecord) -> EvidenceRecord:
        destination = self.root / value_hash(record.evidence_id)
        if destination.exists():
            raise FileExistsError(destination)
        destination.mkdir(parents=True)
        original = Path(record.local_path)
        copied = destination / ("original" + original.suffix)
        shutil.copy2(original, copied)
        if sha256(copied) != record.sha256:
            raise DataIntegrityError("EVIDENCE_HASH_MISMATCH", "证据复制后摘要不一致")
        stored = EvidenceRecord(**{**record.to_dict(), "local_path": str(copied.resolve())})
        (destination / "record.json").write_text(json.dumps(stored.to_dict(), ensure_ascii=False, indent=2) + "\n")
        return stored

    def load_index(self):
        records = {}
        if not self.root.exists():
            return records
        for path in sorted(self.root.glob("*/record.json")):
            value = json.loads(path.read_text())
            record = EvidenceRecord(**value)
            if record.evidence_id in records:
                raise DataIntegrityError("CONFLICT", "证据身份重复", evidence_id=record.evidence_id)
            records[record.evidence_id] = record
        return records


@dataclass(frozen=True)
class StrategyDataRequirement:
    strategy_id: str
    universe_spec: dict
    backtest_window: tuple[str, str]
    lookback_window: int
    frequency: str
    required_fields: tuple[str, ...]
    point_in_time_mode: str
    custom_fields: dict = dc_field(default_factory=dict)

    def __post_init__(self):
        if self.frequency != "1d":
            raise DataIntegrityError("UNSUPPORTED", "第一阶段仅支持日线", frequency=self.frequency)
        if self.point_in_time_mode not in {"historical_as_of", "latest_exploration"}:
            raise DataIntegrityError("UNSUPPORTED", "未知历史时点模式", point_in_time_mode=self.point_in_time_mode)
        if self.lookback_window < 1 or self.backtest_window[0] > self.backtest_window[1]:
            raise DataIntegrityError("INVALID_REQUIREMENT", "回看窗口或回测区间无效")
        if set(self.universe_spec.get("markets", [])) - {"SSE", "SZSE"}:
            raise DataIntegrityError("UNSUPPORTED", "第一阶段仅支持沪深 A 股",
                                     markets=self.universe_spec.get("markets"))
        for name in self.required_fields:
            area, _, field_name = name.partition(".")
            if area in SUPPORTED_FIELDS and field_name not in SUPPORTED_FIELDS[area]:
                raise DataIntegrityError("UNSUPPORTED", "策略请求了尚未支持的字段", field=name)

    def to_dict(self):
        result = asdict(self)
        result["backtest_window"] = list(self.backtest_window)
        result["required_fields"] = list(self.required_fields)
        return result

    @classmethod
    def from_dict(cls, value):
        return cls(**{**value, "backtest_window": tuple(value["backtest_window"]),
                      "required_fields": tuple(value["required_fields"])})


class _SourceAccess(ast.NodeVisitor):
    """Track the security/list containers separately from actual field reads."""
    AREA_DEPTH = {"current": 1, "history": 2, "membership": 1, "security_metadata": 1}

    def __init__(self):
        self.fields = set()
        self.aliases = {}
        self.dynamic = []
        self.functions = {}
        self.call_stack = set()
        self.call_shapes = {}
        self.return_shapes = []

    def visit_Module(self, node):
        self.functions = {item.name: item for item in node.body if isinstance(item, ast.FunctionDef)}
        for item in node.body:
            if not isinstance(item, ast.FunctionDef):
                self.visit(item)
        if "evaluate" in self.functions:
            entry = self.functions["evaluate"]
            positional = entry.args.posonlyargs + entry.args.args
            bindings = {positional[0].arg: ("__context__", 0)} if positional else {}
            self._function_shape("evaluate", bindings)

    def visit_FunctionDef(self, node):
        # Function locals belong to that call, not to a shared global alias map.
        pass

    def _function_shape(self, name, bindings):
        key = (name, tuple(sorted(bindings.items())))
        if key in self.call_shapes:
            return self.call_shapes[key]
        if name in self.call_stack:
            raise DataIntegrityError("UNSUPPORTED", "Python 递归辅助函数的数据需求无法静态确定", function=name)
        outer_aliases, outer_returns = self.aliases, self.return_shapes
        self.aliases, self.return_shapes = dict(bindings), []
        self.call_stack.add(name)
        try:
            for item in self.functions[name].body:
                self.visit(item)
            shapes = set(self.return_shapes)
            result = next(iter(shapes)) if len(shapes) == 1 else None
            self.call_shapes[key] = result
            return result
        finally:
            self.call_stack.remove(name)
            self.aliases, self.return_shapes = outer_aliases, outer_returns

    def _call_shape(self, node):
        if not isinstance(node.func, ast.Name) or node.func.id not in self.functions:
            return None
        target = self.functions[node.func.id]
        positional = target.args.posonlyargs + target.args.args
        bindings = {}
        for parameter, value in zip(positional, node.args):
            shape = self._shape(value)
            if shape is not None:
                bindings[parameter.arg] = shape
        for keyword in node.keywords:
            shape = self._shape(keyword.value)
            if keyword.arg is not None and shape is not None:
                bindings[keyword.arg] = shape
        return self._function_shape(node.func.id, bindings)

    def visit_Return(self, node):
        self.return_shapes.append(self._shape(node.value))
        if node.value is not None:
            self.visit(node.value)

    def _context_area(self, node):
        if isinstance(node, ast.Subscript) and self._shape(node.value) == ("__context__", 0):
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                return node.slice.value
            self.dynamic.append(getattr(node, "lineno", 0))
        return None

    def _shape(self, node):
        area = self._context_area(node)
        if area in self.AREA_DEPTH:
            return area, self.AREA_DEPTH[area]
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id)
        if isinstance(node, ast.ListComp):
            outer_aliases = self.aliases.copy()
            try:
                for generator in node.generators:
                    self._bind_iteration(generator.target, generator.iter)
                shape = self._shape(node.elt)
                return ("history", 1) if shape == ("history", 0) else None
            finally:
                self.aliases = outer_aliases
        if isinstance(node, (ast.BoolOp, ast.IfExp)):
            values = node.values if isinstance(node, ast.BoolOp) else (node.body, node.orelse)
            shapes = {shape for value in values if (shape := self._shape(value)) is not None}
            return next(iter(shapes)) if len(shapes) == 1 else None
        if isinstance(node, ast.Subscript):
            shape = self._shape(node.value)
            if shape is not None:
                area, depth = shape
                if isinstance(node.slice, ast.Slice):
                    return shape
                if depth > 0:
                    return area, depth - 1
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            shape = self._shape(node.func.value)
            if shape is not None and shape[1] > 0:
                return shape[0], shape[1] - 1
        if isinstance(node, ast.Call):
            return self._call_shape(node)
        return None

    def _bind(self, target, shape):
        if isinstance(target, ast.Name):
            if shape is not None:
                self.aliases[target.id] = shape
            else:
                self.aliases.pop(target.id, None)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self._bind(item, None)

    def visit_Lambda(self, node):
        outer_aliases = self.aliases.copy()
        try:
            for parameter in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                self.aliases.pop(parameter.arg, None)
            self.visit(node.body)
        finally:
            self.aliases = outer_aliases

    def visit_Assign(self, node):
        shape = self._shape(node.value)
        self.visit(node.value)
        for target in node.targets:
            self._bind(target, shape)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            shape = self._shape(node.value)
            self.visit(node.value)
            self._bind(node.target, shape)

    def _bind_iteration(self, target, iterable):
        shape = self._shape(iterable)
        # history[sid] is a list of rows; iterating a dictionary yields keys.
        self._bind(target, ("history", 0) if shape == ("history", 1) else None)

    def visit_For(self, node):
        self.visit(node.iter)
        self._bind_iteration(node.target, node.iter)
        for item in node.body + node.orelse:
            self.visit(item)

    def _visit_comprehension(self, node):
        outer_aliases = self.aliases.copy()
        for generator in node.generators:
            self.visit(generator.iter)
            self._bind_iteration(generator.target, generator.iter)
            for condition in generator.ifs:
                self.visit(condition)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
        self.aliases = outer_aliases

    visit_GeneratorExp = _visit_comprehension
    visit_ListComp = _visit_comprehension
    visit_SetComp = _visit_comprehension
    visit_DictComp = _visit_comprehension

    def _record(self, shape, key, line):
        if shape is not None and shape[1] == 0:
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                self.dynamic.append(line)
            else:
                self.fields.add(shape[0] + "." + key.value)

    def visit_Subscript(self, node):
        area = self._context_area(node)
        if area:
            self.fields.add(area)
        else:
            self._record(self._shape(node.value), node.slice, node.lineno)
        self.generic_visit(node)

    def visit_Call(self, node):
        if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            self._record(self._shape(node.func.value), node.args[0] if node.args else None, node.lineno)
        self.generic_visit(node)
        self._call_shape(node)


def infer_python_fields(source: str) -> set[str]:
    tree = ast.parse(source)
    access = _SourceAccess()
    access.visit(tree)
    if access.dynamic:
        raise DataIntegrityError("UNSUPPORTED", "Python 使用动态字段下标，无法静态证明数据需求；请改为显式字段名",
                                 lines=sorted(set(access.dynamic)))
    result = {name for name in access.fields if "." in name}
    for area in access.fields:
        if "." not in area and area not in {"current", "history", "membership", "security_metadata"}:
            if area not in TOP_LEVEL:
                raise DataIntegrityError("UNSUPPORTED", "Python 请求未知上下文", field=area)
            result.add(area)
    return result


def infer_requirement(spec: dict, start: str, end: str, *, frequency="1d",
                      point_in_time_mode="latest_exploration") -> StrategyDataRequirement:
    from .v04_strategy import history_window_for_strategy, normalize_strategy
    if point_in_time_mode != "latest_exploration":
        raise DataIntegrityError("UNSUPPORTED", "当前重建引擎只支持最新日线业务日期探索，不能冒充严格历史时点回测",
                                 point_in_time_mode=point_in_time_mode,
                                 action="使用具备逐字段历史可见合同的引擎，不得把下载时间回填成公开时间")
    normalized = normalize_strategy(spec)
    fields = {"membership.status", "membership.reason", "security_metadata.market", "current.suspended",
              "current.date", "history.date", "current.open", "current.volume",
              "execution_rules", "corporate_actions", "calendar_through_date", "account.lots", "account.cash"}
    if normalized["universe"].get("exclude_st") or normalized["exit"].get("risk_exit"):
        fields.add("current.st")
    if normalized["universe"].get("exclude_delisting") or normalized["exit"].get("risk_exit"):
        fields.update({"current.delisting", "security_metadata.list_date", "security_metadata.delist_date"})
    if normalized["universe"].get("min_circ_mv_yuan") is not None or normalized["kind"] == "bbi_pullback":
        fields.update({"current.circ_mv", "current.circ_mv_unit"})
    if normalized["price_basis"] == "adjusted":
        fields.update({"current.adj_factor", "current.adj_known_at", "history.adj_known_at"})
    if normalized["kind"] == "bbi_pullback":
        fields.update({"history.high", "history.low", "history.close", "history.suspended",
                       "current.low", "current.close"})
        if normalized["price_basis"] == "adjusted":
            fields.add("history.adj_factor")
    elif normalized["kind"] in {"momentum", "price_above_ma"}:
        fields.update({"history.close", "history.suspended", "current.low", "current.close"})
        if normalized["price_basis"] == "adjusted":
            fields.add("history.adj_factor")
    elif normalized["kind"] == "python":
        inferred = infer_python_fields(normalized["source"])
        from .registered_inputs import registered_case, PRICE_CASES
        case = registered_case(normalized)
        if case and case["id"] in PRICE_CASES | {"PXVOL10"}:
            inferred -= {"current.pe_ttm", "current.pb_financial"}
        for name in inferred:
            if name.startswith(("current.", "history.")):
                fields.add(name)
        if normalized["price_basis"] == "adjusted":
            fields.add("history.adj_factor")
        fields.update({"current.low", "current.close"})  # adapter anchors and execution sizing
    for layer in normalized["factor_layers"]:
        factor = layer["factor"]
        if factor["kind"] == "field":
            field_name = factor["field"]
            if field_name == "circ_mv_yuan":
                fields.update({"current.circ_mv", "current.circ_mv_unit"})
            else:
                fields.add("current." + field_name)
        elif factor["kind"] == "python":
            fields.update(name for name in infer_python_fields(factor["source"]) if name.startswith(("current.", "history.")))
        else:
            fields.update({"history.close", "history.suspended"})
            if factor["price_basis"] == "adjusted":
                fields.update({"history.adj_factor", "history.adj_known_at", "current.adj_factor"})
    custom = {"inferred_python_fields": sorted(name for name in fields if name.startswith(("current.", "history."))),
              "source_strategy_version": normalized["version"]}
    return StrategyDataRequirement(normalized["version"], normalized["universe"], (start, end),
                                   history_window_for_strategy(normalized), frequency, tuple(sorted(fields)),
                                   point_in_time_mode, custom)


class GuardedMap(Mapping):
    def __init__(self, values, guard, area=None, security_id=None):
        self._values, self._guard, self._area, self._security_id = values, guard, area, security_id

    def _access(self, key):
        if self._area is None or self._security_id is not None:
            name = self._area + "." + str(key) if self._area is not None else str(key)
            self._guard.check(name, self._security_id)
        return self._values[key]

    def __getitem__(self, key):
        value = self._access(key)
        return self._guard.wrap_child(value, self._area, key)

    def get(self, key, default=None):
        if self._area is None or self._security_id is not None:
            name = self._area + "." + str(key) if self._area is not None else str(key)
            self._guard.check(name, self._security_id)
        value = self._values.get(key, default)
        return self._guard.wrap_child(value, self._area, key)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def python_payload(self):
        """Transport only planned fields; the child reinstalls read checks."""
        if self._area is not None:
            raise ValueError('Python 上下文必须从根视图导出')
        result = dict(self._values)
        allowed = self._guard.allowed
        for area in ('current', 'membership', 'security_metadata', 'history'):
            def row(value):
                return {key: value[key] for key in value if area + '.' + key in allowed} if value is not None else None
            result[area] = {sid: [row(item) for item in value] if area == 'history' else row(value)
                            for sid, value in self._values.get(area, {}).items()}
        result['_lqw_allowed_fields'] = sorted(allowed)
        return result


class RequirementGuard:
    """Runtime backstop for dynamic reads missed by static source analysis."""
    def __init__(self, requirement: StrategyDataRequirement):
        self.requirement = requirement
        self.allowed = set(requirement.required_fields) | TOP_LEVEL
        self.accesses = []

    def check(self, name, security_id=None):
        self.accesses.append({"field": name, "security_id": security_id})
        if name not in self.allowed:
            raise DataIntegrityError("DATA_REQUIREMENT_MISSING", "策略访问了未规划的数据字段",
                                     strategy_id=self.requirement.strategy_id, security_id=security_id,
                                     field=name, action="停止运行，在数据准备阶段更新需求并重新预检")

    def wrap_child(self, value, area, key):
        if area is None and key in {"current", "history", "membership", "security_metadata"}:
            return GuardedMap(value, self, key)
        if area in {"current", "membership", "security_metadata"} and isinstance(value, dict):
            return GuardedMap(value, self, area, key)
        if area == "history" and isinstance(value, list):
            # Only the list of bars is a container here. A scalar inside a bar
            # (especially its ISO date string) must remain an unchanged scalar;
            # iterating a string would turn each character into a false bar.
            return [GuardedMap(row, self, area, key) for row in value]
        return value

    def context(self, context):
        return GuardedMap(context, self)


@dataclass(frozen=True)
class QualityRecord:
    status: str
    kind: str
    impact: str
    action: str
    field: str | None = None
    security_id: str | None = None
    date: str | None = None
    event_id: str | None = None
    checked_sources: tuple[str, ...] = ()
    data_version: str | None = None
    details: dict = dc_field(default_factory=dict)

    def to_dict(self):
        result = asdict(self)
        result["checked_sources"] = list(self.checked_sources)
        return result


def scan_status(scan: dict) -> QualityStatus:
    """Empty, failed, truncated and partial responses are different facts."""
    if scan.get("failed") or scan.get("permission_denied"):
        return QualityStatus.MISSING
    if scan.get("truncated") or scan.get("partial"):
        return QualityStatus.MISSING
    if scan.get("conflict"):
        return QualityStatus.CONFLICT
    if scan.get("complete_scan") is not True:
        return QualityStatus.MISSING
    return QualityStatus.NOT_APPLICABLE if scan.get("events") == [] else QualityStatus.VERIFIED


def assert_account_ratio_separate(event: dict):
    account_ratio = event.get("bonus_ratio")
    price_ratio = event.get("price_share_change_ratio")
    if account_ratio is None:
        raise DataIntegrityError("MISSING", "账户送转比例未知，不能用除权报价比例代替")
    Decimal(str(account_ratio))
    if price_ratio is not None:
        Decimal(str(price_ratio))
    return {"account_bonus_ratio": str(account_ratio),
            "price_share_change_ratio": None if price_ratio is None else str(price_ratio),
            "mixed": False}


@dataclass
class DataRequirementPlan:
    requirement: StrategyDataRequirement
    candidate_securities: list[dict]
    signal_sessions: list[str]
    execution_pairs: list[dict]
    corporate_event_ids: list[str]
    corporate_issue_ids: list[str]
    valuation_sessions: list[str]
    rule_sessions: list[str]
    warmup: dict
    daily_rights_check: dict
    statistics: dict
    excluded_securities: list[dict] = dc_field(default_factory=list)
    plan_hash: str = ""

    def to_dict(self):
        result = asdict(self)
        result["requirement"] = self.requirement.to_dict()
        return result


class DataRequirementPlanner:
    """Compact security/date indexes, not a market-wide Cartesian JSON dump."""
    def __init__(self, panel):
        self.panel = panel

    @staticmethod
    def _excluded_sessions(security, sessions):
        """Only an evidenced exclusion may remove a day's trading dependencies.

        Keep the intervals in the plan so an excluded name never disappears
        from the historical-universe audit. Unknowns and overlapping claims
        stay in the candidate set for the normal quality checks.
        """
        from .v04_inputs import cutoff, timestamp
        intervals = security.get("membership_intervals") or []
        used, excluded = [], set()
        if not intervals:
            return excluded, used
        for day in sessions:
            matching = [r for r in intervals if r["start"] <= day < r["end_exclusive"]]
            if len(matching) != 1:
                continue
            row = matching[0]
            if row.get("status") != "excluded" or not row.get("source_refs") or not row.get("reason"):
                continue
            if row.get("known_at") and timestamp(row["known_at"]) > cutoff(day):
                continue
            excluded.add(day)
            if row not in used:
                used.append(row)
        return excluded, used

    def plan(self, requirement: StrategyDataRequirement, *, actual_fills=None) -> DataRequirementPlan:
        start, end = requirement.backtest_window
        calendar = self.panel.calendar
        if start not in calendar or end not in calendar:
            raise DataIntegrityError("INVALID_REQUIREMENT", "回测起止日不在冻结日历中")
        sessions = [d for d in calendar if start <= d <= end]
        codes = set(requirement.universe_spec.get("include_codes") or ())
        markets = set(requirement.universe_spec["markets"])
        candidates, excluded = [], []
        selected_ids = set()
        filled = {row.get("security_id") for row in (actual_fills or [])}
        for security in self.panel.securities:
            sid = security["security_id"]
            if security.get("market") not in markets or (codes and security.get("code") not in codes):
                continue
            if security.get("list_date") and security["list_date"] > end:
                continue
            if security.get("delist_date") and security["delist_date"] < start:
                continue
            eligible_days = [d for d in sessions
                             if (not security.get("list_date") or security["list_date"] <= d)
                             and (not security.get("delist_date") or security["delist_date"] >= d)]
            if not eligible_days:
                continue
            excluded_days, exclusion = self._excluded_sessions(security, eligible_days)
            if excluded_days and sid not in filled:
                excluded.append({"security_id": sid, "code": security.get("code"),
                                 "status": "excluded", "excluded_sessions": len(excluded_days),
                                 "scope": "whole_window" if len(excluded_days) == len(eligible_days) else "partial_window",
                                 "intervals": exclusion})
                eligible_days = [day for day in eligible_days if day not in excluded_days]
            else:
                excluded_days = set()
            if not eligible_days:
                continue
            selected_ids.add(sid)
            candidates.append({"security_id": sid, "code": security.get("code"),
                               "code_history": security.get("code_history"),
                               "name_history": security.get("name_history"),
                               "list_date": security.get("list_date"), "delist_date": security.get("delist_date"),
                               "first_candidate_date": eligible_days[0], "last_candidate_date": eligible_days[-1],
                               "excluded_candidate_dates": sorted(excluded_days),
                               "candidate_sessions": len(eligible_days),
                               "purchased_in_supplied_fills": (sid in filled) if actual_fills is not None else None})
        pairs = [{"signal_date": day, "execute_date": calendar[calendar.index(day) + 1],
                  "status": "REQUIRED"} for day in sessions[:-1]]
        if sessions:
            pairs.append({"signal_date": sessions[-1], "execute_date": None, "status": "NOT_APPLICABLE_TERMINAL"})
        corporate = json.loads((Path(self.panel.root) / "corporate.json").read_text())
        events, issues = [], []
        event_dates = ("record_date", "ex_date", "pay_date", "share_available_date",
                       "entitlement_date", "share_listing_date")
        for event in (corporate.get("distributions", []) + corporate.get("share_exchanges", [])
                      + corporate.get("share_transfers", [])):
            if event.get("security_id") not in selected_ids and event.get("target_security_id") not in selected_ids:
                continue
            dates = [event.get(k) for k in event_dates if event.get(k)]
            if any(start <= d <= end for d in dates):
                events.append(event["event_id"])
        from .v04_corporate_evidence import issue_dates, issue_identity
        for issue in corporate.get("issues", []):
            if issue.get("security_id") not in selected_ids:
                continue
            dates = issue_dates(issue)
            if any(d and start <= d <= end for d in dates.values()):
                issues.append(issue_identity(issue))
        plan = DataRequirementPlan(
            requirement=requirement, candidate_securities=candidates, signal_sessions=sessions,
            execution_pairs=pairs, corporate_event_ids=sorted(set(events)), corporate_issue_ids=sorted(set(issues)),
            valuation_sessions=sessions, rule_sessions=sessions,
            excluded_securities=excluded,
            warmup={"kind": "effective_bars", "lookback": requirement.lookback_window,
                    "before_enough_history": QualityStatus.NOT_APPLICABLE.value},
            daily_rights_check={"every_session_including_no_order_days": True,
                                "includes": ["valuation", "corporate_actions", "delisting", "pending_rights"],
                                "pending_claims_are_not_sellable_shares": True},
            statistics={"candidate_securities": len(candidates),
                        "excluded_securities_with_evidence": sum(r["scope"] == "whole_window" for r in excluded),
                        "excluded_security_sessions_with_evidence": sum(r["excluded_sessions"] for r in excluded),
                        "candidate_session_pairs": sum(c["candidate_sessions"] for c in candidates),
                        "signal_sessions": len(sessions), "next_execution_sessions": len(sessions) - 1,
                        "corporate_events": len(set(events)), "corporate_issues": len(set(issues)),
                        "potential_holdings_scope": "all_historical_candidates",
                        "expanded_field_day_rows_in_plan_json": 0})
        plan.plan_hash = value_hash(plan.to_dict())
        return plan


class DataQualityGate:
    """Fail-closed panel/evidence checks with bounded findings and exact scan counts."""
    def __init__(self, panel, *, evidence_records=None, execution_config=None):
        self.panel = panel
        self.groups = {}
        self.counters = Counter()
        self.evidence_records = evidence_records
        self.execution_config = execution_config

    def add(self, status, kind, impact, action, *, count=1, **context):
        status = QualityStatus(status).value
        self.counters[status] += count
        key = (status, kind, context.get("field"), context.get("security_id"), context.get("event_id"))
        group = self.groups.setdefault(key, {"status": status, "kind": kind, "impact": impact, "action": action,
                                             "count": 0, "samples": []})
        group["count"] += count
        if len(group["samples"]) < 20:
            sample = {k: v for k, v in context.items() if v is not None}
            if sample not in group["samples"]:
                group["samples"].append(sample)

    def _inventory(self):
        root = Path(self.panel.root)
        manifest_path = root / "manifest.json"
        self.inventory_hashes = {}
        if not manifest_path.is_file():
            self.add("MISSING", "dataset_manifest", "无法确认冻结输入", "生成带 SHA-256 的新数据版本")
            return None
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        self.inventory_hashes['manifest.json'] = hashlib.sha256(manifest_bytes).hexdigest()
        for name, expected in manifest.get("files_sha256", {}).items():
            path = root / name
            if not path.is_file():
                self.add("MISSING", "dataset_file", "冻结数据文件缺失", "补齐原件并生成新版本", field=name)
            else:
                actual = sha256(path)
                self.inventory_hashes[name] = actual
                self.counters["dataset_files_hashed"] += 1
                if actual != expected:
                    self.add("CONFLICT", "dataset_hash", "文件与冻结清单不一致", "停止运行并查明版本来源",
                             field=name, details={"expected": expected, "actual": actual} if False else None)
        return manifest

    def _load_evidence(self, manifest):
        if self.evidence_records is not None:
            return self.evidence_records
        if self.panel.meta.get("evidence_kind") == "synthetic":
            return {}
        index_name = manifest.get("evidence_index") if manifest else None
        if not index_name:
            self.add("MISSING", "evidence_index", "真实数据没有可核验的来源索引", "在准备阶段登记原始证据并生成新版本")
            return {}
        path = Path(self.panel.root) / index_name
        if not path.is_file():
            self.add("MISSING", "evidence_index", "来源索引文件不存在", "补齐索引和原件", field=index_name)
            return {}
        try:
            payload = json.loads(path.read_text())
            path_base = payload.get("path_base")
            if path_base not in (None, "index_directory"):
                raise DataIntegrityError("INVALID_EVIDENCE_PATH_BASE", "来源索引的原件定位方式未实现")
            records = []
            for value in payload["records"]:
                values = dict(value)
                if path_base == "index_directory":
                    relative = Path(values["local_path"])
                    root = path.parent.resolve()
                    original = (root / relative).resolve()
                    if relative.is_absolute() or ".." in relative.parts or not original.is_relative_to(root):
                        raise DataIntegrityError("INVALID_EVIDENCE_PATH", "便携索引的原件须位于数据包内")
                    values["local_path"] = str(original)
                records.append(EvidenceRecord(**values))
        except Exception as error:
            self.add("CONFLICT", "evidence_index", "来源索引或原件校验失败", "修复证据链后生成新版本",
                     details=str(error))
            return {}
        result = {}
        for record in records:
            identity = record.evidence_id
            if identity in result and result[identity] != record:
                self.add("CONFLICT", "evidence_identity", "同一证据身份指向不同原件", "人工核验，不得多数投票",
                         event_id=identity)
            result[identity] = record
        self.counters["evidence_records_verified"] = len(records)
        return result

    @staticmethod
    def _bad(array, name):
        if name not in array:
            return None
        values = array[name]
        if name in RESEARCH_FIELDS:
            observed = array.get(OBSERVATION_FLAGS[name])
            if observed is None:
                return np.ones(len(values), dtype=bool)
            if name in {"parent_equity", "other_equity_instruments", "pb_financial"}:
                # A report row can exist while a required component is missing.
                # These derived fields need known inputs, not just a download.
                bad = (observed != 1) | np.isinf(values)
                if name == "parent_equity":
                    return bad | ~np.isfinite(values)
                assumed = array.get("other_equity_blank_assumed_zero")
                if assumed is not None:
                    bad |= assumed != 0
                if name == "other_equity_instruments":
                    return bad | ~np.isfinite(values)
                dependencies = [array.get(field) for field in
                                ("parent_equity", "other_equity_instruments", "total_mv")]
                if any(value is None for value in dependencies):
                    return np.ones(len(values), dtype=bool)
                parent, other, market_value = dependencies
                bad |= ~np.isfinite(parent) | ~np.isfinite(other) | ~np.isfinite(market_value)
                # Known zero ordinary equity makes PB undefined legitimately.
                # Missing inputs or a missing result with nonzero equity do not.
                zero_denominator = (parent - other) == 0
                return bad | (zero_denominator & ~np.isnan(values)) | (~zero_denominator & ~np.isfinite(values))
            # A retained provider null is a legitimate nullable observation.
            # Missing downloads or conflicting financial versions remain bad.
            return (observed != 1) | np.isinf(values)
        if name in {"open", "high", "low", "close"}:
            return ~np.isfinite(values) | (values <= 0)
        if name == "adj_factor":
            return ~np.isfinite(values) | (values <= 0)
        if name == "circ_mv":
            return ~np.isfinite(values) | (values < 0)
        if name in {"suspended", "st", "delisting", "circ_mv_unit"}:
            return values < 0
        if name in {"volume", "amount"}:
            return ~np.isfinite(values) | (values < 0)
        return np.zeros(len(values), dtype=bool)

    def _bars(self, plan):
        arrays = self.panel.arrays
        candidate_by_id = {c["security_id"]: c for c in plan.candidate_securities}
        selected = {s["security_id"]: i for i, s in enumerate(self.panel.securities)
                    if s["security_id"] in candidate_by_id}
        start, end = plan.requirement.backtest_window
        first_day, last_day = self.panel.calendar.index(start), self.panel.calendar.index(end)
        current_fields = sorted({n.split(".", 1)[1] for n in plan.requirement.required_fields if n.startswith("current.")})
        history_fields = sorted({n.split(".", 1)[1] for n in plan.requirement.required_fields if n.startswith("history.")})
        ordered = np.lexsort((arrays["date"], arrays["sid"]))
        counts = np.bincount(arrays["sid"], minlength=len(self.panel.securities))
        starts = np.r_[0, np.cumsum(counts)]
        requested = set(current_fields) | set(history_fields) | {"sid", "date", "suspended"}
        requested.update(OBSERVATION_FLAGS[name] for name in current_fields + history_fields
                         if name in OBSERVATION_FLAGS)
        required_research = set(current_fields) | set(history_fields)
        if "pb_financial" in required_research:
            requested.update({"parent_equity", "other_equity_instruments", "total_mv"})
        if required_research & {"pb_financial", "other_equity_instruments"}:
            requested.add("other_equity_blank_assumed_zero")
        # A confirmed full-day halt has no execution price or volume. Entries
        # stop at the suspension check, and indicators use effective bars.
        # Identity/risk state, rights and held-position valuation remain checked
        # by their own paths; this does not manufacture a quote for a halt.
        traded_fields = {"open", "high", "low", "close", "volume", "amount",
                         "adj_factor", "circ_mv", "circ_mv_unit"} | RESEARCH_FIELDS

        def report_dates(kind, field, sid, dates, weights, impact, action):
            if not len(dates):
                return
            total = int(np.sum(weights))
            for index, day in enumerate(dates[:20]):
                self.add("MISSING", kind, impact, action, count=total if index == 0 else 0,
                         field=field, security_id=sid, date=self.panel.calendar[int(day)])

        for sid, ordinal in selected.items():
            rows = ordered[starts[ordinal]:starts[ordinal + 1]]
            # Work on this security once. Rebuilding a 14-million-row mask for
            # every field in every rolling window made the full-range scan
            # repeatedly read the entire market.
            local = {name: arrays[name][rows] for name in requested if name in arrays}
            candidate = candidate_by_id[sid]
            first = self.panel.calendar.index(candidate["first_candidate_date"])
            last = self.panel.calendar.index(candidate["last_candidate_date"])
            excluded_days = {self.panel.calendar.index(d) for d in candidate.get("excluded_candidate_dates", [])}
            in_window = np.flatnonzero((local["date"] >= first) & (local["date"] <= last)
                                      & ~np.isin(local["date"], list(excluded_days)))
            masks = {name: self._bad(local, name) for name in set(current_fields) | set(history_fields)}
            self.counters["current_bars_scanned"] += len(in_window)
            for name in current_fields:
                if name in {"adj_known_at", "circ_mv_yuan"}:
                    continue  # adapter derives these; None means no later timestamp, not zero.
                bad = masks[name]
                if bad is None:
                    self.add("MISSING", "field_not_in_dataset", "策略字段没有数据列", "补充该字段或返回 UNSUPPORTED",
                             field="current." + name, security_id=sid)
                    continue
                needed = in_window
                if name in traded_fields:
                    needed = in_window[local["suspended"][in_window] != 1]
                    self.counters["halted_market_fields_not_applicable"] += len(in_window) - len(needed)
                found = needed[bad[needed]]
                report_dates("null_or_unknown_bar_field", "current." + name, sid,
                             local["date"][found], np.ones(len(found), dtype=np.int64),
                             "空值不能当成零或正常状态", "补证据并生成新数据版本")
            # Missing listed-session bars are unknown, not an implicit suspension or zero.
            observed_dates = set(int(day) for day in local["date"][in_window])
            missing_days = [i for i in range(first, last + 1) if i not in observed_dates and i not in excluded_days]
            if missing_days:
                self.add("MISSING", "listed_session_bar_absent", "上市期间无行时，停牌和价格状态未知",
                         "补充当日状态原件；不得把无行当停牌", count=len(missing_days), security_id=sid,
                         date=self.panel.calendar[missing_days[0]], field="current.bar")
            if history_fields:
                effective = np.flatnonzero(local["suspended"] != 1)
                window = plan.requirement.lookback_window
                positions = np.searchsorted(local["date"][effective], local["date"][in_window], side="right")
                ready = positions >= window
                warmup = int(np.count_nonzero(~ready))
                self.counters[QualityStatus.NOT_APPLICABLE.value] += warmup
                self.counters["warmup_windows"] += warmup
                self.counters["history_windows_scanned"] += int(np.count_nonzero(ready))
                dates = local["date"][in_window[ready]]
                ends = positions[ready]
                for name in history_fields:
                    if name in {"adj_known_at", "circ_mv_yuan"}:
                        continue
                    bad = masks[name]
                    if bad is None:
                        if len(ends):
                            self.add("MISSING", "field_not_in_dataset", "历史字段没有数据列", "补充字段并重新预检",
                                     count=len(ends), field="history." + name, security_id=sid)
                        continue
                    prefix = np.r_[0, np.cumsum(bad[effective], dtype=np.int64)]
                    missing = prefix[ends] - prefix[ends - window]
                    affected = missing > 0
                    report_dates("history_window_null", "history." + name, sid,
                                 dates[affected], missing[affected], "指标窗口存在未知值",
                                 "补齐实际窗口，不得压缩或填零")

    def _rules(self, plan):
        unresolved_status = ("DEFERRED" if (self.execution_config or {}).get("unresolved_rule_policy")
                             == "check_actual_dependencies" else "MISSING")
        synthetic = self.panel.meta.get("evidence_kind") == "synthetic"
        catalog = self.panel.meta.get("historical_rule_catalog")
        if not synthetic and not catalog:
            self.add("MISSING", "historical_rule_catalog", "历史整手、费用、税制及限制无法核验", "补充有日期的规则原件")
            return
        self.counters["rule_sessions_scanned"] += len(plan.rule_sessions)
        if not synthetic:
            required = {"entries", "sources", "risk_rules", "special_listing_rules", "delisting_rules"}
            if not required <= set(catalog):
                self.add("MISSING", "historical_rule_fields", "规则目录结构不完整",
                         "补齐整手、价格限制、费用、税制和单笔限制", details=sorted(required - set(catalog)))
        arrays = self.panel.arrays
        ordinals = {s["security_id"]: i for i, s in enumerate(self.panel.securities)}
        start, end = map(self.panel.calendar.index, plan.requirement.backtest_window)
        calendar_index = {d: i for i, d in enumerate(self.panel.calendar)}
        allowed = np.zeros((len(self.panel.securities), len(self.panel.calendar)), dtype=bool)
        for candidate in plan.candidate_securities:
            ordinal = ordinals[candidate["security_id"]]
            first, last = (calendar_index[candidate[k]] for k in ("first_candidate_date", "last_candidate_date"))
            allowed[ordinal, first:last + 1] = True
            for day in candidate.get("excluded_candidate_dates", []):
                allowed[ordinal, calendar_index[day]] = False
        mask = allowed[arrays["sid"], arrays["date"]]
        rows = np.nonzero(mask)[0]
        self.counters["execution_rule_rows_scanned"] += len(rows)
        if synthetic:
            for name in ("rule", "terms_rule"):
                if name in arrays:
                    checked = rows if name == "rule" else rows[arrays["date"][rows] < end]
                    bad = checked[arrays[name][checked] < 0]
                    if len(bad):
                        self.add(unresolved_status, "dated_rule_missing", "当日或下一执行日规则未知", "补充有日期规则",
                                 count=len(bad), field=name)
                else:
                    self.add("MISSING", "dated_rule_missing", "规则字段没有数据列", "补充有日期规则", field=name)
        else:
            # `terms_rule` is only a cache marker in the real dataset.  The
            # engine resolves dated public sources through RuleResolver; a -1
            # cache marker must not be mistaken for missing historical rules.
            try:
                from dataset_rules import RuleResolver
                resolver = RuleResolver(self.panel)
            except Exception as error:
                self.add("CONFLICT", "rule_resolver_initialization", "历史规则目录无法按真实执行路径解析",
                         "保留冲突并修复规则目录，不得用缓存标记代替", details=f"{type(error).__name__}: {error}")
                return
            verified_shared = set()
            for row in rows:
                row = int(row)
                day = self.panel.calendar[int(arrays["date"][row])]
                sid = self.panel.securities[int(arrays["sid"][row])]["security_id"]
                state = {key: None if arrays[key][row] == -1 else bool(arrays[key][row])
                         for key in ("st", "delisting")}
                calls = [("opening_rule_missing", "rule", day)]
                if int(arrays["date"][row]) < end:
                    execute_date = self.panel.calendar[int(arrays["date"][row]) + 1]
                    calls.append(("next_session_rule_missing", "terms_rule", execute_date))
                else:
                    self.counters[QualityStatus.NOT_APPLICABLE.value] += 1
                for kind, field, required_day in calls:
                    self.counters["rule_contract_checks"] += 1
                    shared = resolver.preflight_shared_key(day, sid, state,
                        required_day if kind == "next_session_rule_missing" else None)
                    if shared is not None and shared in verified_shared:
                        self.counters["rule_equivalent_checks_reused"] += 1
                        continue
                    self.counters["rule_resolution_calls"] += 1
                    try:
                        resolved = (resolver.opening(day, sid, state) if kind == "opening_rule_missing"
                                    else resolver.signal(day, required_day, sid, state))
                    except Exception as error:
                        self.add("CONFLICT", "rule_resolution_error", "历史规则解析出错，不能当作规则已核实",
                                 "保留错误并核对证券身份、日期及规则来源", field=field, security_id=sid,
                                 date=required_day, details=f"{type(error).__name__}: {error}")
                        continue
                    if not resolved.get("rule"):
                        self.add(unresolved_status, kind, "真实规则解析器无法证明对应日期的执行规则",
                                 "按 gaps 补充有日期且当时可见的规则原件", field=field, security_id=sid,
                                 date=required_day, details={"gaps": resolved.get("gaps", []),
                                                        "status": resolved.get("status")})
                    elif shared is not None:
                        verified_shared.add(shared)
            self.counters["terminal_signal_not_required"] = int(np.sum(arrays["date"][rows] == end))
        self.counters["opening_intraday_proof_required"] = 0
        self.counters[QualityStatus.NOT_APPLICABLE.value] += 1  # daily volume is not 09:30 proof

    def _membership(self, plan):
        """Use the exact Dataset visibility path, including never-bought names."""
        requested_codes = set(plan.requirement.universe_spec.get("include_codes") or ())
        known_codes = {row.get("code") for row in self.panel.securities}
        missing_codes = sorted(requested_codes - known_codes)
        if missing_codes:
            self.add("MISSING", "requested_security_absent",
                     "指定股票不在数据包中，继续运行会缩小原定股票范围",
                     "补齐指定股票的数据，或明确修改股票范围后创建新实验",
                     count=len(missing_codes), field="universe.include_codes", codes=missing_codes)
        from .v04_inputs import Dataset
        metadata = Dataset.__new__(Dataset)
        metadata.securities = {row["security_id"]: row for row in self.panel.securities}
        requested = {name.split(".", 1)[1] for name in plan.requirement.required_fields
                     if name.startswith("security_metadata.")}
        for candidate in plan.candidate_securities:
            sid = candidate["security_id"]
            excluded_days = set(candidate.get("excluded_candidate_dates", []))
            for day in plan.signal_sessions:
                if not candidate["first_candidate_date"] <= day <= candidate["last_candidate_date"] or day in excluded_days:
                    continue
                self.counters["membership_sessions_scanned"] += 1
                try:
                    state = metadata.membership(sid, day)
                    visible = metadata._visible_metadata(sid, day)
                except Exception as error:
                    self.add("CONFLICT", "security_metadata_error", "证券身份或历史资格无法解析",
                             "核对身份和生效日期，不得拼接其他证券", security_id=sid, date=day,
                             details=f"{type(error).__name__}: {error}")
                    continue
                if state.get("status") not in {"included", "excluded"}:
                    self.add("MISSING", "membership_history_unknown", "不知道历史资格，不能当作入选或排除",
                             "补该日期的上市、退市或资格区间原件；即使未买入也会阻断",
                             security_id=sid, date=day, field="membership.status",
                             details=state.get("reason"))
                interval = Dataset._membership_interval(metadata.securities[sid], day)
                if state.get("status") == "included" and interval is not None and not interval.get("source_refs"):
                    self.add("MISSING", "membership_source_missing", "历史入选资格没有来源引用",
                             "保存资格区间对应的原始证据", security_id=sid, date=day,
                             field="membership.status")
                for field in sorted(requested):
                    self.counters["security_metadata_field_sessions_scanned"] += 1
                    no_delisting = (field == "delist_date" and state.get("status") == "included"
                                    and visible.get("delist_date") is None)
                    if no_delisting:
                        self.counters[QualityStatus.NOT_APPLICABLE.value] += 1
                        self.counters["no_delisting_date_applicable"] += 1
                    elif field in {"code_history", "name_history"} or visible.get(field) in {None, ""}:
                        self.add("MISSING", "security_metadata_unknown", "策略需要的证券元数据在该时点未知",
                                 "补充当时可见的身份资料；不得使用后来的名称或日期",
                                 security_id=sid, date=day, field="security_metadata." + field)

    @staticmethod
    def _required_event_claims(event, execution_profile):
        """Public terms actually consumed by the selected execution profile."""
        if event.get("kind") == "share_transfer":
            return ("record_date", "entitlement_date", "share_available_date", "shares_per_old_share",
                    "tax_treatment", "implementation_announcement_date")
        if event.get("kind") == "share_exchange":
            return ("record_date", "entitlement_date", "share_listing_date",
                    "shares_per_old_share", "cash_per_old_share", "reference_price")
        claims = {"cash_gross_per_share", "bonus_ratio", "record_date", "ex_date",
                  "retained_ratio", "implementation_announcement_date"}
        if "price_cash_per_share" in event:
            claims.add("price_cash_per_share")
        # 空条款本身会被单独阻断；这里只判断“是否还需要该字段”，不能因空值抛异常。
        if _decimal_or_zero(event.get("cash_gross_per_share")) != 0:
            if execution_profile == "legacy_research_gross":
                claims.add("pay_date")
        if _decimal_or_zero(event.get("bonus_ratio")) != 0:
            if execution_profile == "legacy_research_gross":
                claims.add("share_available_date")
            if event.get("price_share_change_ratio") is not None:
                claims.add("price_share_change_ratio")
        return tuple(sorted(claims))

    @staticmethod
    def _proof_covers(record, field):
        if field in record.proves:
            return True
        groups = {"exchange_terms": {"shares_per_old_share", "cash_per_old_share", "reference_price"},
                  "distribution_terms": {"cash_gross_per_share", "bonus_ratio", "retained_ratio"}}
        return any(field in fields and group in record.proves for group, fields in groups.items())

    def _check_event_evidence(self, plan, event, evidence):
        def evidence_gap(status, kind, impact, action, **context):
            if (self.execution_config or {}).get("unresolved_corporate_issue_policy") == "check_actual_dependencies":
                self.add("DEFERRED", kind, impact, action, original_status=status,
                         runtime_check="corporate_event_evidence", **context)
            else:
                self.add(status, kind, impact, action, **context)
        identity = event["event_id"]
        sid = event.get("security_id")
        references = event.get("source_refs") or []
        if not references:
            evidence_gap("MISSING", "event_source_refs", "公司行动没有来源", "保存原始证据及来源索引",
                     event_id=identity, security_id=sid)
            return
        signal_day = event.get("record_date") or event.get("entitlement_date") or event.get("ex_date")
        if not signal_day:
            self.add("MISSING", "event_decision_date_unknown", "无法确定策略使用条款的时点",
                     "补登记日或权益日，不得猜测", event_id=identity, security_id=sid)
            return
        matching = []
        for ref in references:
            record = evidence.get(ref)
            if record is None:
                evidence_gap("MISSING", "evidence_not_indexed", "来源引用无法打开并校验", "登记原件、哈希及证明范围",
                         event_id=identity, security_id=sid, checked_sources=(ref,))
                continue
            identities = {sid, event.get("target_security_id")} - {None}
            if identity not in record.event_ids or not identities.intersection(record.security_ids):
                evidence_gap("CONFLICT", "evidence_event_mismatch", "证据未明确绑定同一事件及证券", "核对事件与证券身份",
                         event_id=identity, security_id=sid, checked_sources=(ref,))
                continue
            matching.append(record)
        profile = (self.execution_config or {}).get("corporate_profile", "legacy_research_gross")
        claims = self._required_event_claims(event, profile)
        if profile == "joinquant_fixed20":
            self.counters["explicit_simulated_settlement_dates"] += 1
        for field in claims:
            if event.get(field) is None:
                self.add("MISSING", "corporate_terms_null", "执行所需公开条款未知，不能当零或使用默认日期",
                         "查发行人实施公告；账户实收到账另需账户流水", field=field, event_id=identity,
                         security_id=sid, date=event.get("ex_date"))
                continue
            self.counters["corporate_public_fields_scanned"] += 1
            covering = [record for record in matching if self._proof_covers(record, field)]
            if not covering:
                evidence_gap("MISSING", "evidence_field_scope_missing", "原件没有证明这个条款，不能由其他字段代替背书",
                         "把该字段与证券、事件和原件逐项绑定", field=field, event_id=identity,
                         security_id=sid, checked_sources=tuple(record.evidence_id for record in matching))
                continue
            # Conversion ratios determine the claim at registration. Listing
            # arrangements may be announced later and are consumed only when
            # that claim becomes tradable. StrategyAdapter does not expose the
            # scheduled listing date through its dated strategy context.
            use_at = (event[field] + "T09:30:00+08:00"
                      if event.get("kind") == "share_exchange" and field == "share_listing_date"
                      else signal_day + "T21:30:00+08:00")
            if event.get("kind") == "share_transfer":
                # Registration saves holdings only. The approved ratio is used
                # at implementation, after the plan may have been amended.
                use_at = (event["record_date"] + "T15:00:00+08:00" if field == "record_date"
                          else event["entitlement_date"] + "T09:30:00+08:00")
            historically_visible = any(record.visible_as_of(use_at) for record in covering)
            # Latest-series exploration verifies the saved observation without
            # asserting that this exact value was public at the historical date.
            # This grant requires an explicitly bound, field-matched provider
            # row. A known future publication and an unbound file never qualify.
            latest_observed = (plan.requirement.point_in_time_mode == "latest_exploration"
                and any(record.source_type == "provider_latest_dividend_row"
                    and record.earliest_visible_at is None and record.published_at is None
                    and any(source.get("id") == record.evidence_id
                        and source.get("evidence_kind") == "latest_series"
                        and isinstance(source.get("row_index"), int)
                        and len(source.get("row_sha256", "")) == 64
                        and field in (source.get("verified_claims") or {})
                        and _claim_matches(field, source["verified_claims"][field], event[field])
                        for source in event.get("sources") or [])
                    for record in covering))
            if not historically_visible and not latest_observed:
                evidence_gap("MISSING", "historical_visibility_unproven", "该条款没有当时可见的证据，不能用后来下载时间回填",
                         "补历史公开路径或发布时间；平台保存行不自动证明历史可见", field=field, event_id=identity,
                         security_id=sid, date=use_at[:10],
                         checked_sources=tuple(record.evidence_id for record in covering))
                continue
            self.counters["corporate_historical_fields_verified" if historically_visible
                          else "corporate_latest_observed_fields"] += 1
            self.counters["corporate_public_fields_verified"] += 1
            # Where structured claim values were retained, compare the exact
            # value as well as its scope. A hash alone is not a value match.
            for source in event.get("sources") or []:
                if source.get("id") not in {r.evidence_id for r in covering}:
                    continue
                claimed = (source.get("verified_claims") or {}).get(field)
                if claimed is not None and not _claim_matches(field, claimed, event[field]):
                    evidence_gap("CONFLICT", "evidence_claim_value_mismatch", "原件复核值与事件字段不一致",
                             "保留冲突并核对解析，不按来源数量投票", field=field, event_id=identity,
                             security_id=sid, details={"evidence": str(claimed), "event": str(event[field])})

    def _corporate(self, plan, evidence):
        corporate = json.loads((Path(self.panel.root) / "corporate.json").read_text())
        wanted = set(plan.corporate_event_ids)
        events = [e for e in (corporate.get("distributions", []) + corporate.get("share_exchanges", [])
                             + corporate.get("share_transfers", []))
                  if e.get("event_id") in wanted]
        seen = {}
        for event in events:
            identity = event["event_id"]
            if identity in seen:
                self.add("CONFLICT", "duplicate_event", "同一事件可能重复入账", "保留一个身份并核验条款，不能重复执行",
                         event_id=identity, security_id=event.get("security_id"))
                continue
            seen[identity] = event
            self.counters["corporate_events_scanned"] += 1
            if event.get("kind") == "share_transfer":
                from .share_transfer import validate_transfer
                try:
                    validate_transfer(event, {s["security_id"] for s in self.panel.securities})
                except ValueError as error:
                    self.add("CONFLICT", "share_transfer_terms", "股份对价条款不完整或相互矛盾",
                             "核对独立登记、实施和上市原件", event_id=identity,
                             security_id=event.get("security_id"), details=str(error))
                    continue
            elif event.get("kind") != "share_exchange":
                for name in ("cash_gross_per_share", "bonus_ratio"):
                    if event.get(name) is None:
                        self.add("MISSING", "corporate_terms_null", "未知公司行动条款不能当零",
                                 "查发行人实施公告", field=name, event_id=identity,
                                 security_id=event.get("security_id"), date=event.get("ex_date"))
                if event.get("implementation_announcement_date") is None:
                    self.add("MISSING", "implementation_date_unknown", "下一执行日无法证明当时可见",
                             "查实施公告日期并保存原件", field="implementation_announcement_date",
                             event_id=identity, security_id=event.get("security_id"), date=event.get("ex_date"))
                elif event["implementation_announcement_date"] > event["ex_date"]:
                    self.add("CONFLICT", "future_implementation_announcement", "公告不能倒用于更早除权日",
                             "核对公告及事件身份", event_id=identity, security_id=event.get("security_id"),
                             date=event.get("ex_date"), field="implementation_announcement_date")
            self._check_event_evidence(plan, event, evidence)
        from .v04_corporate_evidence import issue_dates, issue_identity, validate_issue_completion
        wanted_issues = set(plan.corporate_issue_ids)
        for issue in corporate.get("issues", []):
            identity = issue_identity(issue)
            if identity not in wanted_issues:
                continue
            self.counters["corporate_issues_scanned"] += 1
            dates = issue_dates(issue)
            matching = [e for e in events if e.get("security_id") == issue.get("security_id")
                        and e.get("ex_date") == dates.get("ex_date") and e.get("record_date") == dates.get("record_date")]
            covered = False
            if len(matching) == 1 and issue.get("code") in {"corporate_terms_unknown", "corporate_row_incomplete"} and issue.get("original_row"):
                event = matching[0]
                try:
                    validate_issue_completion(issue, {"event_id": event["event_id"], "revision_id": event["revision_id"],
                        "security_id": event["security_id"], "kind": event.get("kind"), "ex_date": event["ex_date"],
                        "record_date": event["record_date"], "pay_date": event.get("pay_date"),
                        "share_available_date": event.get("share_available_date"),
                        "retained_ratio": str(event.get("retained_ratio", "1")), "bonus_ratio": str(event["bonus_ratio"]),
                        "price_share_change_ratio": str(event.get("price_share_change_ratio", event["bonus_ratio"])),
                        "cash_gross_per_share": str(event["cash_gross_per_share"]), "source_refs": event.get("source_refs") or []})
                    covered = True
                    self.counters["covered_incomplete_original_rows"] += 1
                except Exception:
                    covered = False
            if not covered:
                status = "CONFLICT" if "conflict" in issue.get("code", "") else "MISSING"
                if (self.execution_config or {}).get("unresolved_corporate_issue_policy") == "check_actual_dependencies":
                    status = "DEFERRED"
                self.add(status, "unresolved_corporate_issue", "未决条款可能影响候选或持仓",
                         "按字段补证；不能删除问题记录或按来源数量投票", event_id=identity,
                         security_id=issue.get("security_id"), date=dates.get("ex_date"),
                         details=issue.get("code"))

    def account_unknown(self, event, lots):
        """A public ratio does not settle account-level fractional shares."""
        if not lots:
            return False
        if event.get("bonus_ratio") is None:
            self.add("MISSING", "corporate_terms_null", "送转比例未知，不能按零处理",
                     "先补公开条款；账户实收仍需单独核验", event_id=event.get("event_id"),
                     security_id=event.get("security_id"), field="bonus_ratio")
            return True
        bonus = Decimal(str(event["bonus_ratio"]))
        raw = [Decimal(lot["quantity"]) * bonus for lot in lots]
        if any(value != value.to_integral_value() for value in raw) and event.get("fractional_allocation") is None:
            self.add("ACCOUNT_UNKNOWN", "fractional_account_allocation", "实际得股未知，猜测会改变股数和后续现金",
                     "提供本账户券商或模拟账户流水；不得取整或猜现金补偿",
                     event_id=event.get("event_id"), security_id=event.get("security_id"), date=event.get("record_date"))
            return True
        return False

    def run(self, plan: DataRequirementPlan):
        manifest = self._inventory()
        evidence = self._load_evidence(manifest)
        self._membership(plan)
        self._bars(plan)
        self._rules(plan)
        self._corporate(plan, evidence)
        blocking_count = sum(self.counters[s.value] for s in BLOCKING)
        if not blocking_count:
            status = QualityStatus.VERIFIED
        elif self.counters["CONFLICT"]:
            status = QualityStatus.CONFLICT
        elif self.counters["ACCOUNT_UNKNOWN"]:
            status = QualityStatus.ACCOUNT_UNKNOWN
        elif self.counters["UNSUPPORTED"]:
            status = QualityStatus.UNSUPPORTED
        else:
            status = QualityStatus.MISSING
        report = {
            "schema": "strategy-data-preflight-v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "status": status.value, "passed": status == QualityStatus.VERIFIED,
            "strategy_id": plan.requirement.strategy_id,
            "requirement": plan.requirement.to_dict(), "plan": plan.to_dict(),
            "data_version": self.panel.meta.get("dataset_identity"),
            "data_files": dict(sorted(self.inventory_hashes.items())),
            "coverage": dict(self.counters), "blocking_units": blocking_count,
            "runtime_corporate_issue_checks": sum(g["count"] for g in self.groups.values()
                if g["status"] == "DEFERRED" and g["kind"] == "unresolved_corporate_issue"),
            "runtime_rule_checks": sum(g["count"] for g in self.groups.values()
                if g["status"] == "DEFERRED" and g["kind"] in
                {"dated_rule_missing", "opening_rule_missing", "next_session_rule_missing"}),
            "runtime_corporate_evidence_checks": sum(g["count"] for g in self.groups.values()
                if any(s.get("runtime_check") == "corporate_event_evidence" for s in g["samples"])),
            "findings": sorted(self.groups.values(), key=lambda x: (x["status"], x["kind"], str(x["samples"]))),
            "plain_language": self._plain(status, plan),
            "scope_limits": ["预检证明本次扫描范围内合同通过，不证明外部供应商绝对完整。",
                             "日线成交量不证明09:30可交易。", "公告方案不证明账户实际税费或零碎股。",
                             "最新日线业务日期探索不等于逐字段严格历史时点回测。",
                             "本报告加载的证据原件只覆盖列明事件和证明字段，不是全市场补证。",
                             "生命周期和证券元数据来源引用沿用r017冻结资料；不表示新加载的公司行动原件覆盖了这些资料。"],
            "network_repair_performed": False,
        }
        report["binding_hash"] = preflight_binding(report)
        return report

    def _plain(self, status, plan):
        if status == QualityStatus.VERIFIED:
            return (f"已检查 {len(plan.candidate_securities)} 只历史候选（包括可能一股未买的股票）、"
                    f"{len(plan.signal_sessions)} 个交易日及其下一执行日、指标预热和每日权利。"
                    "本次范围可以进入正式回测；列明的未决公司行动与交易规则会在实际依赖时核验。"
                    + ("送转零碎股按账户总数四舍五入模拟，并保留分配记录。"
                       if (self.execution_config or {}).get('fractional_shares') == 'account_nearest'
                       else "送转零碎股需要账户分配依据。"))
        return (f"预检未通过，状态为 {status.value}。共有 {sum(self.counters[s.value] for s in BLOCKING)} 个阻断单位。"
                "这不等于策略一定错误，而是当前资料不足以给出可信的精确结果；请按每条 action 补证后生成新版本。")


def preflight_binding(report: dict) -> str:
    value = {k: v for k, v in report.items() if k not in {"generated_at", "binding_hash"}}
    return value_hash(value)


def validate_formal_preflight(report: dict, *, requirement: StrategyDataRequirement, data_files: dict,
                              current_data_files: dict, execution_config=None, code_inventory=None):
    if report.get("binding_hash") != preflight_binding(report):
        raise DataIntegrityError("PREFLIGHT_HASH_MISMATCH", "预检报告内容或指纹不匹配")
    if not report.get("passed") or report.get("status") != "VERIFIED":
        raise DataIntegrityError("PREFLIGHT_NOT_VERIFIED", "正式回测只接受 VERIFIED 预检",
                                 status=report.get("status"))
    if data_files != current_data_files or report.get("data_files") != current_data_files:
        raise DataIntegrityError("FROZEN_DATA_CHANGED", "当前数据与预检绑定的冻结文件不同")
    # CLI fee/cost overrides also enter the normalized strategy version. Check
    # execution first so --zero-costs gets the actionable error rather than a
    # misleading strategy-only diagnosis; both mismatches still fail closed.
    if execution_config is not None and report.get("execution_config") != execution_config:
        raise DataIntegrityError("PREFLIGHT_EXECUTION_MISMATCH", "执行费用或成交配置已经变化")
    if report.get("requirement") != requirement.to_dict():
        raise DataIntegrityError("PREFLIGHT_REQUIREMENT_MISMATCH", "策略、日期或数据需求已经变化")
    if code_inventory is not None and report.get("code_inventory") != code_inventory:
        raise DataIntegrityError("PREFLIGHT_CODE_MISMATCH", "当前源码与预检绑定版本不同")


def frozen_data_inventory(root):
    """Hash every declared byte plus the manifest itself for report binding."""
    root = Path(root)
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise DataIntegrityError("MISSING", "冻结数据缺少 manifest.json")
    manifest = json.loads(manifest_path.read_text())
    result = {name: sha256(root / name) for name in manifest.get("files_sha256", {})}
    result["manifest.json"] = sha256(manifest_path)
    return dict(sorted(result.items()))
