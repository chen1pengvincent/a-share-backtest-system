"""Prepare a bounded, offline single-security acceptance bundle.

This script reads preserved originals and a read-only source database. It does
not import a workspace, contact a provider, create an account, save a refresh
configuration, enable scheduling, or install a background process.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path, PurePosixPath
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.store import canonical, digest, utcnow
from lqw.v04_inputs import Dataset, ZONE, availability_time, timestamp
from lqw.v04_corporate import normalize_dividend_rows
from lqw.v04_corporate_policy import normalize_policy
from lqw.v04_historical_rules import load_reviewed_catalog, resolve_rule, catalog_identity_input
from lqw.v04_ingestion import _validated_rows
from lqw.data import response_has_continuation
from lqw.migration import _no_credentials

SEED_ID = "v04-dataset-6efcd774660bf57d972e0ed281b34590e6265998e901088a75f22e0ad4b6531f"
SID, CODE = "CN_A_SZ_SDB_1991", "000001.SZ"
WINDOW_START, WINDOW_END = "2026-10-26", "2026-10-30"
FAMILY = "v04-readiness-daily-single-000001-20261026"
DIVIDEND_RECEIPT = "evidence/v04-readiness/corporate-originals/receipt-0001-753d50239c93.json"
TAX_INDEX = "evidence/v04-readiness/tax-originals/reviewed-tax-sources.json"
FULL_DIVIDEND_FIELDS = "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,cash_div,cash_div_tax,record_date,ex_date,pay_date,div_listdate,imp_ann_date"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def checked_file(root, relative, expected=None):
    """Never follow receipt paths outside the selected read-only source."""
    root=Path(root).resolve(); name=PurePosixPath(relative)
    if name.is_absolute() or any(part in {"", ".", ".."} for part in name.parts) or "\\" in relative:
        raise ValueError("原件引用路径越界")
    path=root
    for part in name.parts:
        path=path/part
        if path.is_symlink():raise ValueError("原件引用不能使用符号链接")
    if not path.is_file() or not path.resolve().is_relative_to(root):raise ValueError("原件缺失")
    raw=path.read_bytes()
    if expected and sha(raw)!=expected:raise ValueError("原件摘要不符")
    return raw


def document(db, identity, kind):
    row=db.execute("SELECT kind,payload,payload_sha256 FROM documents WHERE id=?",(identity,)).fetchone()
    if row is None or row[0]!=kind or sha(row[1].encode())!=row[2]:raise ValueError("旧资料文档或摘要缺失")
    value=json.loads(row[1]);_no_credentials(value)
    return value,row[1].encode()


def wire(raw):
    value=json.loads(raw)
    _no_credentials(value)
    if value.get("code")!=0 or not isinstance(value.get("data"),dict):raise ValueError("原件不是成功观察")
    if response_has_continuation(value):raise ValueError("原件仍有未取得的后续分页")
    data=value["data"];fields=data.get("fields");items=data.get("items")
    if not isinstance(fields,list) or len(fields)!=len(set(fields)) or not isinstance(items,list):raise ValueError("原件字段结构无效")
    if any(not isinstance(row,list) or len(row)!=len(fields) for row in items):raise ValueError("原件行结构无效")
    return [dict(zip(fields,row)) for row in items]


def build_bundle(source_workspace, *, repo_root=ROOT, checked_at=None):
    """Return new files in memory; do not mutate the source workspace."""
    source_workspace,repo_root=Path(source_workspace).resolve(),Path(repo_root).resolve()
    checked_at=checked_at or utcnow();timestamp(checked_at)
    if timestamp(checked_at).astimezone(ZONE).date().isoformat()>WINDOW_END:raise ValueError("短窗已结束，须明确准备新合同")
    files,originals={},[]
    def retain(name,raw,*,source_id=None,metadata=None):
        if name in files and files[name]!=raw:raise ValueError("输出原件路径冲突")
        files[name]=raw
        if source_id is not None:
            originals.append({"source_id":source_id,"path":name,"sha256":sha(raw),"bytes":len(raw),**deepcopy(metadata or {})})
        return name
    def retain_raw(raw,*,suffix=".bin",source_id=None,metadata=None):
        return retain("originals/"+sha(raw)+suffix,raw,source_id=source_id,metadata=metadata)
    database=source_workspace/"workspace.sqlite3"
    if not database.is_file():raise ValueError("旧UI原件库不存在")
    db=sqlite3.connect(database.as_uri()+"?mode=ro",uri=True)
    try:
        saved,saved_bytes=document(db,SEED_ID,"v04_dataset")
        original_bytes=checked_file(source_workspace,saved["data_file"],saved["file_sha256"])
        original=json.loads(original_bytes);data=Dataset(original)
        if SEED_ID!="v04-dataset-"+data.identity or len(data.data["bars"])!=80 or set(data.securities)!={SID}:
            raise ValueError("旧真实80行种子身份不匹配")
        if data.evidence!="recorded" or data.securities[SID].get("code")!=CODE:
            raise ValueError("种子不是所选证券真实记录")
        retain("prior/seed-document.json",saved_bytes)
        retain("prior/seed-dataset.json",original_bytes)
        receipts=[]
        for item in original["source_manifest"]:
            receipt,receipt_bytes=document(db,item["receipt_id"],"v04_update_receipt")
            raw=checked_file(source_workspace,receipt["raw_path"],receipt["raw_sha256"])
            rows=wire(raw);request=receipt["request"]
            _validated_rows(raw,{"accepted":receipt.get("accepted"),"rows":receipt.get("rows"),
                                 "response_sha256":receipt["raw_sha256"]},request)
            if (not receipt.get("accepted") or rows!=receipt["rows"] or item["id"]!=receipt["raw_sha256"]
                    or any(item.get(k)!=receipt.get(k) for k in ("acquired_at","validated_at"))):
                raise ValueError("种子来源与原始回执不一致")
            if timestamp(receipt["validated_at"])>timestamp(checked_at):raise ValueError("核验时间早于保留响应")
            availability_time(item,source_ref=item["id"])
            retain_raw(raw,source_id=item["id"],metadata={"kind":"provider_response","request":request,
                "acquired_at":receipt["acquired_at"],"validated_at":receipt["validated_at"],"published_at":None,
                "receipt_path":"receipts/"+item["receipt_id"]+".json"})
            retain("receipts/"+item["receipt_id"]+".json",receipt_bytes)
            attempt,attempt_bytes=document(db,receipt["attempt_id"],"v04_update_attempt")
            if attempt["request"]!=request:raise ValueError("请求占位与响应不一致")
            retain("receipts/"+receipt["attempt_id"]+".json",attempt_bytes)
            receipts.append({**receipt,"id":item["receipt_id"]})
        # These are evidence copies only, never injected as active job documents.
        session,session_bytes=document(db,original["update_session_id"],"v04_update_session")
        retain("prior/update-session.json",session_bytes)
        config,config_bytes=document(db,session["config_id"],"v04_update_config")
        retain("prior/update-config.json",config_bytes)
    finally:
        db.close()
    def only(api):
        found=[r for r in receipts if r["request"]["api"]==api]
        if len(found)!=1:raise ValueError("种子请求不能唯一定位："+api)
        return found[0]
    daily,adjustment=only("daily"),only("adj_factor")
    daily_rows={row["trade_date"]:row for row in daily["rows"] if row["ts_code"]==CODE}
    adjustment_rows={row["trade_date"]:row for row in adjustment["rows"] if row["ts_code"]==CODE}
    for row in original["bars"]:
        key=row["date"].replace("-","");observed=daily_rows.get(key);adj=adjustment_rows.get(key)
        if not observed or not adj or row["source_ref"]!=daily["raw_sha256"]:raise ValueError("种子行情无法由原件定位")
        for key in ("open","high","low","close"):
            if Decimal(row[key])!=Decimal(str(observed[key])):raise ValueError("种子行情数值与原件不一致")
        if (Decimal(row["volume"])!=Decimal(str(observed["vol"]))*100
                or Decimal(row["amount"])!=Decimal(str(observed["amount"]))*1000
                or Decimal(row["adj_factor"])!=Decimal(str(adj["adj_factor"]))):raise ValueError("种子单位或复权原件不一致")
    identity_rows=[(row,receipt) for receipt in receipts if receipt["request"]["api"]=="stock_basic"
                   for row in receipt["rows"] if row["ts_code"]==CODE]
    if len(identity_rows)!=1:raise ValueError("所选证券当期身份不唯一")
    identity,identity_receipt=identity_rows[0]
    if (identity.get("market")!="主板" or identity.get("exchange")!="SZSE" or identity.get("list_date")!="19910403"
            or identity.get("list_status")!="L"):raise ValueError("所选证券板块或上市身份没有明确原件")
    security=deepcopy(original["securities"][0]);security.update(board="SZ_MAIN",board_known_at=identity_receipt["acquired_at"])
    security["source_refs"]=sorted(set(security.get("source_refs",[])+[identity_receipt["raw_sha256"]]))
    # Only actual recorded acquisition may supply the future acceptance window.
    catalog=load_reviewed_catalog(repo_root,checked_at=checked_at)
    selected=resolve_rule(catalog,security,WINDOW_START,original["calendar"],state={"st":False,"delisting":False},
                          as_of=checked_at,purpose="recorded")
    if selected["status"]!="known":raise ValueError("短窗制度尚未具备实际原件时点")
    entry=next(value for value in catalog["entries"] if value["id"]==selected["rule_evidence"]["entry_id"])
    if entry["effective_to"]<WINDOW_END or entry["st_ratio"]!=entry["price_limit_ratio"]:raise ValueError("短窗跨制度边界或当前ST分支需要另核")
    rule_sources={}
    for source_id in entry["source_refs"]:
        source=catalog["sources"][source_id];path=Path(source["path"])
        raw=checked_file(repo_root,path.relative_to(repo_root).as_posix(),source["sha256"])
        retained=retain_raw(raw,suffix=path.suffix,source_id=source["sha256"],metadata={"kind":"official_market_rule",
            **{key:source.get(key) for key in ("url","published_on","published_at","acquired_at","validated_at")},"original_id":source_id})
        rule_sources[source_id]={**deepcopy(source),"path":retained}
    # The complete identity input is small. Preserve it so the selected entry
    # can be verified after a move without borrowing the original checkout.
    retain("selected-rule-evidence.json",canonical({"catalog_id":catalog["id"],"selected":selected,
        "selected_entry":entry,"selected_sources":rule_sources,
        "catalog_identity_input":catalog_identity_input(catalog),
        "nonselected_originals_included":False}).encode())
    # Full explicit per-security dividend response, not one date's empty scan.
    dividend_receipt=json.loads(checked_file(repo_root,DIVIDEND_RECEIPT))
    if (dividend_receipt.get("api")!="dividend" or dividend_receipt.get("request")!={"ts_code":CODE}
            or dividend_receipt.get("row_count")!=98 or not dividend_receipt.get("accepted") or dividend_receipt.get("at_limit")):
        raise ValueError("完整分红响应范围或完整性不匹配")
    dividend_raw=checked_file(repo_root,dividend_receipt["raw_path"],dividend_receipt["raw_sha256"])
    dividend_rows=wire(dividend_raw)
    if (len(dividend_rows)!=98 or len(dividend_rows)>=dividend_receipt["limit"] or any(row.get("ts_code")!=CODE for row in dividend_rows)
            or json.loads(dividend_raw)["data"]["fields"]!=FULL_DIVIDEND_FIELDS.split(",")
            or dividend_receipt.get("fields")!=FULL_DIVIDEND_FIELDS or dividend_receipt.get("bytes")!=len(dividend_raw)
            or dividend_receipt.get("http_status")!=200):
        raise ValueError("分红原件行数或证券不符")
    if not timestamp(dividend_receipt["reserved_at"])<=timestamp(dividend_receipt["acquired_at"])<=timestamp(dividend_receipt["validated_at"])<=timestamp(checked_at):
        raise ValueError("核验时间早于分红原件")
    dividend_source={"id":dividend_receipt["raw_sha256"],"published_at":None,"publication_time_status":"unknown",
        "acquired_at":dividend_receipt["acquired_at"],"validated_at":dividend_receipt["validated_at"],"evidence_kind":"recorded",
        "availability_evidence":{"kind":"observed_provider_response","available_no_later_than":dividend_receipt["acquired_at"],
                                 "source_ref":dividend_receipt["raw_sha256"]}}
    parsed=normalize_dividend_rows(dividend_rows,security_map={SID:CODE},source=dividend_source)
    active=[item for item in parsed["actions"] if min(item["record_date"],item["ex_date"])<=WINDOW_END
            and max(item["ex_date"],item.get("pay_date") or item["ex_date"],item.get("share_available_date") or item["ex_date"])>=WINDOW_START]
    active_issues=[]
    for item in parsed["issues"]:
        dates=[str(item.get("dates",{}).get(key) or "").replace("-","") for key in ("record_date","ex_date","pay_date","div_listdate")]
        known=[day for day in dates if day]
        if not known or max(known)>=WINDOW_START.replace("-",""):active_issues.append(item)
    if active or active_issues:raise ValueError("短窗存在待独立核验的公司行为，不能生成无事件合同")
    retain_raw(dividend_raw,source_id=dividend_source["id"],metadata={"kind":"full_company_dividend_response",**dividend_source})
    retain("receipts/full-company-dividend.json",checked_file(repo_root,DIVIDEND_RECEIPT))
    retain("corporate-inventory.json",canonical({**parsed,"scope":{ "start_date":WINDOW_START,"end_date":WINDOW_END},
        "active_action_count":0,"active_issue_count":0,"out_of_scope_issues_preserved":parsed["issues"]}).encode())
    tax=json.loads(checked_file(repo_root,TAX_INDEX))
    if tax.get("schema")!="v04-reviewed-current-dividend-tax-1" or len(tax.get("sources",[]))!=4:raise ValueError("当前税务原件目录缺失")
    tax_sources=[]
    for item in tax["sources"]:
        raw=checked_file(repo_root,item["path"],item["sha256"])
        receipt_raw=checked_file(repo_root,item["receipt_path"],item["receipt_sha256"])
        receipt=json.loads(receipt_raw)
        if (any(receipt.get(key)!=item.get(key) for key in ("id","url","final_url","path","sha256","bytes","acquired_at","reserved_at"))
                or receipt.get("http_status")!=200 or receipt.get("tls_certificate_verification") is not True
                or receipt.get("bytes")!=len(raw) or timestamp(receipt["reserved_at"])>timestamp(receipt["acquired_at"])):
            raise ValueError("税务原件与取得回执不一致")
        if not timestamp(item["acquired_at"])<=timestamp(item["validated_at"])<=timestamp(checked_at):raise ValueError("核验时间早于税务原件")
        source={"id":item["sha256"],"published_at":None,"publication_time_status":"unknown","published_on":item["published_on"],
            "acquired_at":item["acquired_at"],"validated_at":item["validated_at"],"url":item["url"],"historical_capture":False}
        tax_sources.append(source)
        retain_raw(raw,suffix=".html",source_id=source["id"],metadata={"kind":"official_dividend_tax_rule",**source})
        retain("receipts/"+item["id"]+".json",receipt_raw)
    retain("tax-policy-evidence.json",canonical(tax).encode())
    policy=normalize_policy({"tax_profile":"cn_individual_a_share"})
    contract={"effective_from":WINDOW_START,"effective_to":WINDOW_END,"rule":selected["rule"],
        "rule_evidence":selected["rule_evidence"],"price_limits":{key:selected["price_limits"][key] for key in ("up_ratio","down_ratio","rounding","low_price_policy") if key in selected["price_limits"]},
        "corporate_coverage":{"start_date":WINDOW_START,"end_date":WINDOW_END,"events":[],
            "known_at":dividend_source["acquired_at"],"acquired_at":dividend_source["acquired_at"],"validated_at":dividend_source["validated_at"],
            "source_refs":[dividend_source["id"]],"interpretation":"仅表示完整响应取得时未见本短窗实施事件；每日双字段公告补扫仍为必要条件",
                "required_announcement_scan":{"start_date":timestamp(dividend_source["acquired_at"]).astimezone(ZONE).date().isoformat(),
                "date_fields":["ann_date","imp_ann_date"],"through_each_signal_date":True}},
        "scope":"one_security_future_acceptance_only","renewal_required_after":WINDOW_END}
    seed=deepcopy(original);seed.pop("content_sha256",None);seed.pop("update_session_id",None)
    seed.update(name="平安银行单券日常流程验收准备｜2026-10-26至10-30",source_family=FAMILY,securities=[security],
        refresh_contracts={SID:[contract]},corporate_actions=[],corporate_action_issues=[],corporate_no_distributions=parsed["no_distributions"],
        readiness_scope={"security_ids":[SID],"whole_market_claimed":False,"start_date":WINDOW_START,"end_date":WINDOW_END,
                         "last_new_signal_date":"2026-10-29","last_execution_date":WINDOW_END,"renewal_required_before_next_signal":"2026-10-30"},
        preparation_evidence={"prepared_at":checked_at,"parent_dataset_id":SEED_ID,"parent_file_sha256":sha(original_bytes),
            "parent_update_session_id":original["update_session_id"],"all_historical_bars_unchanged":True,
            "historical_formal_signal_eligibility_granted":False,"board_source_ref":identity_receipt["raw_sha256"],
            "tax_policy":policy,"tax_source_refs":[source["id"] for source in tax_sources]})
    seed["source_manifest"]=[*seed["source_manifest"],dividend_source,*tax_sources,
        *[{"id":catalog["sources"][ref]["sha256"],**{key:catalog["sources"][ref][key] for key in ("published_at","acquired_at","validated_at")},
           "role":"execution_rule","known_at":catalog["sources"][ref]["acquired_at"]} for ref in entry["source_refs"]]]
    seed=Dataset(seed).data;seed_id="v04-dataset-"+seed["content_sha256"]
    config_template={"name":"单券日常流程验收｜2026-10-26至10-30","source_family":FAMILY,"seed_dataset_id":seed_id,
        "security_map":{SID:CODE},"history_sessions":80,"max_requests":40,"refresh_time":"20:30"}
    summary={"schema":"v04-daily-preparation-1","prepared_at":checked_at,"seed_dataset_id":seed_id,"source_family":FAMILY,
        "security_id":SID,"provider_code":CODE,"historical_bar_count":80,"historical_bar_dates":[original["bars"][0]["date"],original["bars"][-1]["date"]],
        "window_start":WINDOW_START,"window_end":WINDOW_END,"last_new_signal_date":"2026-10-29","last_execution_date":WINDOW_END,
        "original_response_count":len(receipts),"full_company_dividend_rows":98,"out_of_scope_corporate_issue_count":len(parsed["issues"]),
        "current_tax_original_count":len(tax_sources),"active_corporate_actions":0,"active_corporate_issues":0,
        "workspace_modified":False,"network_requests":0,"account_created":False,"configuration_saved":False,
        "schedule_enabled":False,"background_installed":False,"whole_market_claimed":False,
        "requirements":["10/24取得的公司/规则原件不为10/23或更早正式信号授权。","单券仅验证更新、冻结、执行、公司行为、审计流程。",
            "每次更新须从完整公司响应取得日逐日扫描ann_date与imp_ann_date；任一缺口仍阻止正式资格。",
            "10/30收盘新计划执行日在短窗外，必须先保全新来源并明确更新合同。",
            "账户须从空持仓开始；本包不承接旧账户历史派息、送转、税务或未完成义务。",
            "税务配置为明确模拟普通非限售A股、单证券账户单托管单元口径，不声明使用者真实纳税身份。"]}
    retain("seed.json",canonical(seed).encode())
    retain("update-config-template.json",canonical(config_template).encode())
    retain("corporate-policy-template.json",canonical(policy).encode())
    retain("original-index.json",canonical(originals).encode())
    retain("summary.json",canonical(summary).encode())
    for name,raw in files.items():
        if name.endswith(".json"):_no_credentials(json.loads(raw))
    manifest={"schema":"v04-daily-preparation-files-1","files":[{"path":name,"bytes":len(raw),"sha256":sha(raw)} for name,raw in sorted(files.items())]}
    retain("manifest.json",canonical(manifest).encode())
    return files,summary


def prepare_daily(output, source_workspace, *, repo_root=ROOT, checked_at=None):
    output=Path(output).resolve();source_workspace=Path(source_workspace).resolve();repo_root=Path(repo_root).resolve()
    if output.is_relative_to(source_workspace) or output.is_relative_to(repo_root/"workspaces"):
        raise ValueError("准备包不能写入源工作区或应用工作区")
    if output.exists():raise FileExistsError("输出目录已存在，未覆盖")
    files,summary=build_bundle(source_workspace,repo_root=repo_root,checked_at=checked_at)
    output.mkdir(parents=True,exist_ok=False)
    for name,raw in files.items():
        path=output/name;path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("xb") as stream:stream.write(raw)
    return {**summary,"output":str(output),"file_count":len(files)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-workspace",type=Path,default=Path("/tmp/lqw-v04-ui-smoke-20261023"))
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--repo-root",type=Path,default=ROOT)
    args=parser.parse_args()
    print(json.dumps(prepare_daily(args.output,args.source_workspace,repo_root=args.repo_root),ensure_ascii=False,indent=2))


if __name__=="__main__":main()
