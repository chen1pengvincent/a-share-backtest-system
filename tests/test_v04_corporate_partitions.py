"""Company storage must preserve all originals while answering bounded queries."""
from copy import deepcopy
import hashlib
import json
import sqlite3

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from lqw.v04_inputs import Dataset, dataset_json_chunks
from lqw.v04_partitioned import write_partitioned, open_partitioned, open_registered_partitioned, LEGACY_FORMAT
from lqw.v04_corporate_partitions import CorporateSequence, COLLECTIONS


def fixture(count=100):
    return {"evidence_kind":"synthetic","calendar":["2023-01-03"],
        "securities":[{"security_id":f"S{i}","market":"SSE","membership_status":"unknown"} for i in range(count)],
        "bars":[],"corporate_actions":[{"security_id":f"S{i%count}","event_id":f"e{i%count}",
            "revision_id":f"r{i//count}","record_date":"2023-01-03","original":{"rows":["完整原件"*100]}}
            for i in range(count*3)],
        "corporate_action_issues":[{"security_id":"S0","dates":{"record_date":"20230104"}},
            {"security_id":"S0","dates":{"record_date":"bad"}}, {"code":"global"}],
        "corporate_no_distributions":[{"security_id":"S1","source_refs":["zero-is-not-an-action"]}]}


def saved(tmp_path, value):
    path=tmp_path/'dataset.sqlite'
    manifest=write_partitioned(path,value,value['bars'])
    data=open_registered_partitioned(path,expected_sha256=manifest['file_sha256'],expected_identity=manifest['identity'],
        validation_proof=manifest['validation_proof'])
    return path,manifest,data


def test_registered_open_keeps_company_directory_lazy_and_query_preserves_revisions(tmp_path):
    value=fixture()
    memory=Dataset(value)
    path,manifest,data=saved(tmp_path,value)
    assert manifest['identity']==memory.identity
    assert manifest['metadata']['corporate_actions']==value['corporate_actions']
    assert set(data.metadata_header).isdisjoint(COLLECTIONS)
    assert not data.statistics.get('corporate_decoded_rows',0)
    assert isinstance(data.data['corporate_actions'],CorporateSequence)
    assert len(data.data['corporate_actions'])==300
    result=list(data.iter_corporate_actions(securities=['S40']))
    assert result==list(memory.iter_corporate_actions(securities=['S40']))
    assert data.statistics['corporate_decoded_rows']==3
    result[0]['original']['rows'].clear()
    assert data.find_corporate_action('e40','r0')['original']['rows']
    with pytest.raises(ResearchBlocked,match='多个'):
        data.find_corporate_action('e40')
    assert list(data.iter_corporate_actions(securities=['S41'],event_ids=['e40']))==[]
    assert list(data.iter_corporate_actions(securities=[]))==[]
    assert list(data.iter_corporate_issues(securities=['S0'],through_date='2023-01-03'))==list(memory.iter_corporate_issues(securities=['S0'],through_date='2023-01-03'))
    assert list(data.iter_corporate_no_distributions(securities=['S1']))==value['corporate_no_distributions']
    assert list(data.iter_corporate_no_distributions(securities=[]))==[]
    assert data.data['corporate_actions'][-1]==value['corporate_actions'][-1]
    assert data.data['corporate_actions'][3:8:2]==value['corporate_actions'][3:8:2]
    with pytest.raises(TypeError):
        json.dumps(data.data['corporate_actions'])
    assert b''.join(dataset_json_chunks(data.data['corporate_actions']))==canonical(value['corporate_actions']).encode()
    assert data.metadata['corporate_actions']==value['corporate_actions']
    reviewed=data.with_reviews([])
    data.close()
    assert reviewed.find_corporate_action('e40','r0')['original']['rows']
    reviewed.close()


def test_large_event_selector_does_not_exceed_sql_variable_limit_or_lose_order(tmp_path):
    value=fixture(500)
    _,_,data=saved(tmp_path,value)
    data._db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER,999)
    ids=[f'e{i}' for i in range(2500)]
    assert list(data.iter_corporate_actions(event_ids=ids))==value['corporate_actions']
    # Unknown-scope issues match each batch but must be returned only once.
    assert list(data.iter_corporate_issues(securities=[f'S{i}' for i in range(2500)]))==value['corporate_action_issues']
    data.close()


def test_old_format_remains_readable_and_keeps_same_identity(tmp_path):
    value=fixture(3)
    path,manifest,data=saved(tmp_path,value);data.close();path.chmod(0o600)
    with sqlite3.connect(path) as db:
        header=json.loads(db.execute('SELECT payload FROM header').fetchone()[0])
        header['format']=LEGACY_FORMAT;header['metadata']=manifest['metadata'];header.pop('corporate_directory')
        header['validation_roots'].pop('corporate_directory_sha256')
        header['validation_roots']['metadata_sha256']=hashlib.sha256(canonical(header['metadata']).encode()).hexdigest()
        db.execute('UPDATE header SET payload=?',(canonical(header).encode(),))
        db.execute('DROP TABLE corporate_rows');db.execute('DROP TABLE corporate_chunks')
    old=open_partitioned(path)
    assert old.identity==Dataset(value).identity
    assert list(old.iter_corporate_actions())==value['corporate_actions']
    proof=old.export_validation_proof();old.close()
    registered=open_registered_partitioned(path,expected_identity=manifest['identity'],expected_sha256=proof['file_sha256'],validation_proof=proof)
    assert list(registered.iter_corporate_actions(securities=['S0']))==list(Dataset(value).iter_corporate_actions(securities=['S0']))
    registered.close()


@pytest.mark.parametrize('damage',['drop_row','index_sid','payload','extra_chunk','descriptor'])
def test_changed_directory_cannot_pass_full_verification(tmp_path,damage):
    path,_,data=saved(tmp_path,fixture(3));data.close();path.chmod(0o600)
    with sqlite3.connect(path) as db:
        if damage=='drop_row':
            db.execute("DELETE FROM corporate_rows WHERE collection='corporate_actions' AND ordinal=0")
        elif damage=='index_sid':
            db.execute("UPDATE corporate_rows SET security_id='S2' WHERE collection='corporate_actions' AND ordinal=0")
        elif damage=='payload':
            db.execute("UPDATE corporate_chunks SET payload=? WHERE id=0",(b'invalid',))
        elif damage=='extra_chunk':
            db.execute("INSERT INTO corporate_chunks SELECT 999,collection,security_id,row_count,raw_bytes,sha256,payload FROM corporate_chunks WHERE id=0")
        else:
            header=json.loads(db.execute('SELECT payload FROM header').fetchone()[0])
            header['corporate_directory']['corporate_actions']['array_sha256']='0'*64
            db.execute('UPDATE header SET payload=?',(canonical(header).encode(),))
    with pytest.raises(ResearchBlocked):
        open_partitioned(path)


def test_full_directory_survives_input_rewrite_and_unknown_global_dates(tmp_path):
    value=fixture(4)
    value['corporate_action_issues'].append({'security_id':'S0','record_date':'20240103','dates':{}})
    _,_,first=saved(tmp_path,value)
    path=tmp_path/'copy.sqlite'
    rewritten=write_partitioned(path,{k:v for k,v in first.data.items() if k not in {'bars','content_sha256'}},first.iter_bars())
    first.close()
    second=open_partitioned(path,expected_identity=Dataset(value).identity)
    assert rewritten['identity']==second.identity
    assert second.metadata['corporate_actions']==value['corporate_actions']
    assert [r.get('code') for r in second.iter_corporate_issues(securities=['S0'],through_date='2023-01-03')]==[None,'global']
    second.close()
