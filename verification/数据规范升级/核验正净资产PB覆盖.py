"""用签发底座和已完成回测的季度决策分别复算两个 PB 分母。"""
from collections import Counter
from decimal import Decimal
import hashlib
import json
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parent
REPAIR = ROOT / "PB修复"
RECEIPT = "正净资产有量日PB覆盖率.json"


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def percent(numerator, denominator):
    return str(Decimal(numerator) * 100 / denominator)


def counts(pb, parent, other):
    parent_nonpositive = np.isfinite(parent) & (parent <= 0)
    known_common = np.isfinite(parent) & np.isfinite(other)
    common_nonpositive = known_common & (parent - other <= 0) & ~parent_nonpositive
    positive_pb = np.isfinite(pb) & (pb > 0)
    assert not np.any((parent_nonpositive | common_nonpositive) & positive_pb)
    return {
        "all_traded": int(pb.size),
        "positive_pb": int(positive_pb.sum()),
        "nonpositive_parent": int(parent_nonpositive.sum()),
        "nonpositive_common_only": int(common_nonpositive.sum()),
    }


def denominators(row):
    adjusted = row["all_traded"] - row["nonpositive_parent"] - row["nonpositive_common_only"]
    unresolved = adjusted - row["positive_pb"]
    assert adjusted > 0 and unresolved >= 0
    return dict(row, adjusted_denominator=adjusted, unresolved=unresolved,
                all_coverage_pct=percent(row["positive_pb"], row["all_traded"]),
                adjusted_coverage_pct=percent(row["positive_pb"], adjusted))


def base_counts(base, manifest_hash):
    manifest_file = base / "manifest.json"
    assert sha(manifest_file) == manifest_hash
    hashes = read(manifest_file)["files_sha256"]
    for name in ("bars.npz", "meta.json"):
        assert sha(base / name) == hashes[name], (base, name)
    meta = read(base / "meta.json")
    projection = read(manifest_file).get("projection")
    with np.load(base / "bars.npz") as bars:
        start = meta["calendar"].index("2012-01-04")
        active = (bars["date"] >= start) & (bars["close"] > 0) & (bars["volume"] > 0)
        if projection:
            codes = set(projection["universe"])
            members = [i for i, security in enumerate(meta["securities"]) if security["code"] in codes]
            assert len(members) == len(codes)
            active &= np.isin(bars["sid"], members)
        fields = [bars[k][active] for k in ("pb_financial", "parent_equity", "other_equity_instruments")]
        result = denominators(counts(*fields))
    result.update(manifest_sha256=manifest_hash, bars_sha256=hashes["bars.npz"],
                  meta_sha256=hashes["meta.json"], end=meta["calendar"][-1])
    return result


def candidates(base, previous, run):
    manifest = read(base / "manifest.json")
    assert sha(base / "manifest.json") == previous["base_manifest_sha256"]
    index_hash = sha(base / "day_index.npz")
    assert index_hash == manifest["files_sha256"]["day_index.npz"]
    signed_run = read(run / "run_manifest.json")
    decisions = signed_run["files"]["decisions"]
    decision_file = run / decisions["path"]
    assert sha(decision_file) == decisions["sha256"] == previous["decision_sha256"]
    val_file = ROOT.parent / "聚宽/研究原件/audit20261127_full5562_R4_04_VALUE_BLEND_valuation.jsonl"
    assert sha(val_file) == previous["valuation_sha256"]
    identities = ROOT.parent / "市场实验/聚宽全市场估值/证券身份.json"
    symbols = read(identities)
    native = {}
    with val_file.open("rb") as stream:
        for line in stream:
            record = json.loads(line)
            day = record["date"]
            assert day not in native
            native[day] = {symbols[c] for c, pair in record["rows"].items() if pair[1] is not None and pair[1] > 0}
    assert set(native) == set(previous["dates"])
    meta = read(base / "meta.json")
    day_numbers = {day: i for i, day in enumerate(meta["calendar"])}
    securities = {item["security_id"]: i for i, item in enumerate(meta["securities"])}
    assert len(securities) == len(meta["securities"])
    with np.load(base / "bars.npz") as bars, np.load(base / "day_index.npz") as index:
        sid, pb, parent, other = [bars[k] for k in ("sid", "pb_financial", "parent_equity", "other_equity_instruments")]
        ptr, indices = index["day_ptr"], index["day_rows"]
    days = {}
    total = Counter()
    with decision_file.open("rb") as stream:
        for line in stream:
            r = json.loads(line)
            day = r["date"]
            if day not in native:
                continue
            assert day not in days
            ev = r["evaluation"]
            state = ev["state"]["entry_by_version"][ev["strategy_version"]]
            eligible = {s for _, s in state["scores"]}
            eligible.update(s for s, why in state["rejected"].items() if why == "positive_PE_and_PB_required")
            local_sids = {securities[s] for s in eligible}
            ref_sids = {securities[s] for s in native[day] & eligible}
            i = day_numbers[day]
            rows = indices[ptr[i]:ptr[i + 1]]
            sample = rows[np.isin(sid[rows], list(local_sids))]
            assert len(set(sid[sample])) == len(sample)
            positive = set(sid[sample][np.isfinite(pb[sample]) & (pb[sample] > 0)])
            c = counts(pb[sample], parent[sample], other[sample])
            # A candidate without a priced bar remains an unresolved candidate.
            c.update(all_traded=len(eligible), absent_bar=len(eligible)-len(sample),
                     native_positive=len(ref_sids), both_positive=len(ref_sids & positive),
                     missing_native_positive=len(ref_sids - positive))
            assert c["all_traded"] == previous["dates"][day]["eligible"]
            assert c["missing_native_positive"] == previous["dates"][day]["pb_local_missing_native_positive"]
            days[day] = denominators(c)
            total.update(c)
    assert set(days) == set(native) and len(days) == 59
    totals = denominators(total)
    totals["positive_among_native_positive_pct"] = percent(total["both_positive"], total["native_positive"])
    totals["native_gap_complement_pct"] = percent(total["all_traded"] - total["missing_native_positive"], total["all_traded"])
    return dict(dates=days, totals=totals, decision_sha256=decisions["sha256"],
                valuation_sha256=previous["valuation_sha256"], symbols_sha256=sha(identities),
                run_manifest_sha256=sha(run / "run_manifest.json"), day_index_sha256=index_hash,
                base_manifest_sha256=previous["base_manifest_sha256"])


def main():
    previous = read(REPAIR / "七套底座分母及输入差异.json")
    bases = {}
    for name, ref in previous.items():
        before = base_counts(REPAIR / "修复前/底座" / name, ref["old_manifest"])
        after = base_counts(REPAIR / "底座" / name, ref["new_manifest"])
        assert before["all_traded"] == after["all_traded"] == ref["denominator"]
        assert before["positive_pb"] == ref["previous"] and after["positive_pb"] == ref["current"]
        reasons = ref["missing_causes"]
        assert after["nonpositive_parent"] == reasons["归母权益非正"]
        assert after["nonpositive_common_only"] == reasons["普通股权益非正"]
        bases[name] = {"before": before, "after": after}
        print(name, after["adjusted_coverage_pct"], flush=True)
    assert len(bases) == 7
    candidate = candidates(REPAIR / "底座/发布窗5562", read(REPAIR / "全市场候选PB核验.json"),
                           REPAIR / "实测/全市场-R4_04_VALUE_BLEND/run")
    out = dict(schema="pb-denominators-v1", start="2012-01-04",
               definition="仅剔除已证实非正的归母或普通股权益，其余未知保留在调整后分母内。候选分母来自59次已签发调仓的估值先决资格。",
               prior_coverage_sha256=sha(REPAIR / "七套底座分母及输入差异.json"),
               prior_candidate_sha256=sha(REPAIR / "全市场候选PB核验.json"),
               bases=bases, candidate=candidate)
    target = REPAIR / RECEIPT
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    temp.replace(target)
    print(json.dumps(candidate["totals"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
