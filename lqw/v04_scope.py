"""Bind full-market membership claims to preserved independent review bytes."""
from datetime import date, timedelta
from pathlib import Path
from copy import deepcopy
import gzip
import hashlib
import io
import json

from .contracts import ResearchBlocked, iso_date
from .store import digest

IDENTITY_MAPPING_FIELDS = frozenset({"open", "high", "low", "close", "volume", "amount", "adj_factor",
    "circ_mv", "st", "suspended", "limit_up", "limit_down", "provider_reference_price"})


def _archived_reader(dataset, root, registered):
    root = Path(root).resolve()
    owner = dataset.data.get("source_evidence_id")
    if not isinstance(owner, str) or not owner:
        raise ValueError("missing archived owner")
    def archived(name, expected, *, read=False):
        if not isinstance(name, str) or not isinstance(expected, str) or len(expected) != 64:
            raise ValueError("missing archived reference")
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name:
            raise ValueError("unsafe archived path")
        path = root / relative
        if any(parent.is_symlink() for parent in [path, *path.parents] if parent != root and parent.is_relative_to(root)):
            raise ValueError("symbolic archived path")
        if not path.resolve().is_relative_to(root):
            raise ValueError("archived path escape")
        entry = registered.get(name)
        if not entry or entry.get("owner_id") != owner or entry.get("sha256") != expected or path.stat().st_size != entry.get("size"):
            raise ValueError("unregistered archived reference")
        if read and path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("review exceeds bounded input")
        hasher = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda:stream.read(1024*1024), b""):
                hasher.update(block)
        if hasher.hexdigest() != expected:
            raise ValueError("archived content changed")
        return path.read_bytes() if read else None
    return archived


def full_membership_evidence(review, securities, manifest, review_sha256):
    """Bind the independently closed universe to these exact saved identities."""
    if not isinstance(review, dict) or review.get("schema") != "lqw-independent-official-daily-membership-review-v3":
        return None
    if (review.get("scope_closed_for_window") is not True or review.get("historical_signal_visibility_granted") is not False
            or review.get("unknown_membership_intervals") != 0):
        return None
    rows = review.get("securities", [])
    expected = {row["security_id"]:row for row in rows}
    actual = {row["security_id"]:row for row in securities}
    sources = {item["id"] for item in review.get("sources", [])}
    archived = {item["id"] for item in manifest}
    start, end = (review["reviewed_window"][key] for key in ("start", "end_exclusive"))
    iso_date(start);iso_date(end)
    if (len(expected) != len(rows) or len(actual) != len(securities) or set(expected) != set(actual)
            or review.get("retained_candidate_count") != len(expected) or not sources or not sources <= archived
            or not isinstance(review_sha256, str) or len(review_sha256) != 64
            or any(char not in "0123456789abcdef" for char in review_sha256) or end <= start):
        raise ResearchBlocked("readiness_full_membership", "完整范围证明与实际保存的证券集合、原件或日期不一致，不能只对删减后的集合重新编号。")
    for sid, source in expected.items():
        current = actual[sid]
        intervals = source.get("membership_intervals", [])
        if (current.get("market") != source.get("market") or current.get("membership_intervals") != intervals
                or not intervals):
            raise ResearchBlocked("readiness_full_membership", "证券的实际资格区间或市场与独立核验不一致。")
        cursor = start
        for interval in sorted(intervals, key=lambda row:row["start"]):
            if (interval["start"] != cursor or interval["end_exclusive"] <= cursor
                    or interval["status"] not in {"known", "excluded"} or not interval.get("source_refs")
                    or not set(interval["source_refs"]) <= sources):
                raise ResearchBlocked("readiness_full_membership", "完整范围的逐日资格仍有未知、空缺、重叠或未封存来源。")
            cursor = interval["end_exclusive"]
        if cursor != end:
            raise ResearchBlocked("readiness_full_membership", "资格区间没有覆盖完整核验日期。")
    return {"status":"verified", "start_date":start,
        "end_date":(date.fromisoformat(end)-timedelta(days=1)).isoformat(),
        "source_refs":sorted(sources), "qualification_sha256":review_sha256,
        "security_ids_sha256":digest(sorted(sid for sid,row in actual.items() if row["market"] in {"SSE", "SZSE"})),
        "retained_candidate_count":len(actual), "historical_signal_visibility_granted":False,
        "evidence_kind":"latest_series", "scope":"retrospective listing membership only; no market-field, tradeability or entitlement completeness grant"}


def membership_identity(dataset):
    return digest([{key:row.get(key) for key in ("security_id", "market", "membership_intervals")}
        for sid,row in sorted(dataset.securities.items())])


def archived_membership_evidence(dataset, root, registered):
    """Read a preserved independent review without granting complete scope.

    Invalid/unbound claims retain the data but cannot grant complete scope.
    The independently reviewed document, all cited original bytes, and their
    registered ownership must agree. No original publication time is invented.
    """
    if dataset.evidence == "synthetic":
        return None
    try:
        archived = _archived_reader(dataset, root, registered)
        reviews = [row for row in dataset.data.get("conversion_support_manifest", [])
                   if isinstance(row,dict) and row.get("role") == "qualification"]
        if len(reviews) != 1:
            return None
        review = json.loads(archived(reviews[0].get("path"), reviews[0].get("sha256"), read=True))
        sources = dataset.data.get("source_manifest", [])
        expected = full_membership_evidence(review, list(dataset.securities.values()), sources, reviews[0]["sha256"])
        if expected is None:
            return None
        for ref in expected["source_refs"]:
            candidates = [row for row in sources if isinstance(row, dict) and row.get("id") == ref and row.get("body_sha256") == ref
                          and row.get("api") == "official_support_original"]
            if len(candidates) != 1:
                return None
            archived(candidates[0].get("body_path"), ref)
        return expected
    except (OSError, ValueError, TypeError, KeyError, ResearchBlocked):
        return None


def bind_archived_membership(dataset, root, registered):
    """Bind actual original bytes separately from an explicit full-scope claim."""
    dataset._verified_membership_scope = None
    dataset._verified_membership_origins = None
    dataset._verified_identity_mappings = None
    expected = archived_membership_evidence(dataset, root, registered)
    if expected is None:
        return False
    identity = membership_identity(dataset)
    dataset._verified_membership_origins = {"proof":expected, "membership_sha256":identity}
    mappings = _archived_identity_mappings(dataset, root, registered, expected)
    if mappings is not None:
        dataset._verified_identity_mappings = {"proof":mappings, "identity_sha256":_identity_mapping_identity(dataset)}
    proof = dataset.data.get("full_shsz_membership_evidence")
    if not isinstance(proof, dict) or proof != expected:
        return False
    dataset._verified_membership_scope = {"proof_sha256":digest(proof), "membership_sha256":identity}
    return True


def _identity_mapping_identity(dataset):
    claim = dataset.data.get("provider_alias_reuse", {})
    ids = claim.get("securities", {}) if isinstance(claim, dict) else {}
    return digest({"claim":claim, "membership":membership_identity(dataset),
        "securities":{sid:{key:dataset.securities.get(sid, {}).get(key) for key in
            ("code", "provider_addresses", "source_refs")} for sid in sorted(ids)},
        "support":dataset.data.get("conversion_support_manifest"), "owner":dataset.data.get("source_evidence_id")})


def _address_on(addresses, day):
    active = {item["code"] for item in addresses if (not item.get("start") or item["start"] <= day)
              and (not item.get("end") or day < item["end"])}
    return next(iter(active)) if len(active) == 1 else None


def _archived_identity_mappings(dataset, root, registered, membership):
    """Rebuild code mappings from owned review/original bytes, never a JSON label."""
    claim = dataset.data.get("provider_alias_reuse")
    if dataset.evidence != "latest_series" or not isinstance(claim, dict):
        return None
    try:
        archived = _archived_reader(dataset, root, registered)
        support = dataset.data.get("conversion_support_manifest", [])
        def document(role):
            matches = [row for row in support if isinstance(row, dict) and row.get("role") == role]
            if len(matches) != 1:
                raise ValueError("ambiguous mapping support")
            item = matches[0]
            return item["sha256"], archived(item.get("path"), item.get("sha256"), read=True)
        review_sha, raw = document("alias_review")
        review = json.loads(raw)
        detail_sha, compressed = document("alias_target_review")
        qualification_sha, raw = document("qualification")
        qualification = json.loads(raw)
        if (review.get("schema") != "v04-official-alias-source-reuse-review-1"
                or review.get("qualification", {}).get("sha256") != qualification_sha
                or qualification_sha != membership["qualification_sha256"]
                or review.get("details", {}).get("sha256") != detail_sha
                or claim.get("review_sha256") != review_sha
                or claim.get("response_codes_preserved_in_originals") is not True
                or claim.get("historical_exchange_addresses_preserved_in_qualification") is not True):
            return None
        qualified = {item["security_id"]:item for item in qualification["securities"]}
        origins = dataset.data.get("source_manifest", [])
        official = {}
        for item in review["official_identity_sources"]:
            identity = item["sha256"]
            if item.get("id") != identity or identity in official or identity not in membership["source_refs"]:
                return None
            matches = [row for row in origins if row.get("id") == identity and row.get("body_sha256") == identity
                       and row.get("api") == "official_support_original"]
            if len(matches) != 1:
                return None
            source = matches[0]
            archived(source.get("body_path"), identity)
            if (registered[source["body_path"]]["size"] != item.get("bytes")
                    or source.get("url") != item.get("url")
                    or source.get("acquired_at") != item.get("actual_acquired_at")
                    or item.get("historical_known_at") is not None):
                return None
            official[identity] = deepcopy(source)
        if not official:
            return None
        mappings, seen, total, size = {}, set(), 0, 0
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            while line := stream.readline(1024 * 1024 + 1):
                size += len(line)
                if len(line) > 1024 * 1024 or size > 64 * 1024 * 1024:
                    return None
                item = json.loads(line)
                sid, day = item["security_id"], iso_date(item["date"])
                if (sid, day) in seen or not membership["start_date"] <= day <= membership["end_date"]:
                    return None
                seen.add((sid, day)); total += 1
                security, current = qualified[sid], dataset.securities[sid]
                addresses = security["provider_addresses"]
                codes, refs = item["verified_aliases"], item["official_alias_source_refs"]
                if (not isinstance(codes, list) or len(codes) < 2 or codes != sorted(set(codes))
                        or not isinstance(refs, list) or not refs or refs != sorted(set(refs))
                        or not set(refs) <= official.keys() or addresses != current.get("provider_addresses")
                        or set(codes) != {current["code"], *[address["code"] for address in addresses]}
                        or item["current_display_code"] != security["historical_provider_code"]
                        or item["current_display_code"] != current["code"]
                        or item["historical_exchange_address"] != _address_on(addresses, day)
                        or set(refs) != {ref for address in addresses for ref in address["source_refs"]}):
                    return None
                for address in addresses:
                    for key in ("start", "end"):
                        if address.get(key):
                            iso_date(address[key])
                    if address.get("start") and address.get("end") and address["start"] >= address["end"]:
                        return None
                value = {"codes":codes, "source_refs":refs, "provider_addresses":addresses}
                if mappings.setdefault(sid, value) != value:
                    return None
        reconstructed = {sid:{key:value[key] for key in ("codes", "source_refs")} for sid,value in mappings.items()}
        expected_claim = {"review_sha256":review_sha, "securities":reconstructed,
            "scope":"same dated stock observations only; no financial-business, restructuring entitlement or factor-boundary certification",
            "response_codes_preserved_in_originals":True, "historical_exchange_addresses_preserved_in_qualification":True}
        if (not mappings or total != review["details"]["rows"] or total != review["target_security_dates"]
                or len(mappings) != review["multi_address_security_count"] or expected_claim != claim
                or {ref for value in mappings.values() for ref in value["source_refs"]} != official.keys()):
            return None
        return {"kind":"archived_identity_mapping_reconstruction", "review_sha256":review_sha,
            "details_sha256":detail_sha, "qualification_sha256":qualification_sha,
            "start_date":membership["start_date"], "end_date":membership["end_date"],
            "contemporaneous_capture":False, "mappings":deepcopy(mappings), "originals":official}
    except (OSError, EOFError, ValueError, TypeError, KeyError, ResearchBlocked):
        return None


def identity_mapping_origin_proof(dataset, day):
    binding = getattr(dataset, "_verified_identity_mappings", None)
    if not binding:
        return None
    try:
        if binding["identity_sha256"] != _identity_mapping_identity(dataset):
            return None
        proof = binding["proof"]
        if not proof["start_date"] <= day <= proof["end_date"]:
            return None
        return proof
    except (TypeError, ValueError, KeyError):
        return None


def membership_origin_proof(dataset, day):
    binding = getattr(dataset, "_verified_membership_origins", None)
    if not binding or binding.get("membership_sha256") != membership_identity(dataset):
        return None
    proof = binding["proof"]
    if not proof["start_date"] <= day <= proof["end_date"]:
        return None
    return {"kind":"archived_membership_reconstruction", "qualification_sha256":proof["qualification_sha256"],
        "start_date":proof["start_date"], "end_date":proof["end_date"], "source_refs":proof["source_refs"],
        "contemporaneous_capture":False}


def membership_bound(dataset):
    binding = getattr(dataset, "_verified_membership_scope", None)
    return bool(binding and binding.get("proof_sha256") == digest(dataset.data.get("full_shsz_membership_evidence"))
                and binding.get("membership_sha256") == membership_identity(dataset))
