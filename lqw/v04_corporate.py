"""Translate sourced distributions to the shared, idempotent account ledger.

Registration is a separate immutable close-of-day snapshot. A payment never
uses payment-day holdings, and an announced dividend is not available cash.
"""
from copy import deepcopy
from .contracts import ResearchBlocked, decimal, iso_date, money
from .store import digest, utcnow
from .v04_inputs import timestamp, cutoff
from . import v04_execution as execution


def validate_distributions(value, securities):
    if not isinstance(value, list):
        raise ResearchBlocked("v04_distributions", "分红事件须为有来源的列表。")
    seen = set()
    for event in value:
        if event.get("event_id") in seen or not event.get("event_id") or event.get("security_id") not in securities:
            raise ResearchBlocked("v04_distribution_identity", "分红事件身份重复或证券不明。")
        seen.add(event["event_id"])
        dates = [iso_date(event.get(k)) for k in ("record_date", "entitlement_date", "payment_date")]
        if dates != sorted(dates) or not event.get("source_refs") or not event.get("payment_source"):
            raise ResearchBlocked("v04_distribution_evidence", "分红须明确登记、权益、付款日期及原始来源。")
        if decimal(event.get("cash_per_share")) < 0 or event.get("payment_phase") != "after_close":
            raise ResearchBlocked("v04_distribution_policy", "自动分红须明确每股净现金及收盘后到账口径。")
        if event.get("published_at"):
            timestamp(event["published_at"])
    return value


def _registration_id(account_id, event_id):
    return "v04-entitlement-register-" + digest([account_id, event_id])


def _process_legacy(store, dataset, account_id, day, *, phase):
    events = validate_distributions(dataset.data.get("cash_distributions", []), dataset.securities)
    results = []
    for item in sorted(events, key=lambda e:(e["entitlement_date"], e["event_id"])):
        if day < item["record_date"]:
            continue
        if item.get("published_at") and timestamp(item["published_at"]) > cutoff(day):
            continue
        account = execution.get_account(store, account_id)
        register_id = _registration_id(account_id, item["event_id"])
        try:
            registration = store.get_document(register_id)
        except KeyError:
            registration = None
        if registration is None and (day > item["record_date"] or (phase == "after_close" and day == item["record_date"])):
            snapshot = registration_snapshot(store, account_id, item["security_id"], item["record_date"])
            registration = store.add_document("v04_entitlement_registration", {**snapshot,
                "corporate_event_id": item["event_id"], "source_refs": item["source_refs"], "recorded_at": utcnow()}, register_id)
        if day < item["entitlement_date"] or registration is None:
            if day >= item["entitlement_date"] and any(l["security_id"] == item["security_id"] for l in account["lots"]):
                raise ResearchBlocked("v04_distribution_registration_missing", "缺少股权登记日持仓快照，不能用当前股数猜分红。")
            continue
        entitlement_id = item["event_id"] + ":entitlement"
        if not registration["quantity"]:
            continue
        common = {"security_id": item["security_id"], "source_refs": item["source_refs"]}
        entitlement = {**common, "event_id": entitlement_id, "kind": "cash_dividend_entitlement",
            "date": max(day, item["entitlement_date"]), "economic_date": item["entitlement_date"], "cash_per_share": str(item["cash_per_share"]),
            "entitlement_quantity": registration["quantity"], "entitlement_source": register_id}
        # The ledger returns the original receipt on repeat attempts.
        results.append(_legacy_record(store, account_id, entitlement, business_event_id="auto-dividend:"+entitlement_id))
        if phase == "after_close" and day >= item["payment_date"]:
            payment_id = item["event_id"] + ":payment"
            payment = {**common, "event_id": payment_id, "kind": "cash_dividend_payment", "date": max(day, item["payment_date"]), "economic_date": item["payment_date"],
                "entitlement_event_id": entitlement_id, "amount": str(money(decimal(item["cash_per_share"])*registration["quantity"])),
                "payment_source": item["payment_source"]}
            if decimal(payment["amount"]) > 0:
                results.append(_legacy_record(store, account_id, payment, business_event_id="auto-dividend:"+payment_id))
    return results


def _legacy_record(store, account_id, event, *, business_event_id):
    try:
        old = store.get_document("v04-corporate-" + digest([account_id, event["event_id"]]))
    except KeyError:
        old = None
    if old:
        expected = {key: value for key, value in event.items() if key != "date"}
        recorded = {key: value for key, value in old["event"].items() if key != "date"}
        # Compatibility with cash entries written before the explicit economic
        # date was introduced: their original posting date was that date.
        recorded.setdefault("economic_date", old["event"]["date"])
        if expected != recorded:
            raise ResearchBlocked("v04_corporate_revision_conflict", "已登记现金事件的经济内容冲突。")
        return {"status": "already_recorded", "event_id": old["account_event_id"]}
    return execution.record_account_event(store, account_id, event, business_event_id=business_event_id)

# Versioned events keep provider rows, economic terms and availability separate.
ACTION_SCHEMA = "v04-corporate-action-1"
_ECONOMIC_FIELDS = ("security_id", "kind", "record_date", "ex_date", "pay_date", "share_available_date",
    "retained_ratio", "bonus_ratio", "cash_gross_per_share", "cash_net_per_share", "taxable_stock_per_share", "bonus_tax_acquisition_date")
_OPTIONAL_ECONOMIC_FIELDS = ("price_share_change_ratio", "price_cash_per_share")


def _action_revision(action):
    # 可选字段只在实际提供时进入版本指纹，避免让全部旧事件的版本号无谓改变。
    payload = {key: action.get(key) for key in _ECONOMIC_FIELDS}
    for key in _OPTIONAL_ECONOMIC_FIELDS:
        if key in action:
            payload[key] = action[key]
    return "v04-ca-revision-" + digest(payload)


def validate_actions(value, securities, calendar=None):
    from .v04_inputs import availability_time
    if not isinstance(value, list):
        raise ResearchBlocked("v04_corporate_actions", "公司行为须为有原件来源的事件列表。")
    seen = set()
    for action in value:
        if not isinstance(action, dict) or action.get("schema_version") != ACTION_SCHEMA:
            raise ResearchBlocked("v04_corporate_schema", "公司行为版本格式不符。")
        if action.get("security_id") not in securities or action.get("kind") not in {"distribution", "split"}:
            raise ResearchBlocked("v04_corporate_identity", "公司行为证券或类别不明。")
        record, ex = iso_date(action.get("record_date")), iso_date(action.get("ex_date"))
        if record >= ex or action.get("event_id") != "v04-ca-" + digest([action["security_id"], record, ex, action["kind"]]):
            raise ResearchBlocked("v04_corporate_identity", "权益登记须早于除权日且事件身份必须匹配。")
        if action["event_id"] in seen or action.get("revision_id") != _action_revision(action):
            raise ResearchBlocked("v04_corporate_revision", "公司行为身份重复或经济条款校验不符。")
        seen.add(action["event_id"])
        a, b, cash = (decimal(action.get(key)) for key in ("retained_ratio", "bonus_ratio", "cash_gross_per_share"))
        price_change = decimal(action.get("price_share_change_ratio", b))
        price_cash = decimal(action.get("price_cash_per_share", cash))
        if (a <= 0 or b < 0 or cash < 0 or price_change < 0 or price_cash < 0
                or (action["kind"] == "distribution" and a != 1)):
            raise ResearchBlocked("v04_corporate_terms", "公司行为股份、除权报价比例和现金条款无效。")
        for key in ("cash_net_per_share", "taxable_stock_per_share"):
            if action.get(key) is not None and decimal(action[key]) < 0:
                raise ResearchBlocked("v04_corporate_terms", "公司行为金额不得为负。")
        if cash and (not action.get("pay_date") or iso_date(action["pay_date"]) < ex):
            raise ResearchBlocked("v04_corporate_payment_date", "现金分红须有不早于除息日的真实派息日。")
        if b and (not action.get("share_available_date") or iso_date(action["share_available_date"]) < ex):
            raise ResearchBlocked("v04_corporate_share_date", "送转须有不早于除权日的股份上市日。")
        if not action.get("source_refs") or not action.get("sources"):
            raise ResearchBlocked("v04_corporate_sources", "公司行为缺少原件及时点证明。")
        refs = set(action["source_refs"])
        if any(source.get("id") not in refs for source in action["sources"]):
            raise ResearchBlocked("v04_corporate_sources", "公司行为时点证明不属于引用原件。")
        for source in action["sources"]:
            availability_time(source, source_ref=source["id"])
        historical = action.get("historical_availability")
        if historical is not None and (action.get("evidence_kind") not in {"latest_series", "reconstructed"}
                or historical != {"basis": "provider_implementation_announcement_date", "date": action.get("implementation_announcement_date"),
                                  "precision": "date", "contemporaneous_capture": False}):
            raise ResearchBlocked("v04_corporate_historical_availability", "历史公告日期重建须与实施公告字段一致，不能伪装实际记录时刻。")
        if b and action.get("taxable_stock_per_share") is not None and not action.get("tax_treatment_source_refs"):
            raise ResearchBlocked("v04_corporate_tax_evidence", "送转的应税口径必须另有实施公告或账户证据，不能从转增比例猜测。")
        if not set(action.get("tax_treatment_source_refs", [])) <= refs:
            raise ResearchBlocked("v04_corporate_tax_evidence", "税务条款来源必须有同一事件内的原件与时点证明。")
        if action.get("bonus_tax_acquisition_date") is not None:
            if not action.get("tax_treatment_source_refs") or iso_date(action["bonus_tax_acquisition_date"]) < ex:
                raise ResearchBlocked("v04_corporate_tax_evidence", "新增股份税务取得日须有规则来源且不能早于除权日。")
    return value


def normalize_dividend_rows(rows, *, security_map, source, completions=None):
    """Normalize only implemented distributions; retain all equivalent raw rows.

    A provider report-period field is not a dividend identity. Different report
    periods may describe one payment. Conflicts are returned and never replaced
    simply because another response was downloaded later.
    """
    from .v04_inputs import availability_time
    from decimal import Decimal
    if not isinstance(source, dict) or not source.get("id"):
        raise ResearchBlocked("v04_corporate_sources", "分红原件必须明确摘要和可得时点。")
    availability_time(source, source_ref=source["id"])
    reverse = {}
    for sid, codes in security_map.items():
        aliases = [codes] if isinstance(codes, str) else codes
        if not isinstance(aliases, list) or not aliases or any(not isinstance(code, str) or not code for code in aliases):
            raise ResearchBlocked("v04_corporate_security_map", "历史证券地址须为一个代码或明确代码列表。")
        for code in aliases:
            if code in reverse and reverse[code] != sid:
                raise ResearchBlocked("v04_corporate_security_map", "同一供应商证券代码不能映射到多个证券身份。")
            reverse[code] = sid
    def date_value(value):
        if not value:
            return None
        value = str(value)
        return iso_date(value[:4] + "-" + value[4:6] + "-" + value[6:] if len(value) == 8 else value)
    actions, issues, conflicts, no_distributions = {}, [], set(), []
    for index, row in enumerate(rows):
        sid = reverse.get(row.get("ts_code"))
        if sid is None or row.get("div_proc") != "实施":
            continue
        raw_ref = {"source_ref": source["id"], "row_index": index, "row_sha256": digest(row), "report_period": row.get("end_date")}
        observed_dates = {key:row.get(key) for key in ("ann_date", "imp_ann_date", "record_date", "ex_date", "pay_date", "div_listdate")}
        missing = [key for key in ("cash_div_tax", "stk_div") if row.get(key) in (None, "")]
        if missing:
            issues.append({"code":"corporate_terms_unknown", "security_id":sid, "missing_fields":missing,
                           "dates":observed_dates, "raw_row":raw_ref, "original_row":deepcopy(row)})
            continue
        try:
            cash = decimal(row["cash_div_tax"])
            bonus = decimal(row["stk_div"])
            components = [decimal(row[k]) for k in ("stk_bo_rate", "stk_co_rate") if row.get(k) not in (None, "")]
            if cash < 0 or bonus < 0 or any(value < 0 for value in components):
                raise ValueError("negative_distribution_terms")
            # A known total does not require both provider component fields.
            # Known nonnegative components nevertheless cannot exceed that total.
            parts = sum(components, Decimal(0))
            if parts > bonus or (len(components) == 2 and parts != bonus):
                raise ValueError("bonus_components_conflict")
            if cash == 0 and bonus == 0:
                no_distributions.append({"status":"no_distribution", "security_id":sid, "dates":observed_dates,
                    "source_refs":[source["id"]], "sources":[deepcopy(source)], "raw_row":raw_ref})
                continue
            record, ex = date_value(row.get("record_date")), date_value(row.get("ex_date"))
            if not record or not ex:
                raise ValueError("registration_or_ex_date_missing")
            action = {"schema_version": ACTION_SCHEMA, "event_id": "v04-ca-" + digest([sid, record, ex, "distribution"]),
                "security_id": sid, "kind": "distribution", "record_date": record, "ex_date": ex,
                "pay_date": date_value(row.get("pay_date")) if cash else None,
                "share_available_date": date_value(row.get("div_listdate")) if bonus else None,
                "retained_ratio": "1", "bonus_ratio": str(bonus), "cash_gross_per_share": str(cash),
                # cash_div is a provider-wide after-tax figure, not proof of this
                # account's holding-period tax. Keep it only as raw evidence.
                "cash_net_per_share": None, "taxable_stock_per_share": "0" if not bonus else None,
                "announcement_date": date_value(row.get("ann_date")),
                "implementation_announcement_date": date_value(row.get("imp_ann_date")),
                "source_refs": [source["id"]], "sources": [deepcopy(source)], "raw_rows": [raw_ref],
                "provider_stock_components": {key: row.get(key) for key in ("stk_bo_rate", "stk_co_rate")},
                "evidence_kind": source.get("evidence_kind", "recorded")}
            if action["evidence_kind"] in {"latest_series", "reconstructed"} and action["implementation_announcement_date"]:
                action["historical_availability"] = {"basis": "provider_implementation_announcement_date", "date": action["implementation_announcement_date"],
                                                       "precision": "date", "contemporaneous_capture": False}
                action["sources"][0]["historical_publication_date"] = action["implementation_announcement_date"]
                action["sources"][0]["historical_date_basis"] = "provider_implementation_announcement_date"
            action["revision_id"] = _action_revision(action)
            validate_actions([action], security_map)
            identity = action["event_id"]
            previous = actions.get(identity)
            if previous and previous["revision_id"] != action["revision_id"]:
                conflicts.add(identity)
                issues.append({"code": "corporate_terms_conflict", "security_id": sid, "event_id": identity, "dates":observed_dates,
                    "raw_row": raw_ref, "original_row":deepcopy(row)})
            elif previous:
                previous["raw_rows"].append(raw_ref)
            else:
                actions[identity] = action
        except (ResearchBlocked, ValueError, TypeError):
            issues.append({"code": "corporate_row_incomplete", "security_id": sid, "dates":observed_dates,
                "raw_row": raw_ref, "original_row":deepcopy(row)})
    for issue in issues:
        issue["source_refs"] = [source["id"]]
        issue["sources"] = [deepcopy(source)]
    result = {"actions": [value for key, value in sorted(actions.items()) if key not in conflicts], "issues": issues,
              "no_distributions":no_distributions}
    return complete_normalized_dividends(result, completions) if completions is not None else result


def complete_normalized_dividends(normalized, completions):
    """Apply announcement-backed completions to exact unresolved provider rows.

    Empty provider fields remain unknown unless an explicit completion names the
    source-issue identity. Originals are retained separately from active issues.
    """
    from .v04_corporate_evidence import issue_identity
    from .v04_inputs import availability_time
    if not isinstance(completions, list):
        raise ResearchBlocked("v04_corporate_completions", "公司行为补全清单须为列表。")
    result = deepcopy(normalized)
    lookup = {issue_identity(issue): issue for issue in result["issues"]}
    used, actions, records = set(), [], []
    for completion in completions:
        if not isinstance(completion, dict) or set(completion) != {"issue_id", "terms", "source"}:
            raise ResearchBlocked("v04_corporate_completions", "每项补全须明确原问题身份、完整条款和公告来源。")
        identity = completion["issue_id"]
        if identity not in lookup or identity in used:
            raise ResearchBlocked("v04_corporate_completion_identity", "补全未匹配原始问题或重复指定同一问题。")
        proof = completion["source"]
        if (not isinstance(proof, dict) or not proof.get("id")
                or availability_time(proof, source_ref=proof["id"]) is None):
            raise ResearchBlocked("v04_corporate_completion_source", "补全须有绑定公告原件的发布时间或实际取得证明。")
        issue = lookup[identity]
        action = complete_source_issue(issue, completion["terms"], source=completion["source"])
        action["sources"] = list({digest(s): deepcopy(s) for s in issue.get("sources", []) + action["sources"]}.values())
        action["raw_rows"] = [deepcopy(issue["raw_row"])]
        actions.append(action)
        records.append({"issue_id": identity, "original_issue": issue, "event_id": action["event_id"],
                        "revision_id": action["revision_id"], "completion_source_ref": completion["source"]["id"]})
        used.add(identity)
    merged = merge_actions(result["actions"], actions)
    if merged["issues"]:
        raise ResearchBlocked("v04_corporate_completion_conflict", "补全条款与已有公司行为冲突。")
    result["actions"] = merged["actions"]
    result["issues"] = [issue for issue in result["issues"] if issue_identity(issue) not in used]
    result["completed_issues"] = result.get("completed_issues", []) + records
    return result


def merge_actions(*groups):
    """Merge matching source versions without choosing an unproved revision."""
    found, conflicts, variants = {}, set(), {}
    def merge_sources(target, incoming):
        for key in ("sources", "raw_rows"):
            items = {digest(value): value for value in target.get(key, []) + incoming.get(key, [])}
            target[key] = list(items.values())
        target["source_refs"] = sorted(set(target["source_refs"] + incoming["source_refs"]))
    for group in groups:
        for action in group:
            identity = action["event_id"]
            if identity in found and found[identity]["revision_id"] != action["revision_id"]:
                conflicts.add(identity)
                values = variants.setdefault(identity, {found[identity]["revision_id"]: found[identity]})
                if action["revision_id"] in values:
                    merge_sources(values[action["revision_id"]], action)
                else:
                    values[action["revision_id"]] = deepcopy(action)
            elif identity in found:
                merge_sources(found[identity], action)
            else:
                found[identity] = deepcopy(action)
    issues = []
    for identity in sorted(conflicts):
        actions = list(variants[identity].values())
        issues.append({"code": "corporate_terms_conflict", "event_id": identity,
            "security_id": found[identity]["security_id"],
            "dates": {"record_date": found[identity]["record_date"], "ex_date": found[identity]["ex_date"]},
            "source_refs": sorted({ref for action in actions for ref in action["source_refs"]}),
            "sources": list({digest(source): source for action in actions for source in action["sources"]}.values()),
            "conflicting_actions": actions})
    return {"actions": [value for key, value in sorted(found.items()) if key not in conflicts], "issues": issues}


def account_events(store, account_id):
    from .v04_runtime_history import account_events as history_view
    return history_view(store, account_id)


def registration_snapshot(store, account_id, security_id, record_date):
    """Rebuild the record-date close from immutable economic events, not today.

    A later empty portfolio does not erase its past dividend entitlement.
    Snapshot references are retained so migration can recompute the same result.
    """
    return registration_from_events(account_events(store, account_id), account_id, security_id, record_date)


def registration_from_events(events, account_id, security_id, record_date):
    """Pure snapshot reconstruction, also used by import and adversarial tests."""
    if not events:
        raise ResearchBlocked("v04_corporate_registration_history", "账户历史不存在，不能重建登记权益。")
    if hasattr(events, "registration_context"):
        context = events.registration_context(account_id, record_date)
        selected, initial, tip = context["selected"], context["genesis"], context["tip"]
        economic_events = context["economic_events"]
    else:
        if any(event["account_id"] != account_id for event in events):
            raise ResearchBlocked("v04_corporate_registration_account", "登记重建包含其他账户的事件。")
        selected = initial = events[0]
        tip = events[-1]
        for event in events[1:]:
            state = event["state"]
            if state.get("latest_balance_date") and state["latest_balance_date"] <= record_date:
                selected = event
        economic_events = iter(events)
    lots = [deepcopy(lot) for lot in selected["state"]["lots"]
            if lot["security_id"] == security_id and lot["buy_date"] <= record_date]
    # Reconstruct tax FIFO by economic date when a late event is first seen.
    # Tax-close journal postings may themselves have happened after record day.
    from .v04_corporate_ledger import initial_tax_lots, _tax_close
    genesis = deepcopy(initial["state"])
    tax_state = {**genesis, "tax_lots": initial_tax_lots(genesis["lots"]), "tax_sales": [], "tax_days": {}, "corporate_rights": {}, "tax_payables": {}}
    by_day, reconstruction_ids = {}, []
    for event in economic_events:
        if event["event_type"] == "opening_execution":
            date = event["details"]["execute_date"]
            if date <= record_date:
                by_day.setdefault(date, []).extend(event["details"]["fills"])
                reconstruction_ids.append(event["state"]["last_event_id"])
        elif event["event_type"] == "corporate_event":
            item = event["details"]["event"]
            if item.get("kind") == "corporate_action_stage" and item.get("stage") == "shares" and item["action"]["ex_date"] <= record_date:
                # A previously settled share event contains its verified tax
                # state. Later trading dates are still replayed below.
                tax_state["tax_lots"] = deepcopy(event["state"]["tax_lots"])
                tax_state["tax_days"] = deepcopy(event["state"]["tax_days"])
    if genesis.get("corporate_policy"):
        for date, fills in sorted(by_day.items()):
            if date not in tax_state["tax_days"]:
                tax_state = _tax_close(tax_state, {"date": date, "fills": fills})
        tax_lots = [deepcopy(lot) for lot in tax_state["tax_lots"] if lot["security_id"] == security_id and lot["acquisition_date"] <= record_date]
    else:
        tax_lots = initial_tax_lots(lots)
    return {"account_id": account_id, "security_id": security_id, "record_date": record_date,
            "quantity": sum(lot["quantity"] for lot in lots), "lots": lots, "tax_lots": tax_lots,
            "account_event_id": selected["state"]["last_event_id"],
            "reconstruction_tip_event_id": tip["state"]["last_event_id"],
            "reconstruction_event_ids": reconstruction_ids}


def _stage(store, account_id, day, action, stage, **extra):
    identity = action["event_id"] + ":" + stage
    event = {"kind": "corporate_action_stage", "event_id": identity, "security_id": action["security_id"],
             "date": day, "source_refs": action["source_refs"], "stage": stage, "action": deepcopy(action), **extra}
    if action.get("historical_availability"):
        event["availability_basis"] = "historical_date_reconstruction"
    try:
        old = store.get_document("v04-corporate-" + digest([account_id, identity]))
    except KeyError:
        old = None
    if old:
        if old["event"]["action"]["revision_id"] != action["revision_id"]:
            raise ResearchBlocked("v04_corporate_revision_conflict", "已记账公司行为出现另一经济版本，须明确核对更正。")
        return {"status": "already_recorded", "event_id": old["account_event_id"]}
    return execution.record_account_event(store, account_id, event, business_event_id="corporate-action:" + identity)


def _block(store, account_id, day, action, reason, *, operations, details=None, source_issue=None, registration=None, issue_observation=None):
    identity_values = [account_id, action["event_id"], action["revision_id"], reason]
    if source_issue is not None:
        identity_values.append(action["security_id"])
    identity = "v04-corporate-review-" + digest(identity_values)
    state = execution.get_account(store, account_id)
    if identity in state.get("corporate_blocks", {}):
        return {"status": "review_required", "review_id": identity, "reason": reason}
    block = {"id": identity, "security_id": action["security_id"], "event_id": action["event_id"], "revision_id": action["revision_id"],
             "reason": reason, "operations": operations, "source_refs": action["source_refs"], "detected_on": day,
             "required_evidence": details or "补充有来源的实施条款或账户实际分配记录；保留原登记日和受影响成交。"}
    event = {"kind": "corporate_action_stage", "event_id": identity, "security_id": action["security_id"],
             "date": day, "source_refs": action["source_refs"], "stage": "block", "block": block}
    if source_issue is not None:
        block["source_issue"] = deepcopy(source_issue)
        block["issue_id"] = action["event_id"]
        event["source_issue"] = deepcopy(source_issue)
        event["issue_observation"] = deepcopy(issue_observation)
        block["issue_observation"] = deepcopy(issue_observation)
        if registration is not None:
            event["registration"] = deepcopy(registration)
    execution.record_account_event(store, account_id, event, business_event_id="corporate-review:" + identity)
    return {"status": "review_required", "review_id": identity, "reason": reason}


def _process_source_issues(store, dataset, account_id, day, *, phase):
    """Keep incomplete originals local to actual historical share ownership."""
    from .v04_corporate_evidence import issue_dates, issue_identity, issue_source_refs, issue_may_affect_account, issue_observation
    account = execution.get_account(store, account_id)
    exposed, _ = _corporate_scope(account)
    if not exposed:
        return []
    resolved = {(row["resolved_issue_id"], row.get("security_id")) for row in account.get("corporate_reviews", []) if row.get("resolved_issue_id")}
    query = getattr(dataset, "iter_corporate_issues", None)
    issues = query(securities=sorted(exposed), through_date=day) if query else (
        issue for issue in dataset.data.get("corporate_action_issues", [])
        if issue.get("security_id") is None or issue["security_id"] in exposed)
    events, result = None, []
    for issue in issues:
        identity = issue_identity(issue)
        dates = issue_dates(issue)
        evidence_kind = getattr(dataset, "evidence", dataset.data.get("evidence_kind", "synthetic"))
        observation = issue_observation(issue, account, evidence_kind=evidence_kind, day=day, phase=phase)
        if observation is None:
            continue
        if not issue_may_affect_account(issue, account, day, phase=phase):
            continue
        for sid in sorted(exposed if issue.get("security_id") is None else {issue["security_id"]}):
            if (identity, sid) in resolved:
                continue
            if not issue_may_affect_account({**issue, "security_id": sid}, account, day, phase=phase):
                continue
            registration = None
            record = dates["record_date"]
            if record:
                if events is None:
                    events = account_events(store, account_id)
                registration = registration_from_events(events, account_id, sid, record)
                if not registration["quantity"]:
                    continue
            refs = issue_source_refs(issue) or ["v04-dataset-" + getattr(dataset, "identity", digest(issue))]
            stub = {"security_id": sid, "event_id": identity, "revision_id": identity, "source_refs": refs}
            result.append(_block(store, account_id, day, stub, "corporate_original_incomplete",
                operations=["execution", "new_buy", "valuation"], source_issue=issue, registration=registration,
                issue_observation={"evidence_kind": evidence_kind, "phase": phase, "proof": observation},
                details="账户可能在该事件登记时持有股份；请补齐这条原件的登记、除权、现金或股份条款。旧原件仍保留。"))
            # The next original must bind the new immutable ledger tip too.
            events = None
    return result


def opening_after_actions(dataset, account, day, rows):
    """Clear conservative row flags only against completed exact revisions."""
    from .v04_corporate_evidence import validate_market_check, issue_affects_market, issue_identity, issue_source_refs
    result = dict(rows)
    resolved = {(row["resolved_issue_id"], row.get("security_id")) for row in account.get("corporate_reviews", []) if row.get("resolved_issue_id")}
    registered_sources = {source["id"] for source in dataset.data.get("source_manifest", [])
        if isinstance(source, dict) and isinstance(source.get("id"), str)}
    for sid, row in result.items():
        if not row.get("corporate_action_pending") and not row.get("share_unit_changed"):
            continue
        check = row.get("corporate_action_check")
        if check is None:
            continue
        validate_market_check(check, day)
        if not check["coverage_complete"]:
            continue
        scan = dataset.data.get("corporate_scan_coverage")
        if scan is not None and (not isinstance(scan, dict) or scan.get("complete") is not True
                or not scan.get("start_date", "9999-12-31") <= day <= scan.get("end_date", "0001-01-01")
                or not {"ann_date", "imp_ann_date"} <= set(scan.get("date_fields", []))
                or not scan.get("source_refs") or not set(scan["source_refs"]) <= set(check["source_refs"])):
            continue
        if any(block["security_id"] == sid and "execution" in block.get("operations", []) for block in account.get("corporate_blocks", {}).values()):
            continue
        query = getattr(dataset, "iter_corporate_issues", None)
        issues = list(query(securities=[sid]) if query else (issue for issue in dataset.data.get("corporate_action_issues", []) if issue.get("security_id") in (None, sid)))
        market_issues = {issue_identity(issue) for issue in issues if issue_affects_market(issue, day)}
        if market_issues != set(check["unresolved_issue_ids"]) or any((identity, sid) not in resolved for identity in market_issues):
            continue
        actions = [action for action in _selected_actions(dataset, securities=[sid], through_date=day) if action["ex_date"] == day]
        if set(check["effect_revisions"]) != {action["revision_id"] for action in actions}:
            continue
        check_refs = set(check["source_refs"])
        issue_refs = {}
        for issue in issues:
            if issue_identity(issue) in market_issues:
                issue_refs.setdefault(issue_identity(issue), set()).update(issue_source_refs(issue))
        event_refs = [set(action["source_refs"]) for action in actions] + list(issue_refs.values())
        allowed_refs = registered_sources | {ref for group in event_refs for ref in group}
        for contract in dataset.data.get("refresh_contracts", {}).get(sid, []):
            coverage = contract.get("corporate_coverage", {})
            if coverage.get("start_date", "9999-12-31") <= day <= coverage.get("end_date", "0001-01-01"):
                allowed_refs.update(coverage.get("source_refs", []))
        field_refs = row.get("field_source_refs", {}).get("corporate_action_check")
        if (not check_refs <= allowed_refs or any(not refs & check_refs for refs in event_refs)
                or (field_refs is not None and check_refs != set(field_refs))):
            continue
        actions.extend(right["action"] for right in account.get("corporate_rights", {}).values()
            if right["action"]["security_id"] == sid and right["action"]["ex_date"] == day
            and right["action"].get("resolved_source_issue_id") in market_issues
            and right["action"]["event_id"] not in {action["event_id"] for action in actions})
        if not actions and not market_issues:
            continue
        complete = True
        for action in actions:
            right = account.get("corporate_rights", {}).get(action["event_id"])
            share_change = decimal(action["retained_ratio"]) != 1 or decimal(action["bonus_ratio"]) != 0
            known_versions = {right["action"]["revision_id"], *(value["revision_id"] for value in right.get("action_versions", []))} if right else set()
            if (right is None or action["revision_id"] not in known_versions
                    or not right["entitled"] or not right.get("shares_applied" if share_change else "prices_adjusted")):
                complete = False
                break
        if complete:
            # Only this execution copy changes. Large unrelated day rows and
            # all nested source/rule evidence retain their immutable contents.
            row = dict(row)
            result[sid] = row
            row["corporate_action_pending"] = False
            row["share_unit_changed"] = False
            row["corporate_action_settlement"] = {"date": day, "verified_revisions": list(check["effect_revisions"]),
                "settled_revisions": [account["corporate_rights"][action["event_id"]]["action"]["revision_id"] for action in actions],
                "resolved_issue_ids": sorted(market_issues),
                # Bind the immutable entitlement evidence, not the current
                # account tip, which necessarily changes after execution.
                "registration_ids": sorted(_registration_id(account["account_id"], action["event_id"]) for action in actions),
                "resolution_event_ids": sorted(review["event_id"] for review in account.get("corporate_reviews", [])
                    if (review.get("resolved_issue_id"), review.get("security_id")) in {(identity, sid) for identity in market_issues})}
    return result


def _close_taxes(store, account_id, day, *, include_today):
    account = execution.get_account(store, account_id)
    if not account.get("corporate_policy"):
        return []
    by_day = {}
    last_closed = max(account["tax_days"], default="0001-01-01")
    history = account_events(store, account_id)
    for date in history.opening_dates(after=last_closed, through=day):
        if date < day or (include_today and date == day):
            by_day[date] = history.tax_fills(date)
    results = []
    for date, fills in sorted(by_day.items()):
        unresolved = any(plan["execute_date"] == date and any(order["status"] == "unknown" for order in plan["orders"])
                         for plan in account["active_plans"].values()) or any(order.get("last_attempt_date") == date and order.get("last_attempt_status") == "unknown"
                         for order in account["pending_sells"].values())
        if unresolved:
            continue
        if date in account["tax_days"]:
            if account["tax_days"][date] != digest(fills):
                raise ResearchBlocked("v04_corporate_tax_day_changed", "已结算日出现新增成交，须有依据地重新核对税务。")
            continue
        identity = "tax-close:" + date
        event = {"kind": "corporate_action_stage", "event_id": identity, "security_id": "__account__", "date": day,
                 "source_refs": [fill["order_id"] for fill in fills] or [account["last_event_id"]],
                 "stage": "tax_close", "tax_date": date, "fills": fills}
        results.append(execution.record_account_event(store, account_id, event, business_event_id=identity))
        account = execution.get_account(store, account_id)
    return results


def _corporate_scope(account):
    """Economic exposure outlives current holdings and listing eligibility."""
    # An unrelated company's old distribution cannot change this account.
    # Tax sales preserve the history of now-empty holdings for late notices.
    exposed = {lot["security_id"] for lot in account["lots"]}
    exposed.update(sale["security_id"] for sale in account.get("tax_sales", []))
    exposed.update(order["security_id"] for order in account["pending_sells"].values())
    exposed.update(order["security_id"] for plan in account["active_plans"].values() for order in plan["orders"]
                   if order["status"] in {"pending", "unknown"})
    # Unpaid cash and unresolved reviews must not disappear with the last sale.
    # Every retained right is also looked up by identity below, including fully
    # settled rights, so a later conflicting revision cannot evade review.
    unpaid = {identity: value for identity, value in account.get("receivables", {}).items()
              if decimal(value["remaining_amount"]) != 0}
    exposed.update(value["security_id"] for value in unpaid.values())
    exposed.update(value["security_id"] for value in account.get("corporate_blocks", {}).values())
    identities = set(account.get("corporate_rights", {})) | set(unpaid)
    identities.update(value["event_id"] for value in account.get("corporate_blocks", {}).values())
    return exposed, identities


def _selected_actions(dataset, *, securities=None, event_ids=None, through_date=None):
    """Use the indexed Dataset API; simple legacy test views stay compatible."""
    query = getattr(dataset, "iter_corporate_actions", None)
    if query is not None:
        actions = list(query(securities=securities, event_ids=event_ids, through_date=through_date))
    else:
        ids = None if securities is None else set(securities)
        events = None if event_ids is None else set(event_ids)
        actions = [deepcopy(action) for action in dataset.data.get("corporate_actions", [])
                   if (ids is None or action["security_id"] in ids) and (events is None or action["event_id"] in events)
                   and (through_date is None or action["record_date"] <= through_date)]
    # Querying retains all versions. Never resolve duplicates by dictionary
    # insertion order, even when a newly acquired version appears last.
    return validate_actions(actions, dataset.securities)


def _relevant_actions(dataset, account, day):
    exposed, identities = _corporate_scope(account)
    selected = {action["event_id"]: action for action in _selected_actions(dataset, securities=sorted(exposed), through_date=day)} if exposed else {}
    # Fetch old event identities as one bounded scope. Their securities may no
    # longer be held, active, or even included in this dataset's trading scope.
    missing = sorted(identities - set(selected))
    if missing:
        selected.update({action["event_id"]: action for action in _selected_actions(dataset, event_ids=missing, through_date=day)})
    for identity, right in account.get("corporate_rights", {}).items():
        action = selected.get(identity, right["action"])
        shares = decimal(action["retained_ratio"]) != 1 or decimal(action["bonus_ratio"]) != 0
        done = right["entitled"] and (right["paid"] or not decimal(action["cash_gross_per_share"])) and (right["shares_applied"] if shares else right.get("prices_adjusted"))
        known_versions = [right["action"]["revision_id"], *[version["revision_id"] for version in right.get("action_versions", [])]]
        if not done or action["revision_id"] not in known_versions:
            selected[identity] = action
        elif identity in selected:
            selected.pop(identity)
    return sorted(selected.values(), key=lambda item:(item["record_date"], item["event_id"]))


def _no_account_effect(account, action, registration, day):
    """Prove an old event has neither historical rights nor old-basis orders.

    The immutable input retains the action. Reconsider it on each observation;
    a negative result is never stored as a permanent account-state exemption.
    Ex-day processing stays unchanged so market settlement proofs still exist.
    """
    if (action["ex_date"] >= day or type(registration.get("quantity")) is not int
            or registration["quantity"] != 0 or registration.get("lots") != []
            or registration.get("tax_lots") != []):
        return False
    sid, identity = action["security_id"], action["event_id"]
    if (identity in account.get("corporate_rights", {})
            or any(value.get("security_id") == sid for value in account.get("receivables", {}).values())
            or any(value.get("security_id") == sid for value in account.get("corporate_blocks", {}).values())
            or any(value.get("security_id") == sid for value in account.get("valuation_reviews", {}).values())
            or any(value.get("corporate_event_id") == identity or value.get("security_id") == sid
                   for value in account.get("corporate_reviews", []))
            or any(key == identity or key.startswith(identity + ":") for key in account.get("tax_payables", {}))):
        return False
    orders = [order for plan in account["active_plans"].values() for order in plan["orders"]]
    orders.extend(account["pending_sells"].values())
    for order in orders:
        if order["security_id"] != sid or order["status"] not in {"pending", "unknown"}:
            continue
        # Keep all sells on the established lot-driven path, including late
        # events and incomplete old-lot evidence. Only a proven new-basis buy
        # can be ignored here.
        if order["side"] != "buy" or iso_date(order["signal_date"]) < action["ex_date"]:
            return False
    return True


def process(store, dataset, account_id, day, *, phase):
    """Settle each observable phase; source gaps become explicit local reviews."""
    from datetime import datetime, time
    from .v04_inputs import availability_time, ZONE
    from .v04_corporate_ledger import transition
    if phase not in {"before_open", "after_close"}:
        raise ResearchBlocked("v04_corporate_phase", "公司行为处理阶段必须是开盘前或收盘后。")
    iso_date(day)
    results = _process_legacy(store, dataset, account_id, day, phase=phase)
    account = execution.get_account(store, account_id)
    results.extend(_close_taxes(store, account_id, day, include_today=phase == "after_close"))
    results.extend(_process_source_issues(store, dataset, account_id, day, phase=phase))
    account = execution.get_account(store, account_id)
    instant = datetime.combine(datetime.fromisoformat(day).date(), time(9, 30) if phase == "before_open" else time(21, 30), ZONE)
    for candidate in _relevant_actions(dataset, account, day):
        if candidate["record_date"] > day or (candidate["record_date"] == day and phase != "after_close"):
            continue
        reconstructed = (account["mode"] == "historical_replay" and candidate.get("historical_availability")
                         and candidate["historical_availability"]["date"] < day)
        visible = [source for source in candidate["sources"] if (reconstructed and source.get("historical_publication_date") and source["historical_publication_date"] < day) or (availability_time(source, source_ref=source["id"]) <= instant
                   and (account["mode"] != "live" or max(timestamp(source["acquired_at"]), timestamp(source["validated_at"])) <= instant))]
        if not visible or not set(candidate.get("tax_treatment_source_refs", [])) <= {source["id"] for source in visible}:
            continue
        action = deepcopy(candidate)
        action["sources"] = visible
        action["source_refs"] = sorted({source["id"] for source in visible})
        action["raw_rows"] = [row for row in action.get("raw_rows", []) if row["source_ref"] in action["source_refs"]]
        account = execution.get_account(store, account_id)
        if not account.get("corporate_policy"):
            results.append(_block(store, account_id, day, action, "corporate_policy_missing", operations=["execution", "new_buy", "valuation"]))
            continue
        right = account["corporate_rights"].get(action["event_id"])
        if right and right["action"]["revision_id"] != action["revision_id"]:
            if action["revision_id"] not in [version["revision_id"] for version in right.get("action_versions", [])]:
                results.append(_block(store, account_id, day, action, "corporate_revision_conflict", operations=["execution", "new_buy", "valuation"]))
                continue
        if right:
            action = right["action"]
        register_id = _registration_id(account_id, action["event_id"])
        if not right:
            registration = registration_snapshot(store, account_id, action["security_id"], action["record_date"])
            if _no_account_effect(account, action, registration, day):
                try:
                    store.get_document(register_id)
                except KeyError:
                    results.append({"status": "no_account_effect", "event_id": action["event_id"],
                        "revision_id": action["revision_id"], "security_id": action["security_id"],
                        "record_date": action["record_date"], "source_refs": list(action["source_refs"]),
                        "account_event_id": registration["account_event_id"],
                        "reconstruction_tip_event_id": registration["reconstruction_tip_event_id"]})
                    continue
                # An interrupted registration already has durable evidence;
                # resume its existing lifecycle rather than leaving an orphan.
            document = {**registration, "corporate_event_id": action["event_id"], "source_refs": action["source_refs"], "recorded_at": utcnow()}
            try:
                stored = store.get_document(register_id)
            except KeyError:
                stored = store.add_document("v04_entitlement_registration", document, register_id)
            if any(stored.get(key) != value for key, value in registration.items()
                   if key != "reconstruction_tip_event_id" or key in stored):
                raise ResearchBlocked("v04_corporate_registration_conflict", "已保存登记快照与当前历史重建不一致。")
            results.append(_stage(store, account_id, day, action, "register", registration=registration, registration_id=register_id))
            right = execution.get_account(store, account_id)["corporate_rights"][action["event_id"]]
        if day < action["ex_date"]:
            continue
        late = action["ex_date"] < day or (phase == "after_close" and day == action["ex_date"])
        if not right["entitled"]:
            try:
                results.append(_stage(store, account_id, day, action, "entitlement", registration_id=register_id, late_observation=late))
            except ResearchBlocked as error:
                results.append(_block(store, account_id, day, action, error.code, operations=["new_buy", "valuation"]))
        has_shares = decimal(action["retained_ratio"]) != 1 or decimal(action["bonus_ratio"]) != 0
        if has_shares and not right["shares_applied"]:
            try:
                results.append(_stage(store, account_id, day, action, "shares", registration_id=register_id, late_observation=late))
            except ResearchBlocked as error:
                results.append(_block(store, account_id, day, action, error.code, operations=["execution", "new_buy", "valuation"]))
        elif not has_shares and not right.get("prices_adjusted"):
            results.append(_stage(store, account_id, day, action, "price_adjustment", late_observation=late))
        right = execution.get_account(store, account_id)["corporate_rights"][action["event_id"]]
        if phase == "after_close" and action.get("pay_date") and day >= action["pay_date"] and right["entitled"] and not right["paid"]:
            results.append(_stage(store, account_id, day, action, "payment", late_observation=action["pay_date"] < day))
    if phase == "after_close" and account.get("corporate_policy"):
        account = execution.get_account(store, account_id)
        identity = "tax-settlement:" + day + ":" + digest([account["corporate_rights"], account["tax_sales"], account["cash"], account["tax_payables"]])
        event = {"kind": "corporate_action_stage", "event_id": identity, "security_id": "__account__", "date": day,
                 "source_refs": [account["last_event_id"]], "stage": "tax_settlement"}
        if transition(account, event) != account:
            results.append(execution.record_account_event(store, account_id, event, business_event_id=identity))
    return results


def mechanical_reference(actions, previous_close, *, tick, up_ratio, down_ratio, low_price_policy=None):
    """Transform a close into E's units using explicit, already-visible terms.

    The caller owns event coverage and availability. This function never
    infers that a missing dividend request means that there was no event.
    """
    from decimal import Decimal, ROUND_HALF_UP
    from .v04_price_limits import price_band
    close, quantum = decimal(previous_close), decimal(tick)
    up, down = decimal(up_ratio), decimal(down_ratio)
    if close <= 0 or quantum <= 0 or not 0 <= up <= 1 or not 0 <= down < 1:
        raise ResearchBlocked("v04_corporate_reference", "除权参考价需要有效收盘价、价格单位和明确涨跌幅。")
    events = list(actions)
    if len({action["ex_date"] for action in events}) > 1 or len({action["security_id"] for action in events}) > 1:
        raise ResearchBlocked("v04_corporate_reference", "一次参考价转换只能处理同一证券同一除权日。")
    if len({action["event_id"] for action in events}) != len(events):
        raise ResearchBlocked("v04_corporate_reference", "同一公司行为不能重复调整价格。")
    quantity_factor = Decimal(1)
    for action in sorted(events, key=lambda value:value["event_id"]):
        validate_actions([action], {action["security_id"]: {}})
        quantity_current = decimal(action["retained_ratio"]) + decimal(action["bonus_ratio"])
        price_current = decimal(action["retained_ratio"]) + decimal(action.get("price_share_change_ratio", action["bonus_ratio"]))
        if price_current <= 0:
            raise ResearchBlocked("v04_corporate_reference", "公司行为的除权价格因子必须为正数。")
        quantity_factor *= quantity_current
        close = (close - decimal(action.get("price_cash_per_share", action["cash_gross_per_share"]))) / price_current
    def price(number):
        return (number / quantum).quantize(Decimal(1), rounding=ROUND_HALF_UP) * quantum
    reference = price(close)
    if reference <= 0:
        raise ResearchBlocked("v04_corporate_reference", "已知公司行为计算出的除权参考价无效。")
    upper, lower = price_band(reference, tick=quantum, up_ratio=up, down_ratio=down, low_price_policy=low_price_policy)
    return {"reference_price": format(reference.normalize(), "f"), "upper_price": str(upper),
            "lower_price": str(lower),
            **({"low_price_policy": deepcopy(low_price_policy)} if low_price_policy is not None else {}),
            "corporate_action_revisions": [action["revision_id"] for action in events],
            **({"corporate_quantity_factor": str(quantity_factor), "corporate_price_basis": "execution_date_units"} if events else {}),
            "source_refs": sorted({ref for action in events for ref in action["source_refs"]})}


def validate_stage_evidence(events, event, *, account_id):
    """Reject fabricated registration snapshots or omitted tax-day fills."""
    stage = event.get("stage")
    if stage == "block" and event.get("source_issue") is not None:
        from .v04_corporate_evidence import issue_identity, issue_dates, issue_observation
        issue, block = event["source_issue"], event["block"]
        if (block.get("source_issue") != issue or block.get("issue_id") != issue_identity(issue)
                or block.get("event_id") != issue_identity(issue) or block.get("revision_id") != issue_identity(issue)
                or (issue.get("security_id") is not None and block["security_id"] != issue["security_id"])):
            raise ResearchBlocked("v04_corporate_issue_integrity", "公司行为缺项与保存原件身份不一致。")
        observation = event.get("issue_observation")
        if (not events or not isinstance(observation, dict) or set(observation) != {"evidence_kind", "phase", "proof"}
                or block.get("issue_observation") != observation):
            raise ResearchBlocked("v04_corporate_issue_observation", "原件缺项没有可回放的真实或明确历史观察依据。")
        expected_observation = issue_observation(issue, events[-1]["state"], evidence_kind=observation["evidence_kind"],
            day=event["date"], phase=observation["phase"])
        if expected_observation is None or expected_observation != observation["proof"]:
            raise ResearchBlocked("v04_corporate_issue_observation", "原件缺项在该业务时点尚不可知，不能提前影响账户。")
        record = issue_dates(issue)["record_date"]
        if record:
            expected = registration_from_events(events, account_id, block["security_id"], record)
            if event.get("registration") != expected or not expected["quantity"]:
                raise ResearchBlocked("v04_corporate_issue_exposure", "缺项阻断没有对应的登记日持仓依据。")
    elif stage in {"register", "resolve_issue"}:
        action = event["action"]
        expected = registration_from_events(events, account_id, action["security_id"], action["record_date"])
        if "reconstruction_tip_event_id" not in event.get("registration", {}):
            expected.pop("reconstruction_tip_event_id")
        if event.get("registration") != expected or event.get("registration_id") != _registration_id(account_id, action["event_id"]):
            raise ResearchBlocked("v04_corporate_registration_integrity", "登记快照无法由当时不可变账户历史重新得到。")
    elif stage == "tax_close":
        date = event.get("tax_date", event["date"])
        expected = events.tax_fills(date) if hasattr(events, "tax_fills") else [
            fill for item in events if item["event_type"] == "opening_execution" and item["details"]["execute_date"] == date
            for fill in item["details"]["fills"]]
        if event.get("fills") != expected:
            raise ResearchBlocked("v04_corporate_tax_fill_integrity", "税务结算遗漏或改写了当日实际成交。")
    return True


def complete_source_issue(issue, terms, *, source, security_id=None):
    """An explicit complete original may supply terms that never normalized."""
    from .v04_corporate_evidence import issue_dates, issue_source_refs, issue_identity, validate_issue_completion
    allowed = (set(_ECONOMIC_FIELDS) | set(_OPTIONAL_ECONOMIC_FIELDS)) - {"security_id"}
    if not isinstance(terms, dict) or set(terms) - allowed:
        raise ResearchBlocked("v04_corporate_issue_terms", "补齐原件只接受明确的登记、除权、派息、实收股份、除权报价和税务条款。")
    sid = issue.get("security_id") or security_id
    if not isinstance(sid, str) or not sid:
        raise ResearchBlocked("v04_corporate_issue_identity", "须明确该原件对应的证券。")
    result = {"schema_version": ACTION_SCHEMA, "security_id": sid, **deepcopy(terms),
        "source_refs": sorted(set(issue_source_refs(issue) + [source["id"]])),
        "sources": [deepcopy(source)], "evidence_kind": source.get("evidence_kind", "recorded"),
        "resolved_source_issue_id": issue_identity(issue), "tax_treatment_source_refs": [source["id"]]}
    dates = issue_dates(issue)
    for key in ("record_date", "ex_date"):
        if dates[key] is not None and result.get(key) != dates[key]:
            raise ResearchBlocked("v04_corporate_issue_date_change", "补齐原件不能改写已有登记或除权日期；冲突须走明确更正。")
    result["event_id"] = "v04-ca-" + digest([sid, result.get("record_date"), result.get("ex_date"), result.get("kind")])
    result["revision_id"] = _action_revision(result)
    validate_issue_completion(issue, result)
    validate_actions([result], {sid: {}})
    return result


def _review_event(account_id, *, action, review_ids, evidence, effective_date, business_event_id, allocation=None,
                  source_issue=None, registration=None):
    validate_actions([action], {action["security_id"]: {}})
    event = {"kind": "corporate_action_stage", "event_id": "corporate-review:" + business_event_id,
        "security_id": action["security_id"], "date": iso_date(effective_date), "source_refs": action["source_refs"],
        "stage": "review", "action": deepcopy(action), "review_ids": deepcopy(review_ids),
        "review_evidence": deepcopy(evidence), "allocation": deepcopy(allocation),
        "registration_id": _registration_id(account_id, action["event_id"])}
    if action.get("historical_availability"):
        event["availability_basis"] = "historical_date_reconstruction"
    if source_issue is not None:
        event.update(stage="resolve_issue", source_issue=deepcopy(source_issue), registration=deepcopy(registration))
    return event


def preview_review_action(store, account_id, *, action, review_ids, evidence, effective_date, business_event_id, allocation=None,
                          source_issue=None, registration=None):
    """Use the exact commit event and transition without writing any documents."""
    from .v04_corporate_ledger import transition
    event = _review_event(account_id, action=action, review_ids=review_ids, evidence=evidence,
                         effective_date=effective_date, business_event_id=business_event_id, allocation=allocation,
                         source_issue=source_issue, registration=registration)
    before = execution.get_account(store, account_id)
    if before.get("latest_balance_date") and effective_date < before["latest_balance_date"]:
        raise ResearchBlocked("v04_corporate_review_date", "补证不能倒写已推进的账本日期。")
    if before["mode"] == "live" and effective_date > execution._Runtime().now().date().isoformat():
        raise ResearchBlocked("v04_corporate_review_date", "正式账户不能提前应用未来日期补证。")
    validate_stage_evidence(account_events(store, account_id), event, account_id=account_id)
    after = transition(before, event)
    after["latest_balance_date"] = effective_date
    return {"event": event, "account_revision": before["revision"], "before": before, "after": after,
            "impact": {"cleared_review_ids": list(review_ids), "cash_before": before["cash"], "cash_after": after["cash"],
                "lots_changed": before["lots"] != after["lots"], "new_revision_id": action["revision_id"],
                "next_step": "已验证待完成阶段可以执行；正常公司行为处理会继续确认权益、股份和付款。"}}


def review_action(store, account_id, *, action, review_ids, evidence, effective_date, business_event_id, allocation=None,
                  source_issue=None, registration=None):
    """Commit explicit evidence using the same event constructor as preview."""
    event = _review_event(account_id, action=action, review_ids=review_ids, evidence=evidence,
                         effective_date=effective_date, business_event_id=business_event_id, allocation=allocation,
                         source_issue=source_issue, registration=registration)
    with store.freeze():
        if source_issue is not None:
            with store.connect() as db:
                old_operation = execution._operation(db, account_id, business_event_id, "account_event", event)
            if old_operation is not None:
                return old_operation["result"]
            from .v04_corporate_ledger import transition
            validate_stage_evidence(account_events(store, account_id), event, account_id=account_id)
            transition(execution.get_account(store, account_id), event)
            register_id = _registration_id(account_id, action["event_id"])
            value = {**registration, "corporate_event_id": action["event_id"], "source_refs": action["source_refs"]}
            try:
                old = store.get_document(register_id)
            except KeyError:
                old = store.add_document("v04_entitlement_registration", value, register_id)
            if any(old.get(key) != expected for key, expected in value.items()):
                raise ResearchBlocked("v04_corporate_registration_conflict", "补证登记快照与已有版本不一致。")
        return execution.record_account_event(store, account_id, event, business_event_id=business_event_id)


def enrich_action(action, amendments, *, source):
    """Attach a verified announcement/account source to previously missing terms."""
    allowed = {"cash_net_per_share", "taxable_stock_per_share", "bonus_tax_acquisition_date", "pay_date", "share_available_date"}
    if not isinstance(amendments, dict) or set(amendments) - allowed:
        raise ResearchBlocked("v04_corporate_enrichment", "补充公告仅可完善净额、税基、取得日、派息日和股份上市日。")
    result = deepcopy(action)
    result.update(amendments)
    result["source_refs"] = sorted(set(result["source_refs"] + [source["id"]]))
    result["sources"].append(deepcopy(source))
    result["tax_treatment_source_refs"] = sorted(set(result.get("tax_treatment_source_refs", []) + [source["id"]]))
    result["revision_id"] = _action_revision(result)
    validate_actions([result], {result["security_id"]: {}})
    return result
