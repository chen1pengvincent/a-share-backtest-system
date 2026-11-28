import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from lqw import data_integrity as D
from scripts.pack_portable_evidence import pack


def original_dataset(tmp_path):
    original=tmp_path/'upstream/notice.pdf';original.parent.mkdir();original.write_bytes(b'issuer notice bytes')
    root=tmp_path/'data';root.mkdir()
    for name in ('meta.json','bars.npz','day_index.npz','corporate.json'):(root/name).write_bytes(name.encode())
    record=dict(evidence_id='issuer-1',source_type='issuer_announcement',original_url='https://example.invalid/notice',local_path=str(original),sha256=D.sha256(original),acquired_at='2026-11-08T06:18:58+00:00',published_at=None,earliest_visible_at='2012-05-31T00:00:00+08:00',security_ids=['S1'],event_ids=['E1'],proves=['ex_date'],not_certified=['account_tax','fractional_shares'])
    (root/'evidence-index.json').write_text(json.dumps({'records':[record]}))
    (root/'manifest.json').write_text(json.dumps({'evidence_index':'evidence-index.json','files_sha256':{p.name:D.sha256(p) for p in root.iterdir()}}))
    return root,original,record


def read(root):
    gate=D.DataQualityGate(SimpleNamespace(root=str(root),meta={'evidence_kind':'reconstructed'}))
    return gate,gate._load_evidence(json.loads((root/'manifest.json').read_text()))


def test_pack_move_remove_original_and_unrelated_cwd(tmp_path,monkeypatch):
    root,original,record=original_dataset(tmp_path)
    assert read(root)[1]['issuer-1'].local_path==str(original)
    report=pack(root);moved=tmp_path/'relocated/data';moved.parent.mkdir();shutil.move(root,moved);shutil.rmtree(original.parent)
    elsewhere=tmp_path/'elsewhere';elsewhere.mkdir();monkeypatch.chdir(elsewhere)
    gate,loaded=read(moved);assert not gate.groups
    proof=loaded['issuer-1'];assert Path(proof.local_path).is_relative_to(moved)
    assert proof.sha256==record['sha256'] and list(proof.proves)==record['proves']
    assert proof.visible_as_of('2012-06-01T00:00:00+08:00') and not proof.visible_as_of('2012-05-30T00:00:00+08:00')
    assert report['economic_input_sha256']=={name:D.sha256(moved/name) for name in report['economic_input_sha256']}
    for name,identity in json.loads((moved/'manifest.json').read_text())['files_sha256'].items():assert D.sha256(moved/name)==identity


@pytest.mark.parametrize('change',['missing','tampered','external_path','unknown_base'])
def test_portable_evidence_never_falls_back_to_old_original(tmp_path,change):
    root,original,record=original_dataset(tmp_path);pack(root)
    index=root/'evidence-index.json';payload=json.loads(index.read_text());local=root/payload['records'][0]['local_path']
    if change=='missing':local.unlink()
    elif change=='tampered':local.write_bytes(b'changed notice')
    elif change=='external_path':payload['records'][0]['local_path']=str(original);index.write_text(json.dumps(payload))
    else:payload['path_base']='working_directory';index.write_text(json.dumps(payload))
    assert original.is_file()
    gate,loaded=read(root);assert loaded=={};assert any(r['kind']=='evidence_index' and r['status']=='CONFLICT' for r in gate.groups.values())
