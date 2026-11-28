"""Cross-version regression through actual worker input checks, without copying old inputs."""
from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3
import time

from lqw.store import Store,digest
from lqw.data import canonical
from lqw.detail_store import DetailSink
from lqw.engine import run_backtest
from lqw.worker import _inputs
from lqw.multiyear_provider import now
from scripts import delivery_resources as resources


class ReadOnlyStore(Store):
    def __init__(self,root):
        self.root=Path(root).resolve();self.path=self.root/'workspace.sqlite3'
    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
        try:yield db
        finally:db.close()


def main():
    base=resources.BASE;out=base/'evidence/phase1-data-20261012/legacy-regression-v1'
    if out.exists():raise ValueError('REGRESSION_OUTPUT_EXISTS')
    out.mkdir()
    bound=1024**3
    stage,plan=resources.reserve('phase1_legacy_account_regression',[out],bound,bound,
        {'normalised_and_results':bound,'temporary':bound,'backup':0},
        {'original_inputs_copied':False,'original_workspaces_read_only':True},
        resources.EVIDENCE/'phase1-legacy-regression-v1-storage-preflight.json',
        registration_path=resources.EVIDENCE/'resource-storage-registration-v3.json')
    result={'started_at':now(),'comparison':'cross-version exact output; not original-build UI replay',
            'original_workspaces_read_only':True,'original_large_inputs_copied':False,'cases':[]}
    try:
        accepted=json.loads((resources.EVIDENCE/'native-v9-research-acceptance-v1.json').read_bytes())
        workspace=base/'workspaces/imported-97b8436e59814d119b528a2db5a7d29d'
        cases=[(item['scope'],ReadOnlyStore(workspace),json.loads(Path(item['baseline']['path']).read_bytes()))
               for item in accepted['accepted_account_scopes']]
        legacy=ReadOnlyStore(resources.EVIDENCE/'independent-account/legacy-native-regression-v7/workspace')
        cases.append(('legacy-2025',legacy,legacy.get_document('run-task-ee24abbd9c6144bca2fdcb288386ea1e')))
        for name,store,original in cases:
            start=time.monotonic();print(json.dumps({'case':name,'status':'checking_originals'}),flush=True)
            _,snapshot,spec=_inputs(store,{'strategy_id':original['strategy_id'],'snapshot_id':original['snapshot_id'],
                'parameters':original['parameters']},purpose='backtest')
            expected=original['result']
            if spec!=expected['manifest']['spec']:raise ValueError('ORIGINAL_SPEC_DIFFERS')
            sink=DetailSink(out/name/'details') if expected['manifest'].get('detail_mode')=='artifact' else None
            actual=run_backtest(spec,snapshot,detail_sink=sink)
            record={'scope':name,'worker_input_checks_passed':True,'snapshot_id':original['snapshot_id'],
                'expected_result_sha256':digest(expected),'actual_result_sha256':digest(actual),
                'exact_json_match':actual==expected,'elapsed_seconds':time.monotonic()-start,
                'detail_originals_recomputed':sink is not None}
            (out/(name+'-result.json')).write_bytes(canonical(actual))
            result['cases'].append(record);print(json.dumps(record),flush=True)
            if actual!=expected:raise ValueError('LEGACY_ACCOUNT_REGRESSION_MISMATCH_'+name)
        result.update(status='passed',finished_at=now())
    except BaseException as exc:
        result.update(status='failed',finished_at=now(),error=type(exc).__name__,message=str(exc))
        raise
    finally:
        (out/'summary.json').write_bytes(canonical(result))
        resources.finish(stage,plan,result,resources.EVIDENCE/'phase1-legacy-regression-v1-storage-completion.json')


if __name__=='__main__':main()
