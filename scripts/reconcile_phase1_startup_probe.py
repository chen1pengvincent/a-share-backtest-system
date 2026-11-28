"""Append the observed legacy startup probe spend; never recreate missing bodies."""
import ast
import inspect
import json
import sqlite3
import textwrap
from datetime import datetime
from pathlib import Path

from lqw.data import API_FIELDS,TushareClient,canonical
from lqw.multiyear_provider import PROGRAMME,budget_atomic,digest,ledger,now


def main():
    base=Path(__file__).resolve().parents[1]
    out=base/'evidence/phase1-data-20261012/startup-probe-reconciliation-v1.json'
    workspace=base/'workspaces/phase1-data-20261012'
    task_id='task-6f81c31ca7be443eaec23790ef669587'
    with sqlite3.connect((workspace/'workspace.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        task=dict(db.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone())
    assert task['kind']=='probe' and task['status']=='succeeded'
    result=json.loads(task['result'])
    source=textwrap.dedent(inspect.getsource(TushareClient.probe))
    tree=ast.parse(source)
    requests=next(ast.literal_eval(node.value) for node in ast.walk(tree)
                  if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='requests' for t in node.targets))
    assert set(requests)==set(result['capabilities']) and len(requests)==12
    assert all(item['attempts']==1 for item in result['capabilities'].values())
    stamp=datetime.fromisoformat(task['started_at']).timestamp()
    evidence={'schema_version':'lqw-retrospective-startup-probe-reconciliation-v1',
        'task':task,'probe_implementation_sha256':digest(source.encode()),
        'boundary':'This legacy automatic probe bypassed pre-request accounting and the 1.25-second pacing policy. Append actual reported attempts without resetting history. Original response bodies and per-request timestamps were not retained and cannot be reconstructed. These records confer no data qualification.',
        'source_workspace':str(workspace),'attempts':[]}
    with ledger() as (db,root):
        before=db.execute("SELECT COUNT(*) FROM attempts WHERE provider='tushare'").fetchone()[0]
        for api,params in requests.items():
            call={'api':api,'params':params,'limit':10,'fields':API_FIELDS[api],'provider':'tushare','programme_sha256':PROGRAMME}
            key=digest(canonical(call));relative=f'retrospective-probes/{task_id}-{api}.json'
            receipt={'schema_version':'lqw-retrospective-probe-receipt-v1','task_id':task_id,'call':call,
                'reported_result':result['capabilities'][api],'raw_body_available':False,
                'request_timestamp_precision':'task_start_only_not_individual_request_time',
                'task_started_at':task['started_at'],'task_finished_at':task['updated_at'],
                'originals_qualified':False,'source_task_sha256':digest(canonical(task))}
            existing=db.execute('SELECT id FROM attempts WHERE receipt=?',(relative,)).fetchall()
            assert len(existing)<=1
            if existing:
                assert (root/relative).read_bytes()==canonical(receipt)
                attempt=existing[0][0]
            else:
                budget_atomic(db,root/relative,canonical(receipt))
                attempt=db.execute('INSERT INTO attempts(provider,endpoint,request_key,started,status,receipt) VALUES(?,?,?,?,?,?)',
                    ('tushare',api,key,stamp,'retrospective_probe_raw_body_unavailable',relative)).lastrowid
                db.commit()
            evidence['attempts'].append({'id':attempt,'api':api,'request_key':key,'receipt':relative,'sha256':digest(canonical(receipt))})
        after=db.execute("SELECT COUNT(*) FROM attempts WHERE provider='tushare'").fetchone()[0]
    evidence.update(recorded_at=now(),counter_before=before,counter_after=after,actual_probe_attempts=12)
    if out.exists():
        previous=json.loads(out.read_bytes())
        assert previous['attempts']==evidence['attempts'] and after==before
        print(json.dumps({'already_reconciled':True,'counter':after}));return
    out.write_bytes(canonical(evidence))
    print(json.dumps({'counter_before':before,'counter_after':after,'reconciled_attempts':12}))


if __name__=='__main__':main()
