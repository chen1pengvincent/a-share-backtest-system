"""Compile inspected exchange rules into per-security, per-date contracts.

This module never infers a board from a code, a listing date from a sample stock,
or a historical limit from tomorrow's market price. Date-only reconstruction is
kept separate from the actual acquisition of retained official originals.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .contracts import ResearchBlocked, decimal, iso_date
from .store import digest, utcnow
from .v04_execution import _cutoff, _rule
from .v04_inputs import ZONE, timestamp
from .v04_price_limits import validate_low_price_policy

SCHEMA = "v04-historical-rule-catalog-1"
BOARDS = {"SH_MAIN": "SSE", "SZ_MAIN": "SZSE", "STAR": "SSE", "CHINEXT": "SZSE"}
UNIT_FIELDS = {"buy_min", "buy_step", "sell_step", "sell_min", "t_plus", "price_tick", "sell_odd_lot", "max_order_quantity"}
FEE_FIELDS = {"stamp_tax_sell", "transfer_fee", "transfer_basis", "transfer_minimum", "face_value"}
TRANSITION_CODES = {"300216.SZ", "300156.SZ", "300090.SZ"}


class PreparedCalendar(tuple):
    """Immutable exchange sessions validated once for large row streams."""
    def __new__(cls, sessions):
        values = tuple(sessions)
        if not values or values != tuple(sorted(set(values))):
            _fail("calendar", "交易日历须明确、递增且不重复。")
        for day in values:
            iso_date(day)
        return super().__new__(cls, values)


def prepare_calendar(calendar):
    return calendar if isinstance(calendar, PreparedCalendar) else PreparedCalendar(calendar)


class RuleCatalog(dict):
    """JSON-compatible catalog whose lookup index is not serialized as evidence."""
    def build_index(self):
        self.by_board = {board:[entry for entry in self["entries"] if entry["board"] == board] for board in BOARDS}
        self.starts = {board:[entry["effective_from"] for entry in entries] for board,entries in self.by_board.items()}
        self.risk_by_board = {board:[entry for entry in self.get("risk_rules", []) if entry["board"] == board] for board in BOARDS}
        self.risk_starts = {board:[entry["effective_from"] for entry in entries] for board,entries in self.risk_by_board.items()}
        self.delisting_events = {(item["security_id"],item["provider_code"],item["delisting_start_date"]):item
                                for item in self.get("delisting_rules", [])}
        return self


def _fail(code, message):
    raise ResearchBlocked("v04_historical_rules_" + code, message)


def compile_rules(entries, sources, *, special_listing_rules=None, risk_rules=None, delisting_rules=None):
    """Validate explicit reviewed segments; no implicit default market rule."""
    if not isinstance(entries, list) or not entries or not isinstance(sources, dict):
        _fail("catalog", "历史制度须有明确分段与原件目录。")
    normalized = []
    for original in entries:
        entry = deepcopy(original)
        required = {"board", "effective_from", "effective_to", "announced_date", "rule", "price_limit_ratio", "initial_unrestricted_sessions", "source_refs", "clauses"}
        if required - entry.keys() or entry["board"] not in BOARDS:
            _fail("entry", "历史制度分段缺少板块、日期、数量、价格或原件依据。")
        first, last = iso_date(entry["effective_from"]), iso_date(entry["effective_to"])
        if last < first or iso_date(entry["announced_date"]) > last:
            _fail("dates", "制度的公告与生效区间不一致。")
        if not entry["source_refs"] or not set(entry["source_refs"]) <= sources.keys():
            _fail("source", "制度分段包含未核验原件。")
        entry["rule"]["identity"] = "v04-rule-" + digest({key:value for key,value in entry.items() if key != "id"})
        _rule(entry["rule"])
        for key in ("low_price_policy", "st_low_price_policy", "delisting_low_price_policy"):
            validate_low_price_policy(entry.get(key), entry["rule"]["price_tick"])
        if not 0 < decimal(entry["price_limit_ratio"]) < 1 or type(entry["initial_unrestricted_sessions"]) is not int or not 0 <= entry["initial_unrestricted_sessions"] <= 5:
            _fail("limits", "涨跌幅与上市初期规则无效。")
        entry["id"] = entry["rule"]["identity"]
        normalized.append(entry)
    normalized.sort(key=lambda row:(row["board"],row["effective_from"]))
    for previous, current in zip(normalized, normalized[1:]):
        if previous["board"] == current["board"] and previous["effective_to"] >= current["effective_from"]:
            _fail("overlap", "同一板块制度生效区间重叠，不能按排列顺序选择。")
    special = _normalize_special_entries(special_listing_rules or [], sources)
    risk = _normalize_risk_entries(risk_rules or [], sources)
    delisting = _normalize_delisting_entries(delisting_rules or [], sources)
    value = RuleCatalog({"schema_version": SCHEMA, "entries": normalized, "sources": deepcopy(sources),
             "special_listing_rules":special, "risk_rules":risk, "delisting_rules":delisting,
             "model": "explicit_limit_order_constraints_next_open_simulation", "board_inference": False})
    value["id"] = "v04-rule-catalog-" + digest(catalog_identity_input(value))
    return value.build_index()


def catalog_identity_input(catalog):
    """The complete portable identity proof, shared by all catalog consumers."""
    return {"entries":catalog["entries"],
        "source_hashes":{key:source["sha256"] for key,source in sorted(catalog["sources"].items())},
        **{key:catalog[key] for key in ("special_listing_rules", "risk_rules", "delisting_rules") if catalog.get(key)}}


def _retained_path(value, root):
    """Resolve retained evidence under the selected checkout after migration.

    Old receipts include the first machine's absolute path. Once a repository
    root is selected, absence there must not silently borrow that old machine.
    """
    path = Path(value)
    if path.is_absolute():
        if "evidence" not in path.parts:
            _fail("source_path", "制度来源绝对路径必须位于保留证据目录。")
        path = Path(*path.parts[path.parts.index("evidence"):])
    if ".." in path.parts:
        _fail("source_path", "制度来源路径不能越出所选资料目录。")
    return root / path


def _source_file(value, *, checked_at, root):
    path = _retained_path(value.get("resolved_path") or value.get("path") or "", root)
    if not path.is_file() or path.is_symlink():
        _fail("source_path", "已核制度原件缺失或变为符号链接。")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != value["sha256"]:
        _fail("source_hash", "已核制度原件摘要发生变化。")
    acquired = value.get("acquired_at") or checked_at
    if timestamp(acquired) > timestamp(checked_at):
        _fail("source_clock", "原件验证时间不能早于真实取得时间。")
    return {"id":value["id"], "sha256":value["sha256"], "path":str(path), "url":value.get("url"),
            "published_on":value.get("published_on"), "published_at":None, "acquired_at":acquired,
            "validated_at":checked_at, "publication_time_status":"unknown", "read_now_if_prior_acquisition_unknown":not bool(value.get("acquired_at"))}


def _split_entry(template, start, end, *, board, refs, announced, ratio, unrestricted, clauses, **extra):
    rule = {key:deepcopy(template[key]) for key in UNIT_FIELDS | FEE_FIELDS if key in template}
    rule.setdefault("transfer_basis", "notional"); rule.setdefault("transfer_minimum", "0")
    rule.setdefault("sell_min", rule["sell_step"])
    return {"board":board,"effective_from":start,"effective_to":end,"announced_date":announced,
        "rule":rule,"price_limit_ratio":ratio,"initial_unrestricted_sessions":unrestricted,
        "source_refs":sorted(set(refs)),"clauses":clauses,
        "cost_evidence":template.get("evidence_classification", "reviewed_fee_sources_with_declared_commission"),
        **extra}


def _special_listing_rules(root, checked_at):
    """Load explicit instrument notices; a new list date alone is not an IPO."""
    path = root / "evidence/v04-readiness/official-long-history-universe/special-listing-trading-rules-review.json"
    if not path.is_file():
        return [], {}
    reviewed = json.loads(path.read_text())
    if reviewed.get("schema") != "v04-special-listing-trading-rules-1":
        _fail("special_review", "转板与重新上市交易条款目录格式无效。")
    sources = {}
    for raw in reviewed.get("sources", []):
        value = {**raw, "acquired_at": raw.get("acquired_at") or raw.get("actual_acquired_at")}
        source = _source_file(value, checked_at=checked_at, root=root)
        if source["id"] in sources and source != sources[source["id"]]:
            _fail("special_source", "特殊上市原件身份冲突。")
        sources[source["id"]] = source
    return _normalize_special_entries(reviewed.get("entries", []), sources), sources


def _normalize_special_entries(entries, sources):
    if not isinstance(entries, list):
        _fail("special_entry", "特殊上市交易条款须为明确列表。")
    normalized, identities = [], set()
    for raw in entries:
        if not isinstance(raw, dict):
            _fail("special_entry", "特殊上市交易条款须为明确对象。")
        item = deepcopy(raw)
        provided_id = item.pop("id", None)
        required = {"security_id", "provider_code", "board", "kind", "event_date", "announced_date",
                    "initial_unrestricted_exchange_sessions", "source_refs"}
        if (required - item.keys() or item["board"] not in BOARDS
                or item["kind"] not in {"transfer", "relisting"} or not item["security_id"] or not item["provider_code"]
                or not item["source_refs"] or not set(item["source_refs"]) <= sources.keys()
                or type(item["initial_unrestricted_exchange_sessions"]) is not int
                or not 1 <= item["initial_unrestricted_exchange_sessions"] <= 5
                or iso_date(item["announced_date"]) > iso_date(item["event_date"])):
            _fail("special_entry", "转板或重新上市须逐证券、日期及原件明确初期交易条款。")
        identity = (item["security_id"], item["provider_code"], item["board"], item["kind"], item["event_date"])
        if identity in identities:
            _fail("special_overlap", "同一特殊上市事件存在重复交易条款。")
        if item.get("risk_warning_ratio") is not None and not 0 < decimal(item["risk_warning_ratio"]) < 1:
            _fail("special_entry", "特殊上市风险警示比例无效。")
        identities.add(identity)
        item["id"] = "v04-special-listing-rule-" + digest({"entry":item,
            "source_hashes":{ref:sources[ref]["sha256"] for ref in item["source_refs"]}})
        if provided_id is not None and provided_id != item["id"]:
            _fail("special_identity", "特殊上市交易条款身份与其内容不一致。")
        normalized.append(item)
    return sorted(normalized,key=lambda item:(item["security_id"],item["event_date"],item["kind"]))


def _normalize_risk_entries(entries, sources):
    normalized = []
    for original in entries:
        item = deepcopy(original)
        prior_id = item.pop("id", None)
        required = {"board", "effective_from", "effective_to", "announced_date", "st_ratio", "delisting_ratio", "source_refs", "clauses"}
        if (required - item.keys() or item["board"] not in BOARDS or not item["source_refs"]
                or not set(item["source_refs"]) <= sources.keys()
                or iso_date(item["effective_from"]) > iso_date(item["effective_to"])
                or iso_date(item["announced_date"]) > item["effective_to"]):
            _fail("risk_entry", "风险警示规则须有明确区间、比例和原件。")
        for field in ("st_ratio", "delisting_ratio"):
            if item[field] is not None and not 0 < decimal(item[field]) < 1:
                _fail("risk_entry", "风险警示规则比例无效。")
        for field in ("st_low_price_policy", "delisting_low_price_policy"):
            validate_low_price_policy(item.get(field), "0.01")
        item["id"] = "v04-risk-rule-" + digest({"entry": item, "source_hashes": {ref:sources[ref]["sha256"] for ref in item["source_refs"]}})
        if prior_id is not None and prior_id != item["id"]:
            _fail("risk_identity", "风险警示规则身份与内容不符。")
        normalized.append(item)
    normalized.sort(key=lambda item:(item["board"],item["effective_from"]))
    for left,right in zip(normalized,normalized[1:]):
        if left["board"] == right["board"] and left["effective_to"] >= right["effective_from"]:
            _fail("risk_overlap", "同一板块风险警示规则区间重叠。")
    return normalized


def _load_risk_review(root, checked_at, sources):
    path = root / "evidence/v04-readiness/official-rule-review/sse-risk-version-chain-review.json"
    reviewed = json.loads(path.read_text())
    if reviewed.get("schema") != "v04-sse-risk-version-chain-review-1":
        _fail("risk_review", "沪市风险警示制度原件核验格式不匹配。")
    for row in reviewed["sources"]:
        if row.get("receipt_path"):
            raw = _retained_path(row["receipt_path"],root).read_bytes()
            if hashlib.sha256(raw).hexdigest() != row["receipt_sha256"]:
                _fail("risk_receipt", "风险警示原件取得回执摘要不符。")
            receipt = json.loads(raw)
            if (any(receipt.get(key) != row[key] for key in ("url", "sha256", "acquired_at"))
                    or receipt.get("curl_exit_code") != 0 or receipt.get("http_code") != 200):
                _fail("risk_receipt", "风险警示原件与取得回执不一致。")
        source = _source_file(row,checked_at=checked_at,root=root)
        if row["id"] in sources:
            if sources[row["id"]]["sha256"] != source["sha256"]:
                _fail("risk_source", "风险警示原件与既有原件身份冲突。")
        else:
            sources[row["id"]] = source
    result = []
    for original in reviewed["entries"]:
        item = deepcopy(original)
        item["review_entry_id"] = item.pop("id")
        item.pop("superseded_by_source_refs", None)
        # A later superseding notice proves the historical end, but it was not
        # evidence available to a 2012 decision. Keep it only in the review.
        if item["effective_to"] == "2012-12-31":
            item["source_refs"] = ["sse2006"]
        result.append(item)
    return _normalize_risk_entries(result, sources)


def _risk_at(catalog, board, on):
    if isinstance(catalog, RuleCatalog):
        position = bisect_right(catalog.risk_starts[board], on) - 1
        item = catalog.risk_by_board[board][position] if position >= 0 else None
        return item if item and on <= item["effective_to"] else None
    matches = [item for item in catalog.get("risk_rules", []) if item["board"] == board and item["effective_from"] <= on <= item["effective_to"]]
    if len(matches) > 1:
        _fail("risk_overlap", "同一板块风险警示规则区间重叠。")
    return matches[0] if matches else None


def _normalize_delisting_entries(entries, sources):
    result, seen = [], set()
    for raw in entries:
        item = deepcopy(raw); prior_id = item.pop("id",None)
        required = {"security_id","provider_code","board","delisting_start_date","announced_date",
                    "first_session_unrestricted","first_session_ratio","subsequent_session_ratio","low_price_policy","source_refs"}
        if (required - item.keys() or item["board"] not in BOARDS or not item["security_id"] or not item["provider_code"]
                or type(item["first_session_unrestricted"]) is not bool or not item["source_refs"]
                or not set(item["source_refs"]) <= sources.keys()
                or iso_date(item["announced_date"]) > iso_date(item["delisting_start_date"])):
            _fail("delisting_entry", "退市整理过渡规则须逐证券、日期及原件明确。")
        if item["first_session_unrestricted"]:
            if item["first_session_ratio"] is not None:
                _fail("delisting_entry", "退市首日不限幅与比例限制互相矛盾。")
        elif not 0 < decimal(item["first_session_ratio"]) < 1:
            _fail("delisting_entry", "退市首日比例无效。")
        if not 0 < decimal(item["subsequent_session_ratio"]) < 1:
            _fail("delisting_entry", "退市后续交易日比例无效。")
        validate_low_price_policy(item["low_price_policy"],"0.01")
        key = (item["security_id"],item["provider_code"],item["delisting_start_date"])
        if key in seen:
            _fail("delisting_overlap", "同一退市整理事件存在重复过渡规则。")
        seen.add(key)
        item["id"] = "v04-delisting-rule-" + digest({"entry":item,"source_hashes":{ref:sources[ref]["sha256"] for ref in item["source_refs"]}})
        if prior_id is not None and prior_id != item["id"]:
            _fail("delisting_identity", "退市整理过渡规则身份与内容不一致。")
        result.append(item)
    return sorted(result,key=lambda item:(item["security_id"],item["delisting_start_date"]))


def _load_delisting_review(root, checked_at, sources):
    base = root / "evidence/v04-readiness/official-rule-review"
    reviewed = json.loads((base / "sse-delisting-transition-event-review.json").read_text())
    if reviewed.get("schema") != "v04-sse-delisting-transition-event-review-1":
        _fail("delisting_review", "沪市退市整理过渡事件核验格式不匹配。")
    equivalence_path = base / "sse-transition-low-price-review.json"
    equivalence = json.loads(equivalence_path.read_text())
    if (equivalence.get("schema") != "v04-sse-transition-low-price-review-1"
            or equivalence.get("price_equivalence",{}).get("result") != "equal_for_entire_domain"):
        _fail("delisting_price_review", "退市过渡低价算法的完整域核验缺失。")
    for ref in [equivalence["version_chain_review"],equivalence["issuer_event_review"],*equivalence["source_refs"]]:
        if hashlib.sha256(_retained_path(ref["path"],root).read_bytes()).hexdigest() != ref["sha256"]:
            _fail("delisting_price_review", "退市过渡低价核验所绑定原件发生变化。")
    derived_id = "sse-delisting-low-price-equivalence"
    sources[derived_id] = _source_file({"id":derived_id,"path":str(equivalence_path),
        "sha256":hashlib.sha256(equivalence_path.read_bytes()).hexdigest(),
        "acquired_at":equivalence.get("created_at",checked_at)},checked_at=checked_at,root=root)
    result = []
    for event in reviewed["events"]:
        identity = "sse-delisting-" + event["code"] + "-" + event["delisting_start_date"]
        source = event["source"]
        refs = []
        for suffix, original, receipt_ref in (("notice",source,source["receipt"]),("publication-index",source["query"],source["query_receipt"])):
            receipt_raw = _retained_path(receipt_ref["path"],root).read_bytes()
            if hashlib.sha256(receipt_raw).hexdigest() != receipt_ref["sha256"]:
                _fail("delisting_receipt", "退市公告取得回执摘要不符。")
            receipt = json.loads(receipt_raw)
            if receipt.get("sha256") != original["sha256"] or receipt.get("http_status") != 200:
                _fail("delisting_receipt", "退市公告原件与回执不一致。")
            ref = identity + "-" + suffix
            sources[ref] = _source_file({**original,"id":ref,"url":receipt["url"],"acquired_at":receipt["acquired_at"],
                "published_on":event["announced_date"]},checked_at=checked_at,root=root)
            refs.append(ref)
        old = not event["first_session_unrestricted"]
        policy = deepcopy(equivalence["old_policy"] if old else equivalence["general_new_policy"])
        refs += ["sse-risk-202012-transition-notice.html", "sse-risk-202006-low-price-notice.html", "sse-risk-202012-rules.doc", derived_id]
        result.append({"security_id":event["security_id"],"provider_code":event["code"],"board":"SH_MAIN",
            **{key:event[key] for key in ("delisting_start_date","announced_date","first_session_unrestricted","first_session_ratio","subsequent_session_ratio")},
            "low_price_policy":policy,"source_refs":refs,"clause":event["clause"],"physical_page":event["clause_physical_page"],
            "low_price_basis":"reviewed alternatives are arithmetically identical on legal cent-valued reference prices; not an assertion of broader legal-version applicability",
            "first_session_basis":"this issuer's exact delisting episode notice"})
    return _normalize_delisting_entries(result,sources)


def load_reviewed_catalog(repo_root=None, *, checked_at=None):
    """Load the retained, independently inspected official-rule corpus."""
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parent.parent
    review_root = root / "evidence/v04-readiness/official-rule-review"
    originals = json.loads((review_root / "existing-source-index.json").read_text())
    narrow = json.loads((review_root / "narrow-reviewed-clauses.json").read_text())
    supplement = json.loads((review_root / "supplement-2013-direct-original-review.json").read_text())
    if narrow.get("schema") != "v04-narrow-rule-source-review-1":
        _fail("review", "创业板独立条款核验格式不匹配。")
    if supplement.get("schema") != "lqw-independent-rule-supplement-review-v1":
        _fail("review", "深市2013直接原件补充核验格式不匹配。")
    checked = checked_at or utcnow(); timestamp(checked)
    sources = {row["id"]:_source_file(row,checked_at=checked,root=root) for row in originals}
    for row in [*narrow["sources"],*supplement["sources"]]:
        if row["id"] not in sources:
            data = deepcopy(row)
            if data.get("receipt_path"):
                receipt = json.loads(_retained_path(data["receipt_path"],root).read_text())
                data.update({key:receipt[key] for key in ("url","acquired_at","published_on") if receipt.get(key)})
            sources[row["id"]] = _source_file(data,checked_at=checked,root=root)
    main = json.loads((root / "evidence/multiyear-research-20261011/full-market/support/rules.json").read_text())
    star = json.loads((root / "evidence/multiyear-research-20261011/frozen-inputs-star-v1/rules.json").read_text())
    entries = []
    def fee_refs(board, start):
        stamp = "sta-20230827.html" if start >= "2023-08-28" else "mof-20080919.html"
        if start >= "2022-04-29":
            transfer = ["hkex-20220428.pdf"]
        elif start >= "2015-08-01":
            transfer = ["sse-20150701.html", "hkex-connect-20150731.pdf"]
        elif board == "SH_MAIN":
            transfer = ["csdc-20120430.pdf", "csrc-20120802.pdf", "sse-2009-factbook.pdf"]
        else:
            transfer = ["csdc-20120430.pdf"]
        return [stamp,*transfer]
    def fee_announced(start):
        if start >= "2023-08-28": return "2023-08-27"
        if start >= "2022-04-29": return "2022-04-28"
        if start >= "2015-08-01": return "2015-07-31"
        if start >= "2012-09-01": return "2012-08-02"
        if start >= "2012-06-01": return "2012-04-30"
        return "2008-09-18"
    # General SZSE rules explicitly cover its listed securities. ChiNext's
    # specific 2020/2023 quantities override them; no single-stock extrapolation.
    sz_generations = [
        ("2012-01-01","2012-12-16","2011-01-17",["szse-2011-rules.pdf","szse-2011-notice.html"]),
        ("2012-12-17","2013-08-04","2012-11-30",["szse-2012-rules.pdf","szse-2012-notice.html"]),
        ("2013-08-05","2013-11-29","2013-07-29",["szse-2013-july-rules.pdf","szse-2013-july-notice.html"]),
        ("2013-11-30","2020-08-23","2013-11-30",["szse-2013-11-rules.pdf","szse-2013-november-amendment.pdf"]),
        ("2020-08-24","2023-04-09","2020-08-21",["szse-2013-11-rules.pdf","szse-2020-chinext-special.pdf","szse-2020-chinext-effective-qa.html"]),
        ("2023-04-10","2026-07-05","2023-02-17",["szse-2023-rules.pdf","sse2023-first-listing"]),
        ("2026-07-06","9999-12-31","2026-04-24",["szse-2026-rules.pdf","szse-2026-notice.html","szse-2026-risk-notice.html"]),
    ]
    for template in main:
        board = template["board"]
        if board == "SZ_MAIN":
            for start,end,announced,refs in sz_generations:
                left,right = max(start,template["effective_from"]),min(end,template["effective_to"] if template["effective_to"] != "2026-10-09" else "9999-12-31")
                if left > right: continue
                for target in ("SZ_MAIN","CHINEXT"):
                    special = target == "CHINEXT" and left >= "2020-08-24"
                    entry = _split_entry(template,left,right,board=target,refs=[*refs,*fee_refs(board,left)],announced=max(announced,fee_announced(left)),
                        ratio="0.20" if special else "0.10",unrestricted=5 if special or left >= "2023-04-10" else 0,
                        clauses={"scope":"SZSE general 1.2; ChiNext special 1.2 / unified 2023 and 2026", "units":"general 3.3.8; ChiNext 2020 2.8 / 2023 and 2026 3.3.9", "limits":"2020 ChiNext 2.1; unified 3.3.13,3.3.15; 4.5 risk provisions"},
                        st_ratio="0.20" if special else "0.10" if left >= "2026-07-06" else "0.05",delisting_ratio="0.20" if special else "0.10",
                        low_price_policy={"kind":"minimum_tick_change", **({"minimum_price":"0.01"} if left >= "2023-04-10" else {})},
                        delisting_first_unrestricted=left >= "2023-04-10",relisting_first_unrestricted=left >= "2023-04-10",
                        transition_exceptions=sorted(TRANSITION_CODES) if special and left < "2023-04-10" else [])
                    if special:
                        entry["rule"]["max_order_quantity"] = 300000
                    entries.append(entry)
        else:
            refs = [ref for ref in template["source_refs"] if ref in sources and not ref.startswith("spdb-") and ref != "sse2013-t1"]
            applicable_dates = [sources[ref]["published_on"] for ref in refs if sources[ref].get("published_on") and sources[ref]["published_on"] <= template["effective_from"]]
            announced = max([fee_announced(template["effective_from"]),*applicable_dates])
            entries.append(_split_entry(template,template["effective_from"],template["effective_to"] if template["effective_to"] != "2026-10-09" else "9999-12-31",board=board,refs=refs,
                announced=announced,ratio="0.10",unrestricted=5 if template["effective_from"] >= "2023-04-10" else 0,
                clauses={"units":"corresponding original general stock quantity and tick clauses","limits":"2023/2026 3.3.13; risk 2023 4.4.10 or 2026 4.4.1 combined with 3.3.13"},
                st_ratio="0.10" if template["effective_from"] >= "2026-07-06" else "0.05" if template["effective_from"] >= "2023-04-10" else None,
                risk_rule_required=template["effective_from"] < "2023-04-10",
                low_price_policy={"kind":"minimum_tick_change","minimum_price":"0.01"} if template["effective_from"] >= "2023-04-10" else None,
                delisting_ratio="0.10",delisting_first_unrestricted=template["effective_from"] >= "2023-04-10",relisting_first_unrestricted=template["effective_from"] >= "2023-04-10"))
    for template in star:
        refs = [ref for ref in template["source_refs"] if ref in sources]
        after2023 = template["effective_from"] >= "2023-04-10"
        announced = "2026-04-24" if template["effective_from"] >= "2026-07-06" else "2023-02-17" if after2023 else "2019-03-01"
        entries.append(_split_entry(template,template["effective_from"],template["effective_to"] if template["effective_to"] != "2026-10-09" else "9999-12-31",board="STAR",refs=refs,
            announced=max(announced,fee_announced(template["effective_from"])),ratio="0.20",unrestricted=5,clauses=template["clauses"],st_ratio="0.20",delisting_ratio="0.20",
            low_price_policy={"kind":"minimum_tick_change","minimum_price":"0.01"} if after2023 else None,
            delisting_first_unrestricted=after2023,relisting_first_unrestricted=False))
    special, special_sources = _special_listing_rules(root, checked)
    for identity, source in special_sources.items():
        if identity in sources and sources[identity]["sha256"] != source["sha256"]:
            _fail("special_source", "特殊上市原件与制度原件身份冲突。")
        sources[identity] = source
    risk = _load_risk_review(root, checked, sources)
    delisting = _load_delisting_review(root,checked,sources)
    return compile_rules(entries,sources,special_listing_rules=special,risk_rules=risk,delisting_rules=delisting)


def resolve_rule(catalog, security, on, calendar, *, state=None, as_of=None, purpose="historical_reconstruction"):
    """Return verified fields plus exact gaps; unlimited is a known condition."""
    on = iso_date(on)
    if purpose not in {"historical_reconstruction","recorded"}:
        _fail("purpose", "制度用途须明确历史重建或实际记录。")
    def unknown(code, **extra):
        return {"status":"unknown","rule":None,"price_limits":None,"gaps":[{"code":code,"security_id":security.get("security_id"),"date":on}],**extra}
    board = security.get("board")
    if board in {"main","star","chinext"}:
        board = {"star":"STAR","chinext":"CHINEXT"}.get(board) or {"SSE":"SH_MAIN","SZSE":"SZ_MAIN"}.get(security.get("market"))
    if board not in BOARDS or security.get("market") != BOARDS[board]: return unknown("board_or_market_unverified")
    if isinstance(catalog, RuleCatalog):
        position = bisect_right(catalog.starts[board],on)-1
        candidate = catalog.by_board[board][position] if position >= 0 else None
        matches = [candidate] if candidate and on <= candidate["effective_to"] else []
    else:
        matches = [entry for entry in catalog["entries"] if entry["board"] == board and entry["effective_from"] <= on <= entry["effective_to"]]
    if len(matches) != 1: return unknown("rule_missing_or_overlapping")
    entry = matches[0]
    listing = security.get("list_date")
    if not listing: return unknown("listing_date_missing")
    listing = iso_date(listing)
    if on < listing: return unknown("not_yet_listed")
    if security.get("delist_date") and on >= iso_date(security["delist_date"]): return unknown("official_delisting_date_reached")
    try:
        calendar = prepare_calendar(calendar)
    except (ResearchBlocked,TypeError):
        return unknown("exchange_calendar_missing")
    on_position = bisect_left(calendar,on)
    if on_position >= len(calendar) or calendar[on_position] != on: return unknown("exchange_calendar_missing")
    listing_position = bisect_left(calendar,listing)
    if listing >= calendar[0] and (listing_position >= len(calendar) or calendar[listing_position] != listing): return unknown("listing_date_not_exchange_session")
    lower = bisect_left(calendar,listing); age = bisect_right(calendar,on)-lower
    if listing < calendar[0] and age <= max(entry["initial_unrestricted_sessions"],1): return unknown("listing_session_count_not_covered")
    state = state or {}
    if type(state.get("st")) is not bool or type(state.get("delisting")) is not bool: return unknown("risk_state_unknown")
    special = state.get("special_state","normal")
    if special not in {"normal","relisting","transfer","delisting","ipo"}: return unknown("special_trading_state_unresolved")
    if state["delisting"] and not state.get("delisting_start_date"): return unknown("delisting_start_date_unknown")
    if special == "relisting" and not state.get("relisting_date"): return unknown("relisting_date_unknown")
    if special == "transfer" and not state.get("transfer_date"): return unknown("transfer_date_unknown")
    for key in ("delisting_start_date", "relisting_date", "transfer_date"):
        if state.get(key) and iso_date(state[key]) > on: return unknown("special_state_date_after_session")
    if special == "delisting" and not state["delisting"]: return unknown("special_trading_state_inconsistent")
    available_day = (timestamp(as_of).astimezone(ZONE).date().isoformat() if "T" in as_of else as_of) if isinstance(as_of,str) else on
    iso_date(available_day)
    special_entry, special_age = None, None
    if special in {"relisting", "transfer"}:
        event_date = iso_date(state[special + "_date"])
        event_position = bisect_left(calendar,event_date)
        if event_date >= calendar[0] and (event_position >= len(calendar) or calendar[event_position] != event_date):
            return unknown("special_listing_date_not_exchange_session")
        code = security.get("provider_code") or security.get("code")
        matching = [item for item in catalog.get("special_listing_rules", []) if item["security_id"] == security.get("security_id")
            and item["provider_code"] == code and item["board"] == board and item["kind"] == special and item["event_date"] == event_date]
        if len(matching) > 1:
            return unknown("special_listing_rule_overlapping")
        special_entry = matching[0] if matching else None
        if special == "transfer" and special_entry is None:
            return unknown("transfer_rule_not_reviewed")
        special_age = bisect_right(calendar,on) - event_position
        initial_sessions = special_entry["initial_unrestricted_exchange_sessions"] if special_entry else 1
        if event_date < calendar[0] and special_age <= initial_sessions:
            return unknown("special_listing_session_count_not_covered")
    risk_entry = _risk_at(catalog, board, on) if state["st"] or state["delisting"] else None
    if entry.get("risk_rule_required") and (state["st"] or state["delisting"]) and risk_entry is None:
        return unknown("risk_rule_not_reviewed")
    delisting_entry = None
    if state["delisting"]:
        key = (security.get("security_id"),security.get("provider_code") or security.get("code"),state["delisting_start_date"])
        if isinstance(catalog,RuleCatalog):
            delisting_entry = catalog.delisting_events.get(key)
        else:
            matched = [item for item in catalog.get("delisting_rules",[]) if
                (item["security_id"],item["provider_code"],item["delisting_start_date"]) == key]
            if len(matched) > 1:
                return unknown("delisting_rule_overlapping")
            delisting_entry = matched[0] if matched else None
        if delisting_entry and delisting_entry["board"] != board:
            return unknown("delisting_rule_board_mismatch")
    if risk_entry:
        entry = {**entry, **{key:risk_entry[key] for key in ("st_ratio", "delisting_ratio", "st_low_price_policy", "delisting_low_price_policy", "delisting_first_unrestricted") if key in risk_entry}}
    announced = max(entry["announced_date"],special_entry["announced_date"] if special_entry else entry["announced_date"],
                    risk_entry["announced_date"] if risk_entry else entry["announced_date"],
                    delisting_entry["announced_date"] if delisting_entry else entry["announced_date"])
    refs = list(dict.fromkeys([*entry["source_refs"], *(special_entry["source_refs"] if special_entry else []),
                              *(risk_entry["source_refs"] if risk_entry else []), *(delisting_entry["source_refs"] if delisting_entry else [])]))
    originals = [catalog["sources"][ref] for ref in refs]
    observed = max([source["acquired_at"] for source in originals],key=timestamp)
    validated = max([source["validated_at"] for source in originals],key=timestamp)
    if purpose == "recorded":
        if as_of is None or "T" not in as_of or max(timestamp(observed),timestamp(validated)) > timestamp(as_of): return unknown("rule_originals_not_available_at_cutoff")
        known = observed
    else:
        # A date-only publication cannot prove an earlier cut-off on that day.
        if announced >= available_day:
            return unknown("rule_announcement_date_precision")
        known = None
    ratio = entry["price_limit_ratio"]
    if state["delisting"]: ratio = entry.get("delisting_ratio")
    elif state["st"]: ratio = entry.get("st_ratio")
    if delisting_entry:
        ratio = delisting_entry["first_session_ratio"] if on == state["delisting_start_date"] else delisting_entry["subsequent_session_ratio"]
    if ratio is None and state["st"] and not state["delisting"] and special_entry:
        ratio = special_entry.get("risk_warning_ratio")
    code = security.get("provider_code") or security.get("code")
    if state["delisting"] and code in entry.get("transition_exceptions",[]) and state["delisting_start_date"] < "2020-08-24":
        ratio = "0.10"
    unlimited = None
    if special_entry and special_age <= special_entry["initial_unrestricted_exchange_sessions"]:
        unlimited = special + "_initial_exchange_sessions"
    elif special == "relisting" and state["relisting_date"] == on:
        if not entry.get("relisting_first_unrestricted"): return unknown("relisting_rule_not_reviewed")
        unlimited = "first_relisting_session"
    elif special not in {"relisting", "transfer"}:
        if age <= entry["initial_unrestricted_sessions"]: unlimited = "ipo_initial_exchange_sessions"
        elif age == 1 and not entry["initial_unrestricted_sessions"]: return unknown("legacy_ipo_first_session_requires_specific_rule")
    if state["delisting"] and state["delisting_start_date"] == on and entry.get("delisting_first_unrestricted"): unlimited = "first_delisting_consolidation_session"
    if delisting_entry and state["delisting_start_date"] == on:
        unlimited = "first_delisting_consolidation_session" if delisting_entry["first_session_unrestricted"] else None
    if (state["delisting"] and state["delisting_start_date"] == on and risk_entry
            and risk_entry.get("delisting_transition_requires_instrument_evidence") and delisting_entry is None):
        return unknown("delisting_transition_rule_not_reviewed")
    if ratio is None and unlimited is None: return unknown("special_state_limit_rule_not_reviewed")
    evidence = {"effective_from":entry["effective_from"],"effective_to":entry["effective_to"],"known_at":known,
        "acquired_at":observed,"validated_at":validated,"source_refs":[catalog["sources"][ref]["sha256"] for ref in refs],
        "catalog_id":catalog["id"],"entry_id":entry["id"],"purpose":purpose,"clauses":entry["clauses"],
        "historical_availability":{"kind":"official_rule_date_reconstruction","announced_no_later_than_date":announced,"contemporaneous_capture":False} if purpose == "historical_reconstruction" else None}
    if risk_entry:
        evidence["risk_rule"] = {key:deepcopy(risk_entry[key]) for key in ("id", "effective_from", "effective_to", "announced_date", "clauses")}
        evidence["risk_rule"]["source_refs"] = [catalog["sources"][ref]["sha256"] for ref in risk_entry["source_refs"]]
    if delisting_entry:
        evidence["delisting_rule"] = {key:deepcopy(delisting_entry[key]) for key in
            ("id","delisting_start_date","announced_date","first_session_unrestricted","first_session_ratio",
             "subsequent_session_ratio","low_price_basis","first_session_basis","clause","physical_page") if key in delisting_entry}
        evidence["delisting_rule"]["source_refs"] = [catalog["sources"][ref]["sha256"] for ref in delisting_entry["source_refs"]]
    if special_entry:
        evidence["special_listing"] = {"entry_id":special_entry["id"], "kind":special, "event_date":special_entry["event_date"],
            "initial_unrestricted_exchange_sessions":special_entry["initial_unrestricted_exchange_sessions"],
            "source_refs":[catalog["sources"][ref]["sha256"] for ref in special_entry["source_refs"]],
            "clauses":special_entry.get("clauses"), "physical_pages":special_entry.get("physical_pages")}
    rule = deepcopy(entry["rule"])
    low_price_policy = entry.get("low_price_policy")
    if state["delisting"]:
        low_price_policy = entry.get("delisting_low_price_policy", low_price_policy)
    elif state["st"]:
        low_price_policy = entry.get("st_low_price_policy", low_price_policy)
    if delisting_entry:
        low_price_policy = delisting_entry["low_price_policy"]
    # Eligibility remains the strategy's explicit state policy. These fields
    # never certify investor permissions merely from having a market rule.
    return {"status":"known_unrestricted" if unlimited else "known","rule":rule,"rule_evidence":evidence,
        "price_limits":{"limited":not bool(unlimited),"up_ratio":None if unlimited else ratio,"down_ratio":None if unlimited else ratio,
                        "rounding":"ROUND_HALF_UP","reason":unlimited,
                        **({"low_price_policy":deepcopy(low_price_policy)} if not unlimited and low_price_policy is not None else {})},"price_limit_status":"unlimited" if unlimited else "limited",
        "listing_exchange_session":age,"special_listing_exchange_session":special_age,
        "source_refs":evidence["source_refs"],"cost_evidence":entry["cost_evidence"],
        "order_model":catalog["model"],"gaps":[]}


def resolve_next_session_rule(catalog, security, signal_date, execute_date, calendar, *, state=None,
                              as_of=None, purpose="historical_reconstruction"):
    """Project only decision-time known terms to the immediate next session.

    The actual E rule remains resolve_rule(..., on=E). A later announcement
    cannot remove a T opportunity, alter its frozen quantity, or enlarge its
    reserve. All plans use the same projection label, so even the presence of
    an as-yet unknown amendment is absent from the decision-time result.
    """
    signal_date, execute_date = iso_date(signal_date), iso_date(execute_date)
    def unknown(code):
        return {"status":"unknown", "rule":None, "price_limits":None,
                "gaps":[{"code":code, "security_id":security.get("security_id"), "date":signal_date}]}
    if purpose not in {"historical_reconstruction","recorded"}:
        _fail("purpose", "制度用途须明确历史重建或实际记录。")
    try:
        sessions = prepare_calendar(calendar)
    except (ResearchBlocked,TypeError):
        return unknown("exchange_calendar_missing")
    position = bisect_left(sessions,signal_date)
    if position >= len(sessions)-1 or sessions[position] != signal_date or sessions[position+1] != execute_date:
        return unknown("projection_requires_immediate_next_exchange_session")
    if not security.get("list_date") or iso_date(security["list_date"]) > signal_date:
        return unknown("not_listed_at_decision")
    board = security.get("board")
    if board in {"main","star","chinext"}:
        board = {"star":"STAR","chinext":"CHINEXT"}.get(board) or {"SSE":"SH_MAIN","SZSE":"SZ_MAIN"}.get(security.get("market"))
    if board not in BOARDS or security.get("market") != BOARDS[board]:
        return unknown("board_or_market_unverified")
    if as_of is None:
        if purpose == "recorded":return unknown("recorded_projection_requires_exact_cutoff")
        as_of = signal_date
    if not isinstance(as_of,str):return unknown("decision_cutoff_invalid")
    exact = timestamp(as_of) if "T" in as_of else None
    known_day = exact.astimezone(ZONE).date().isoformat() if exact else iso_date(as_of)
    if known_day != signal_date or (exact and exact > _cutoff(signal_date)):
        return unknown("decision_cutoff_outside_signal_freeze")
    if purpose == "recorded" and exact is None:return unknown("recorded_projection_requires_exact_cutoff")
    candidates = catalog.by_board[board] if isinstance(catalog,RuleCatalog) else [entry for entry in catalog["entries"] if entry["board"] == board]
    def known(entry):
        if purpose == "historical_reconstruction":return entry["announced_date"] < known_day
        return all(max(timestamp(catalog["sources"][ref]["acquired_at"]),timestamp(catalog["sources"][ref]["validated_at"])) <= exact
                   for ref in entry["source_refs"])
    available = [entry for entry in candidates if entry["effective_from"] <= execute_date and known(entry)]
    if not any(entry["effective_from"] <= signal_date for entry in available):
        return unknown("no_rule_known_at_decision")
    selected = max(available,key=lambda entry:entry["effective_from"])
    projected = deepcopy(selected)
    selected_risk = None
    if selected.get("risk_rule_required") and state and (state.get("st") or state.get("delisting")):
        risk_candidates = catalog.risk_by_board[board] if isinstance(catalog,RuleCatalog) else [entry for entry in catalog.get("risk_rules", []) if entry["board"] == board]
        available_risk = [entry for entry in risk_candidates if entry["effective_from"] <= execute_date and known(entry)]
        if not available_risk:
            return unknown("no_risk_rule_known_at_decision")
        selected_risk = max(available_risk,key=lambda entry:entry["effective_from"])
    # Reviewed segment ends often encode a replacement announced later. That
    # future end must not enter the decision. The range below is a one-session
    # planning horizon, not a statement about the law actually in force at E.
    projected["effective_to"] = execute_date
    visible = {key:value for key,value in selected.items() if key not in {"id","effective_to","rule"}}
    visible["rule"] = {key:value for key,value in selected["rule"].items() if key != "identity"}
    risk_visible = {key:value for key,value in selected_risk.items() if key not in {"id","effective_to"}} if selected_risk else None
    selected_refs = list(dict.fromkeys([*selected["source_refs"], *(selected_risk["source_refs"] if selected_risk else [])]))
    planning_id = "v04-planning-rule-" + digest({"entry":visible,"signal_date":signal_date,"execute_date":execute_date,
        **({"risk_rule":risk_visible} if risk_visible else {}),
        "source_hashes":{ref:catalog["sources"][ref]["sha256"] for ref in selected_refs}})
    projected["rule"]["identity"] = projected["id"] = planning_id
    projected_risk = {**deepcopy(selected_risk), "effective_to":execute_date, "id":planning_id} if selected_risk else None
    projection = RuleCatalog({"entries":[projected],"sources":catalog["sources"],"id":planning_id,"model":catalog["model"],
        "special_listing_rules":catalog.get("special_listing_rules", []),"risk_rules":[projected_risk] if projected_risk else [],
        "delisting_rules":catalog.get("delisting_rules",[])}).build_index()
    result = resolve_rule(projection,security,execute_date,sessions,state=state,as_of=as_of,purpose=purpose)
    if result["status"] != "unknown":
        result["planning_basis"] = "decision_time_rule_projection"
        result["rule_evidence"]["applicability"] = {"kind":"decision_time_rule_projection", "signal_date":signal_date,
            "intended_execution_date":execute_date, "legal_applicability_at_execution_certified":False,
            "execution_must_revalidate_actual_rule":True}
    return result
