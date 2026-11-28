"""Compile reviewed, source-bound conversion terms without inferring missing terms.

Hashes prove that the cited originals and mapped values have not changed. They
do not prove the prose meaning of an issuer document; that remains review work.
"""
from copy import deepcopy
import hashlib
from pathlib import Path

from .contracts import ResearchBlocked
from .corporate_actions import RESEARCH_VERSION, validate_event
from .daily_research import _file
from .data import canonical
from .identity_scope import validate_supporting_events
from .listing_intervals import checked_intervals, interval_at
from .conversion_claim import validate_plan_events, check_initial_market_reference

VERSION = 'source-bound-share-exchange-v1'


def fail(message):
    raise ResearchBlocked('share_exchange_sources', message)


def sha(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def compile_share_exchanges(root, manifest, plan, identities, calendar, bars=None):
    entries = manifest.get('reviewed_share_exchanges')
    version = plan.get('share_exchange_contract')
    if version is None and entries is None:
        if 'share_exchange_events_sha256' in plan:
            fail('换股条款指纹不能脱离显式事件合同单独存在。')
        validate_supporting_events(plan, [])
        validate_plan_events(plan, [])
        return [], []
    if (version != VERSION or type(entries) is not list or not entries
            or plan.get('share_exchange_events_sha256') != sha(entries)):
        fail('换股条款必须同时登记研究计划、完整来源清单和逐项内容指纹。')
    root = Path(root)
    files = {item['path']: item for item in manifest.get('files', [])}
    proofs = {}
    for proof in manifest.get('proofs', []):
        key = proof.get('id')
        if type(key) is not str or not key or key in proofs:
            fail('换股依据的来源身份重复或缺失。')
        proofs[key] = proof
    securities = {sec['security_id']: sec for sec in identities}
    if len(securities) != len(identities) or set(securities) != set(plan['selection']['security_ids']):
        fail('换股资料必须覆盖预先登记的全部原证券和承接证券身份。')
    intervals = {sid: checked_intervals(sec) for sid, sec in securities.items()}
    verified_proofs = {}

    def proof_ref(key):
        if type(key) is not str or key not in proofs:
            fail('换股字段引用了未登记的原件。')
        if key not in verified_proofs:
            proof = proofs[key]
            path = proof.get('path')
            if (type(path) is not str or path not in files or not proof.get('url') or not proof.get('meaning')):
                fail('换股原件必须属于冻结清单并明确来源与用途。')
            raw = _file(root, path).read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if (digest != proof.get('sha256') or digest != files[path].get('sha256')
                    or len(raw) != files[path].get('bytes')):
                fail('换股原件内容与登记指纹不一致。')
            verified_proofs[key] = {'id': key, 'path': path, 'sha256': digest, 'bytes': len(raw), 'url': proof['url']}
        return verified_proofs[key]

    def field_binding(binding, expected, refs):
        if (type(binding) is not dict or set(binding) != {'value', 'source_refs', 'locator'}
                or canonical(binding['value']) != canonical(expected)
                or type(binding['source_refs']) is not list or not binding['source_refs']
                or any(type(ref) is not str or ref not in refs for ref in binding['source_refs'])
                or len(binding['source_refs']) != len(set(binding['source_refs']))
                or type(binding['locator']) is not str or not binding['locator'].strip()):
            fail('换股每个日期、身份、现金和股份条款必须有原件位置及完全一致的字段映射。')
        for ref in binding['source_refs']:
            proof_ref(ref)

    events, checks, seen = [], [], set()
    for entry in entries:
        if (type(entry) is not dict
                or set(entry) != {'event', 'fractional_allocation_policy', 'field_evidence'}):
            fail('换股记录必须包含完整分阶段事件、零碎股政策和逐字段原件映射。')
        event = validate_event(entry['event'], securities=securities, calendar=calendar, allow_research=True)
        if event['schema_version'] != RESEARCH_VERSION or event['kind'] != 'share_exchange' or event['id'] in seen:
            fail('来源换股编译仅接受独立、不重复且明确研究证据边界的换股事件。')
        seen.add(event['id'])
        source, stages = event['security_id'], event['stages']
        transition = event.get('transition_claim')
        target = stages['entitlement']['terms']['target_security_id']
        registration = stages['registration']['date']
        listing = stages['share_listing']['date']
        if interval_at(intervals[source], registration) is None or interval_at(intervals[target], listing) is None:
            fail('换股登记日或股份可交易日不在对应证券真实上市区间。')
        if listing <= calendar[-1] and listing not in calendar:
            fail('换入股份可交易日必须是已核对的真实交易日，不能自动滚到下一日。')
        allocation = stages['entitlement']['terms'].get('fractional_allocation')
        expected_policy = 'explicit_account_allocation' if allocation is not None else 'integral_or_block'
        if entry['fractional_allocation_policy'] != expected_policy:
            fail('零碎股须按实际账户分配证据处理；没有分配证据时只能整股通过、零碎阻断。')
        evidence = entry['field_evidence']
        expected_evidence = {'security_id', 'conversion_election', *stages} | ({'transition_claim'} if transition else set())
        if type(evidence) is not dict or set(evidence) != expected_evidence:
            fail('换股字段证据必须逐阶段完整覆盖，不能借用其他事件的已审标签。')
        field_binding(evidence['security_id'], source, set(stages['registration']['source_refs']))
        if 'conversion_election' not in event:
            fail('换股须预先明确现金选择研究政策，不能默认为未行权。')
        field_binding(evidence['conversion_election'], event['conversion_election'],
                      {ref for stage in stages.values() for ref in stage['source_refs']})
        for phase, stage in stages.items():
            refs = set(stage['source_refs'])
            for ref in refs:
                proof_ref(ref)
            required = {'date': stage['date'], **{'terms.' + key: value for key, value in stage['terms'].items()}}
            if transition and phase == 'entitlement':
                # This value is a declared market-based research valuation,
                # not a cash or conversion price prescribed by the issuer.
                required.pop('terms.reference_price')
            for key in ('known_at', 'publication_date_evidence'):
                if stage[key] is not None:
                    required[key] = stage[key]
            mapped = evidence[phase]
            if type(mapped) is not dict or set(mapped) != set(required):
                fail('换股日期、已知公告时间或条款的原件映射缺失或含多余字段。')
            for key, value in required.items():
                field_binding(mapped[key], value, refs)
        initial_market_row = None
        if transition:
            if intervals[source][-1]['end'] != transition['recognition_date']:
                fail('本版待换股请求权的研究记账节点必须等于原证券终止上市日，不能猜测实际登记日期。')
            mapped = evidence['transition_claim']
            keys = {'registration_completed_by', 'completion_publication_date'}
            if type(mapped) is not dict or set(mapped) != keys:
                fail('登记完成上界及其公告日期必须分别绑定原件。')
            for key in keys:
                field_binding(mapped[key], transition[key], set(stages['share_listing']['source_refs']))
            if transition['recognition_date'] <= calendar[-1]:
                initial_market_row = check_initial_market_reference(transition, target, bars)
        events.append(event)
        checks.append({'event_id': event['id'], 'source_security_id': source, 'target_security_id': target,
                       'status': 'source_bytes_and_explicit_terms_bound_not_semantic_certification',
                       'entry_sha256': sha(entry), 'fractional_allocation_policy': expected_policy,
                       'field_evidence': deepcopy(evidence),
                       'proofs': [deepcopy(verified_proofs[ref]) for ref in sorted({ref for stage in stages.values() for ref in stage['source_refs']})],
                       'unknown_publication_times_retained': {phase: stage['known_at'] for phase, stage in stages.items()}})
        if transition:
            checks[-1].update(transition_claim=deepcopy(transition), initial_market_reference=initial_market_row,
                              initial_reference_status='checked' if initial_market_row is not None else 'future_stage_not_applied',
                              valuation_is_research_assumption_not_issuer_fair_value=True)
    validate_supporting_events(plan, events)
    validate_plan_events(plan, events, through_date=calendar[-1])
    return events, checks
