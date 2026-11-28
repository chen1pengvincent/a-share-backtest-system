"""Extract dated membership/rule reviews from an existing portable data pack.

Only source locations and optional explicit subset scope change. This command
does not extend reviewed dates or turn a vendor listing into official evidence.
Run again after moving the pack; emitted absolute paths are local build inputs.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data_integrity import sha256


def prepare(base, output, codes=None, support_archive=None):
    base, output = base.resolve(), output.resolve()
    manifest = json.loads((base/'manifest.json').read_text())
    metadata = json.loads((base/'meta.json').read_text())
    for name in ('meta.json', manifest['evidence_index']):
        if sha256(base/name) != manifest['files_sha256'][name]:
            raise ValueError('基础数据索引摘要不符: '+name)
    index = json.loads((base/manifest['evidence_index']).read_text())
    by_hash = {checksum:base/name for name,checksum in manifest['files_sha256'].items()}
    for record in index['records']:
        by_hash[record['sha256']] = base/record['local_path'] if index.get('path_base') == 'index_directory' else Path(record['local_path'])
    support_archive = Path(support_archive or ROOT/'config/data-support')
    extra_index = support_archive/'rule-originals.json'
    if extra_index.exists():
        for record in json.loads(extra_index.read_text()):
            by_hash.setdefault(record['sha256'], support_archive/record['path'])
    qualification_ref = next(v for v in metadata['conversion_support_manifest'] if v['role']=='qualification')
    original_review = by_hash[qualification_ref['sha256']]
    if sha256(original_review) != qualification_ref['sha256']:
        raise ValueError('历史范围复核原件摘要不符')
    qualification = json.loads(original_review.read_text())
    output.mkdir(parents=True, exist_ok=False)
    originals = output/'originals'; originals.mkdir()
    copied, omitted = {}, []

    def materialize(checksum):
        original = by_hash.get(checksum)
        if original is None or not original.is_file() or sha256(original) != checksum:
            raise ValueError('已核原件缺失或摘要不符: '+checksum)
        if checksum not in copied:
            target = originals/(checksum+original.suffix)
            shutil.copy2(original,target); copied[checksum] = target
        return str(copied[checksum])

    shutil.copy2(original_review, output/'qualification-original.json')
    for source in qualification['sources']:
        source['path'] = materialize(source['sha256'])
        for prefix in ('text','receipt'):
            checksum = source.get(prefix+'_sha256')
            if checksum and checksum in by_hash:
                source[prefix+'_path'] = materialize(checksum)
            elif source.get(prefix+'_path'):
                # The delivery retains primary bytes; some older intermediate
                # extracted text/transport receipts were not in the data pack.
                # Preserve those references in qualification-original.json,
                # rather than manufacturing replacement receipts or hashes.
                omitted.append(dict(source=source['id'], role=prefix, sha256=checksum))
                source.pop(prefix+'_path',None); source.pop(prefix+'_sha256',None)
    securities = metadata['securities']
    if codes:
        selected = set(codes)
        securities = [v for v in securities if v['code'] in selected]
        if {v['code'] for v in securities} != selected:
            raise ValueError('选择中有未知或重复地址；请先复核证券身份')
        ids = {v['security_id'] for v in securities}
        qualification['securities'] = [v for v in qualification['securities'] if v['security_id'] in ids]
        qualification.update(scope_closed_for_window=False, membership_scope='explicit_subset_of_retained_review',
                             retained_candidate_count=len(securities))
    qualification['rebuild_source'] = dict(original_review_sha256=qualification_ref['sha256'],
        original_review_file='qualification-original.json', explicit_codes=sorted(codes or []),
        meaning='保留原始已核范围和日期；仅重定位原件，并在指定时选取明确子集。')
    addresses = {v['code']:dict(security_id=v['security_id'],venue=v['market'],
        provider_listing_interval=dict(start=v['list_date'],end=v.get('delist_date')),
        venue_listing_interval=dict(start=v['list_date'],end=v.get('delist_date'),source_refs=v.get('source_refs',[])),
        aliases=v.get('provider_addresses',[])) for v in securities}
    if len(addresses) != len(securities):
        raise ValueError('当前地址存在复用，请使用复核后的独立地址映射')
    rules = deepcopy(metadata['historical_rule_catalog'])
    for source in rules['sources'].values():
        source['path'] = materialize(source['sha256'])
    report = dict(base_manifest_sha256=sha256(base/'manifest.json'), securities=len(securities),
        reviewed_window=qualification['reviewed_window'], original_files=len(copied),
        optional_prior_artifacts_not_in_data_pack=omitted,
        historical_scope_extended=False, original_review_retained=True)
    for name,value in [('address-map.json',addresses),('qualification.json',qualification),
                       ('rules.json',rules),('support-export.json',report)]:
        (output/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
    return {k:v for k,v in report.items() if k!='optional_prior_artifacts_not_in_data_pack'}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--codes',nargs='+');p.add_argument('--support-archive',type=Path);a=p.parse_args()
    print(json.dumps(prepare(a.base,a.out,a.codes,a.support_archive),ensure_ascii=False))
