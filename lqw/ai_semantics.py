"""Local proof for the small prose contract supported by AI drafts.

Model-supplied excerpts cannot prove that no qualifier was omitted. Only a
whole-input match can supply a proposed executable specification. Other prose
remains editable, unresolved text; a keyword blacklist is not a proof.
"""
from decimal import Decimal
import re


def parse_supported_text(text):
    clauses = [re.sub(r"\s+", "", clause) for clause in
               re.split(r"[,，;；。\n]+", text.strip().rstrip(".")) if clause.strip()]
    if clauses and clauses[0] == "用合成证券测试":
        clauses.pop(0)
    universe = []
    if clauses:
        selected = re.fullmatch(r"(?:对|标的为|证券为)?(DEMO_(?:SH|SZ|BJ)(?:、DEMO_(?:SH|SZ|BJ))*)", clauses[0])
        if selected:
            universe = selected[1].split("、")
            if len(universe) != len(set(universe)):
                return None
            clauses.pop(0)
    if not clauses:
        return None
    weight_pattern = r"(?P<weight>\d+(?:\.\d{1,8})?)[%％]"
    ma = re.fullmatch(r"(?:未复权|原始)?收盘价(?:严格)?(?:高于|大于)(?P<lookback>\d{1,3})日(?:简单)?均线时目标仓位" + weight_pattern, clauses[0])
    hold = re.fullmatch(r"以" + weight_pattern + r"目标仓位买入并持有", clauses[0])
    if ma:
        if len(clauses) < 2 or clauses[1] not in {"否则空仓", "否则持有现金", "否则目标仓位0%", "否则目标仓位0％"}:
            return None
        kind, lookback, weight = "moving_average", int(ma["lookback"]), Decimal(ma["weight"]) / 100
        clauses = clauses[2:]
        if not 2 <= lookback <= 252:
            return None
    elif hold:
        kind, lookback, weight = "buy_hold", None, Decimal(hold["weight"]) / 100
        clauses = clauses[1:]
        if clauses and clauses[0] == "不主动退出":
            clauses.pop(0)
    else:
        return None
    # Every remaining clause must be understood, exactly once. An ignored
    # stop-loss, negation, quoted example or same-day execution is not harmless.
    if len(clauses) != 3 or set(clauses) not in (
            {"下一交易日开盘执行", "只做多", "不融资"},
            {"下一交易日开盘执行", "只做多", "无杠杆"}):
        return None
    if not 0 <= weight <= 1:
        return None
    return {"kind": kind, "lookback": lookback, "weight": weight, "universe": universe}


def draft_semantics_match(text, output):
    parsed = parse_supported_text(text)
    if parsed is None:
        return False
    return (output["kind"] == parsed["kind"] and output["lookback"] == parsed["lookback"]
            and output["weight"] is not None and Decimal(output["weight"]) == parsed["weight"]
            and set(output["universe"]) == set(parsed["universe"]))
