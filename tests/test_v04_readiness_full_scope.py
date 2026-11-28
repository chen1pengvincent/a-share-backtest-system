from copy import deepcopy
import json

import pytest

from lqw.contracts import ResearchBlocked
from scripts import v04_readiness_build_dataset as build


@pytest.fixture
def retained():
    path = build.ROOT / "evidence/v04-readiness/official-long-history-universe/daily-membership-review-2012-2026-v2.json"
    if not path.parent.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/official-long-history-universe")
    review = json.loads(path.read_text())
    addresses = json.loads((build.ROOT / "evidence/v04-readiness/independent-original-inventory/security-address-map.json").read_text())
    return review, build.security_metadata(addresses, review), review["sources"], build.sha(path)


def test_actual_whole_membership_proof_is_exact_and_never_contemporaneous(retained):
    proof = build.full_membership_evidence(*retained)
    assert proof["status"] == "verified" and proof["retained_candidate_count"] == 5562
    assert proof["security_ids_sha256"] == "42a5e146466066b3c9abc86f364455cb0da50dab79fba4f630b52a9d01eaf3ff"
    assert proof["start_date"] == "2012-01-01" and proof["end_date"] == "2026-10-09"
    assert len(proof["source_refs"]) == 53 and proof["historical_signal_visibility_granted"] is False


@pytest.mark.parametrize("attack", ["drop_identity", "change_market", "change_interval", "missing_original", "invalid_sha", "gap_in_review"])
def test_changed_denominator_interval_or_original_cannot_inherit_full_proof(retained, attack):
    review, securities, manifest, sha = deepcopy(retained)
    if attack == "drop_identity": securities.pop()
    if attack == "change_market": securities[0]["market"] = "BSE"
    if attack == "change_interval": securities[0]["membership_intervals"][0]["status"] = "unknown"
    if attack == "missing_original": manifest.pop()
    if attack == "invalid_sha": sha = "z" * 64
    if attack == "gap_in_review":
        review["securities"][0]["membership_intervals"][0]["start"] = "2012-01-02"
        for row in securities:
            if row["security_id"] == review["securities"][0]["security_id"]:
                row["membership_intervals"] = deepcopy(review["securities"][0]["membership_intervals"])
    with pytest.raises(ResearchBlocked):
        build.full_membership_evidence(review, securities, manifest, sha)


def test_unknown_unclosed_or_legacy_evidence_remains_unqualified(retained):
    review, securities, manifest, sha = deepcopy(retained)
    for field, value in (("unknown_membership_intervals", 1), ("scope_closed_for_window", False),
                         ("historical_signal_visibility_granted", True)):
        changed = {**review, field:value}
        assert build.full_membership_evidence(changed, securities, manifest, sha) is None
    assert build.full_membership_evidence(review["securities"], securities, manifest, sha) is None
