def evaluate(context, parameters, state):
    if context["phase"] == "position_management":
        return {"exits": [], "state": state}
    from decimal import Decimal
    candidates = []
    for sid in context["securities"]:
        rows = context["history"].get(sid) or []
        if len(rows) < 21 or context["membership"][sid]["status"] != "included":
            continue
        if rows[-1].get("close") is None or rows[-21].get("close") is None:
            continue
        score = Decimal(rows[-1]["close"]) / Decimal(rows[-21]["close"]) - 1
        if score > 0:
            candidates.append({"security_id": sid, "target_weight": "0.2", "score": str(score), "reason": "20日动量为正"})
    return {"candidates": candidates, "state": state}
