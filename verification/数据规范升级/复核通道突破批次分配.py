"""区分同日同股票的成交与单个持仓批次上的成本和费用分摊。"""
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
import hashlib
import json

base = Path(__file__).resolve().parent
case = "R4_01_CHANNEL55-1000000"
old = base.parent / "归因实验/第四轮费用对齐/R4_01_CHANNEL55/1000000/run"
new = base / "实测" / case / "run"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect(run):
    manifest = json.loads((run / "run_manifest.json").read_bytes())
    for entry in ("trades", "daily", "execution_outcomes"):
        item = manifest["files"][entry]
        assert digest(run / item["path"]) == item["sha256"]
    by_order = defaultdict(list)
    ids = {}
    for line in (run / manifest["files"]["trades"]["path"]).open("rb"):
        row = json.loads(line)
        key = (row["date"], row["security_id"], row["side"], row["order_id"].rsplit(":", 1)[-1])
        assert ids.setdefault(key, row["order_id"]) == row["order_id"]
        by_order[key].append(row)
    return manifest, by_order


def totals(rows):
    fields = ("quantity", "notional", "cost_basis_released", "realized_price_pnl")
    amounts = {k: sum(Decimal(str(r[k])) for r in rows if r.get(k) is not None) for k in fields}
    for fee in ("commission", "transfer_fee", "stamp_tax"):
        amounts[fee] = sum(Decimal(str(r["fees"][fee])) for r in rows)
    return amounts


def allocations(rows):
    return [(r.get("buy_date"), r["quantity"], str(r.get("cost_basis_released")), r["fees"]) for r in rows]


prior, before = inspect(old)
latest, after = inspect(new)
assert before.keys() == after.keys()
changes = defaultdict(int)
example = None
different = 0
for key, left in before.items():
    right = after[key]
    a, b = totals(left), totals(right)
    for field, amount in a.items():
        changes[field] += amount != b[field]
    assert {Decimal(r["fill_price"]) for r in left} == {Decimal(r["fill_price"]) for r in right}
    if allocations(left) != allocations(right):
        different += 1
        if example is None:
            example = dict(key=list(key), before=allocations(left), after=allocations(right),
                           totals_before=a, totals_after=b)

applicability = json.loads((new.parent / "旧证书适用性.json").read_bytes())
assert applicability["old_manifest"] == digest(old / "run_manifest.json")
assert applicability["new_manifest"] == digest(new / "run_manifest.json")
assert applicability["same"]["daily"] and applicability["same"]["execution_outcomes"]
assert all(changes[k] == 0 for k in ("quantity", "commission", "stamp_tax", "transfer_fee", "notional"))
receipt = dict(case=case, old_manifest=applicability["old_manifest"], new_manifest=applicability["new_manifest"],
               order_groups=len(before), different_allocations=different, different_totals=dict(changes),
               same_daily=True, same_execution_outcomes=True, first_example=example,
               implementation="opening_targets.py 按 buy_date、lot_id 顺序分配卖出量；同日同股同向同分单的量价、成交金额和三项费用分别汇总核验。")
(base / "通道突破批次分配复核.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2, default=str))
print(len(before), different, dict(changes))
