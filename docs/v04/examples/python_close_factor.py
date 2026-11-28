def evaluate(context, parameters, state):
    values = {}
    for sid in context["securities"]:
        row = context["current"].get(sid)
        if row and row.get("close") is not None:
            values[sid] = {"status": "known", "value": row["close"]}
        else:
            values[sid] = {"status": "missing", "reason": "当日收盘价未知"}
    return {"factors": values, "state": state}
