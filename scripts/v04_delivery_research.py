"""Reproducible declared-scope delivery studies; never market-wide certification."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hashlib, json, shutil
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from lqw.store import Store, canonical, digest, utcnow
from lqw import v04_service as service
from lqw.v04_inputs import Dataset
from lqw.v04_strategy import test_strategy

ROOT = Path(__file__).resolve().parents[1]
STORE = Store(ROOT / "workspaces/v04-delivery-20261023")
OUT = ROOT / "evidence/v04"


def run(payload, name):
    task = STORE.enqueue("v04_research", payload, "delivery-"+name+"-"+digest(payload))
    if task["status"] != "succeeded":
        STORE.update_task(task["id"], status="running", message="交付预登记研究")
        service.research_task(STORE, STORE.task(task["id"]))
    record = STORE.get_document("v04-run-"+task["id"])
    (OUT/(name+".json")).write_text(canonical(record))
    print(json.dumps({"name":name,"id":record["id"],"status":record["status"],"metrics":record["result"].get("metrics")},ensure_ascii=False),flush=True)
    return record


def bbi():
    source = ROOT/"evidence/multiyear-research-20261011"
    paths = [source/"compiled-pingan-snapshot-v2.json", source/"primary/bodies/45467e5f8cedb1ac70d074ccfd8dda9eb986d48b0ad766e5f71ef02900015769.bin",
             source/"primary/bodies/0ca55665fdf3805406dd9e07fafd8a27d5abe123947c51c0dea1716f1e8641a0.bin",
             OUT/"real-data/573e4de7f4198e288588d14adfd16552b16c605add0616bab6e5838886a8c3a5.bin", OUT/"real-data/daily-basic-000001-2025.receipt.json"]
    original=json.loads(paths[0].read_text())
    def wire(path):
        value=json.loads(path.read_bytes())["data"]
        return {r["trade_date"]:r for r in (dict(zip(value["fields"],row)) for row in value["items"])}
    adj, limits, basic = [wire(p) for p in paths[1:4]]
    calendar=[d for d in original["calendar"] if "2025-01-01"<=d<="2025-09-05"]
    meta=original["securities"][0]; sid=meta["security_id"]
    rule={k:v for k,v in original["rules"][-1].items() if k in {"buy_min","buy_step","sell_step","stamp_tax_sell","transfer_fee","t_plus","price_tick","sell_odd_lot"}}
    rule["identity"]=original["rules"][-1]["id"]
    bars=[]
    for sourcebar in original["bars"]:
        day=sourcebar["date"]
        if day not in calendar:continue
        key=day.replace("-",""); limit=limits[key]
        row={k:sourcebar[k] for k in ("security_id","date","open","high","low","close","volume","amount","suspended")}
        row.update(st=False if sourcebar["state"]=="normal" else None,delisting=False if sourcebar["state"]=="normal" else None,
            adj_factor=str(adj[key]["adj_factor"]),circ_mv=str(basic[key]["circ_mv"]),circ_mv_unit="wan_yuan",rule=rule,
            limit_up=str(limit["up_limit"]),limit_down=str(limit["down_limit"]))
        i=calendar.index(day)
        if i+1<len(calendar):
            nextday=calendar[i+1]
            # T-visible cash-event terms; E opening/limit rows are never read.
            reference=Decimal(row["close"])-(Decimal("0.362") if nextday=="2025-06-12" else Decimal(0))
            reference=reference.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)
            row["next_session"]={"execute_date":nextday,"rule":rule,"reference_price":str(reference),
                "upper_price":str((reference*Decimal("1.1")).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)),
                "lower_price":str((reference*Decimal("0.9")).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)),
                "corporate_action_policy":"declared_cash_distribution_terms; historical model, not contemporaneous archive",
                "source_refs":meta["source_refs"]+["sz-main-normal-2023-08-28"]}
        bars.append(row)
    data={"name":"平安银行2025有限真实BBI验证 · 最新序列探索", "evidence_kind":"latest_series","calendar":calendar,
        "securities":[{"security_id":sid,"market":"SZSE","board":"SZ_MAIN","code":"000001.SZ","name":meta["name"],
            "list_date":meta["list_date"],"membership_status":"known","source_refs":meta["source_refs"]}],"bars":bars,
        "cash_distributions":[{"event_id":sid+"/distribution/2025-06-12","security_id":sid,"record_date":"2025-06-11",
            "entitlement_date":"2025-06-12","payment_date":"2025-06-12","cash_per_share":"0.362","payment_phase":"after_close",
            "source_refs":["compiled-pingan-snapshot-v2.json","tushare/dividend","akshare/stock_fhps_detail_em"],
            "payment_source":"历史公布派息日模型；无真实券商到账回执；按收盘后可用，递延股息税未建模"}],
        "source_manifest":[{"path":str(p),"sha256":hashlib.sha256(p.read_bytes()).hexdigest()} for p in paths],
        "warnings":["仅一只证券主动声明局部样本，不证明2012年以来全市场BBI覆盖或策略效果。",
            "当前取得历史序列，无原时点公开/取得证据，不能充当正式前瞻运行。","股息按公布每股金额，递延股息税未建模；付款时点为收盘后研究假设。"]}
    record=service.save_dataset(STORE,data)
    folder=STORE.root/"v04-originals"/record["id"];folder.mkdir(parents=True,exist_ok=True)
    for path in paths:shutil.copy2(path,folder/path.name)
    STORE.register_files(record["id"],folder)
    spec=service.save_strategy(STORE,test_strategy("bbi_pullback"))
    study=service.templates()["study_template"]|{"start_date":"2025-05-06","end_date":"2025-09-04","scope":"declared_subset",
        "question":"用户BBI规则适配严格B后，在预先指定的一只真实证券区间内产生哪些信号、约束和成交",
        "hypothesis":"规则可能无成交或无收益改善，首要验证为信号与固定股数及现金事件一致",
        "control":"用户原规则的独立指标计算与严格B固定计划；按要求不新增旧A测试",
        "seen_history":"既有价格序列已用于其他历史工程研究，不能称未见验证",
        "selection_process":"固定2025-05-06至2025-09-04、平安银行，先登记再运行；不按收益筛选日期或证券",
        "label":{"definition":"next_open_raw_close","horizon":1,"as_of":"2025-09-05"}}
    STORE.add_document("v04_research_registration",{"name":"BBI有限真实预登记","study":study,"dataset_id":record["id"],"strategy_id":spec["id"]},"v04-bbi-registration-"+digest(study))
    return run({"type":"backtest","dataset_id":record["id"],"strategy_id":spec["id"],"study":study,"initial_cash":"1000000"},"bbi-real-limited")


def variations():
    data=service.save_dataset(STORE,service.demo_dataset())
    base=test_strategy("momentum");base["name"]="可替换动量 · 基线";base["entry"]["window"]=5;base["exit"]["max_hold_days"]=10
    factor={"name":"原价收盘字段","kind":"field","field":"close","window":1,"price_basis":"raw"}
    display={"factor":factor,"uses":["display"]}
    rank={"factor":factor,"uses":["rank"],"direction":"ascending"}
    filt={"factor":factor,"uses":["filter"],"filter":{"operator":">=","threshold":"20"}}
    position={"factor":factor,"uses":["position"],"position":{"intercept":"0.05","slope":"0.002","min":"0.05","max":"0.2","rebalance_existing":True}}
    exitlayer={"factor":factor,"uses":["exit"],"exit":{"operator":">","threshold":"25","fraction":"1"}}
    definitions=[]
    for name,layers in (("基线",[]),("仅展示",[display]),("排序",[rank]),("筛选",[filt]),("仓位",[position]),("退出",[exitlayer]),("明确组合",[rank,filt,position,exitlayer])):
        spec=deepcopy(base);spec["name"]="可替换动量 · "+name;spec["factor_layers"]=layers
        definitions.append(service.save_strategy(STORE,spec))
    study=service.templates()["study_template"]|{"start_date":"2026-02-02","end_date":"2026-04-30","selection_process":"固定基线及展示/排序/筛选/仓位/退出/组合7版本，合成工程验证，不按结果挑赢家"}
    return run({"type":"compare","dataset_id":data["id"],"strategy_id":definitions[0]["id"],"variant_strategy_ids":[x["id"] for x in definitions[1:]],"study":study,"initial_cash":"1000000"},"factor-effects-comparison")


def real_replaceable(reference):
    dataset_id=reference["dataset_id"]
    study=deepcopy(reference["request"]["study"])
    study.update(question="非BBI的20日动量规则在同一有限真实资料中，声明式和受控Python是否产生相同现金及股份路径",
        hypothesis="相同定义和数据应有相同经济结果，任何差异都要作为实现问题检查",
        control="声明式20日原价动量为正、目标20%、最长20交易日退出，对比受控Python同规则",
        selection_process="复用已登记局部区间，不筛选收益；这是接口一致性与实际账务验证",
        software_revision="authoritative-cost-release-v2")
    native=service.save_strategy(STORE,test_strategy())
    python=service.save_strategy(STORE,service.templates()["python_strategy"])
    examples=ROOT/"docs/v04/examples";examples.mkdir(exist_ok=True)
    (examples/"python_momentum.py").write_text(python["definition"]["source"])
    (examples/"python_close_factor.py").write_text(service.templates()["python_factor"]["source"])
    (examples/"real_python_study.json").write_text(canonical(study))
    a=run({"type":"backtest","dataset_id":dataset_id,"strategy_id":native["id"],"study":study,"initial_cash":"1000000"},"native-real-momentum")
    b=run({"type":"backtest","dataset_id":dataset_id,"strategy_id":python["id"],"study":study,"initial_cash":"1000000"},"python-real-momentum")
    comparison={"native_run":a["id"],"python_run":b["id"],"same_cash":a["result"]["account"]["cash"]==b["result"]["account"]["cash"],
        "native_fills":len(a["result"]["fills"]),"python_fills":len(b["result"]["fills"]),
        "same_fills":[(f["date"],f["security_id"],f["side"],f["quantity"],f["notional"],f["fees"]) for f in a["result"]["fills"]]==[(f["date"],f["security_id"],f["side"],f["quantity"],f["notional"],f["fees"]) for f in b["result"]["fills"]],
        "corporate_events":len([r for r in STORE.iter_documents("v04_corporate_event") if r["account_id"]==a["result"]["account_id"]]),
        "scope":"one security; latest historical series; not full market or live evidence"}
    (OUT/"real-python-native-comparison.json").write_text(canonical(comparison));print(json.dumps(comparison,ensure_ascii=False),flush=True)
    assert comparison["same_cash"] and comparison["same_fills"]
    return comparison

if __name__=="__main__":
    ref=bbi();variations();real_replaceable(ref)
