"""Exercise lock contention inside the signed worker with fake Keychain/HTTP."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.store import Store


SOURCE = r'''
from concurrent.futures import ThreadPoolExecutor
import fcntl, json, sys, threading, uuid
from pathlib import Path
import httpx
import lqw.ai as ai
from lqw.ai_budget import Budget, KEY_SERVICE
from lqw.build_info import build_identity
from lqw.store import canonical

class MemoryVault:
    def __init__(self):
        self.items = {}
        self.entered = threading.Event()
        self.release = threading.Event()
    def get(self, service, account, optional=False):
        return self.items.get((service, account))
    def put(self, service, account, value, replace=False):
        self.items[service, account] = value
    def has_entry(self, service, account):
        self.entered.set()
        assert self.release.wait(3)
        return (service, account) in self.items

class Probe:
    def __init__(self, parameters):
        self.parameters = parameters
        self.done = False
    def on_close(self, context):
        if self.done:
            return TargetPortfolio({}, rebalance=False)
        self.done = True
        vault = MemoryVault()
        budget = Budget(vault)
        budget.initialize(Path(self.parameters['budget_path']) / uuid.uuid4().hex)
        vault.put(KEY_SERVICE, 'primary', 'SYNTHETIC_FROZEN_KEY')
        calls, conflicts = [], []
        original_factory, original_flock = ai.Vault, fcntl.flock
        def respond(request):
            calls.append(1)
            return httpx.Response(200, json={'model':'deepseek-flash',
                'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2},
                'choices':[{'finish_reason':'stop','message':{
                'content':canonical({'synthetic_connection_test':True})}}]})
        def flock(fd, flags):
            try:
                return original_flock(fd, flags)
            except BlockingIOError:
                conflicts.append(1)
                vault.release.set()
                raise
        try:
            ai.Vault = lambda **kwargs: vault
            fcntl.flock = flock
            client = ai.DeepSeek(budget, price_checker=lambda: {'fixture':'offline'},
                                 transport=httpx.MockTransport(respond))
            with ThreadPoolExecutor(max_workers=2) as pool:
                status = pool.submit(ai.capability)
                assert vault.entered.wait(2)
                result = client.call({'purpose':'credential_probe',
                    'messages':[{'role':'user','content':'synthetic'}]})
                assert status.result(timeout=3)['enabled'] is True
            assert result['status'] == 'verified' and len(calls) == 1 and conflicts
            assert budget.summary()['request_count'] == 1
            output = Path(self.parameters['output'])
            probes = json.loads(output.read_text()) if output.exists() else []
            probes.append({
                'status':'passed','packaged':bool(getattr(sys,'frozen',False)),
                'executable':sys.executable,'provenance':build_identity(),
                'mock_http_requests':len(calls),'local_lock_conflicts':len(conflicts),
                'fake_budget_request_count':budget.summary()['request_count'],
                'real_model_requests':0,'real_keychain_used':False})
            output.write_text(json.dumps(probes))
        finally:
            vault.release.set()
            ai.Vault, fcntl.flock = original_factory, original_flock
        return TargetPortfolio({}, rebalance=False)

def create_strategy(parameters):
    return Probe(parameters)
'''


def main():
    app = ROOT / 'dist/Local Quant Workbench.app'
    executable = app / 'Contents/MacOS/LocalQuantWorkbench'
    manifest = json.loads((app / 'Contents/Resources/build-manifest.json').read_text())
    workspace = ROOT / 'workspaces' / ('AI锁冲突离线验证-' + uuid.uuid4().hex[:8])
    store = Store(workspace)
    output = workspace / 'frozen-ai-lock-result.json'
    (workspace / 'fake-budget').mkdir()
    report = {'status': 'running', 'source_sha256': manifest['source_sha256'],
              'workspace': str(workspace), 'os_network_policy': '(version 1) (allow default) (deny network*)',
              'real_model_requests': 0, 'steps': [], 'synthetic_source_sha256': hashlib.sha256(SOURCE.encode()).hexdigest()}
    def run(kind, payload):
        task = store.enqueue(kind, payload)
        done = subprocess.run(['/usr/bin/sandbox-exec', '-p', report['os_network_policy'],
            str(executable), '--workspace', str(workspace), '--worker', '--once', '--no-browser'],
            cwd='/private/tmp', capture_output=True, timeout=60)
        actual = store.task(task['id'])
        report['steps'].append({'id': task['id'], 'kind': kind, 'exit_code': done.returncode,
                                'status': actual['status'], 'error': actual.get('error')})
        assert done.returncode == 0 and actual['status'] == 'succeeded', report['steps'][-1]
        return actual['result']
    try:
        demo = run('demo', {})
        strategy = store.add_document('strategy', {'name': 'Known offline AI lock fixture', 'spec': {
            'strategy': {'kind':'python','source':SOURCE,'trusted_code_ack':True,'price_basis':'raw',
                'warmup':0,'history_window':1,'required_fields':['close'],'availability':'after_publication',
                'universe':['DEMO_SH'], 'parameters':{'budget_path':str(workspace/'fake-budget'), 'output':str(output)}}}})
        run('backtest', {'strategy_id':strategy['id'],'snapshot_id':demo['snapshot_id'],
                         'parameters':{'start_date':'2012-01-02','end_date':'2012-01-03'}})
        probes = json.loads(output.read_text())
        # Main account, independent subperiod, zero slippage and double slippage.
        assert len(probes) == 4
        for probe in probes:
            assert probe['status'] == 'passed' and probe['packaged'] is True and probe['provenance'] == manifest
            assert Path(probe['executable']) == executable
            assert probe['mock_http_requests'] == probe['fake_budget_request_count'] == 1
            assert probe['local_lock_conflicts'] >= 1 and probe['real_keychain_used'] is False
        report.update(status='passed', frozen_probes=probes)
    finally:
        if report['status'] != 'passed': report['status'] = 'failed'
        (ROOT/'evidence/round2/ai-lock-frozen-contention.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'status':report['status'],'source_sha256':report['source_sha256']}))


if __name__ == '__main__':
    main()
