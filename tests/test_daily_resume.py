"""Resume an interrupted real account; compare every economic output."""
import json
from pathlib import Path

import pytest

from test_daily_verified_workflow import workflow, run
from scripts import run_verified_backtest as runner
from scripts.compare_verified_runs import compare_runs
from lqw.daily_verification import verify


def interrupt(workflow, monkeypatch):
    args, data, out = workflow
    original = runner.run_backtest.E.Engine.signal_market

    def stop_after_opening(self, ordinal, *args, **kwargs):
        if self.panel.calendar[ordinal] == '2020-01-03':
            raise KeyboardInterrupt('test interruption after account writes')
        return original(self, ordinal, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(runner.run_backtest.E.Engine, 'signal_market', stop_after_opening)
        with pytest.raises(KeyboardInterrupt):
            runner.main(args[2:] + ['--checkpoint-every', '2'])
    saved = json.loads((out / 'checkpoint.json').read_text())
    assert saved['sessions'] == 2
    assert not json.loads((out / 'summary-run.json').read_text())['run_complete']
    assert not (out / 'run_manifest.json').exists()
    # Simulate a torn output line after the committed end-of-day boundary.
    with (out / 'daily-run.jsonl').open('a') as stream:
        stream.write('{incomplete')


@pytest.mark.parametrize('stateful', [False, True])
def test_resume_rolls_back_partial_day_and_matches_uninterrupted(workflow, monkeypatch, tmp_path, stateful):
    args, data, out = workflow
    if stateful:
        path = Path(args[args.index('--strategy') + 1])
        spec = json.loads(path.read_text())
        spec.update(kind='python', state_policy='explicit_json', parameters={}, source='''def evaluate(context, parameters, state):
    state = {"calls": state.get("calls", 0) + 1}
    if context["phase"] == "position_management":
        return {"exits": [], "state": state}
    candidates = []
    if state["calls"] % 2 == 0:
        for sid in context["securities"]:
            bar = context["current"][sid]
            candidates.append({"security_id": sid, "target_weight": "0.2", "score": "1",
                "anchors": {"signal_date": context["date"], "signal_close": bar["close"], "signal_low": bar["low"]},
                "reason": "stateful resume test"})
    return {"candidates": candidates, "state": state}
''')
        path.write_text(json.dumps(spec))
    baseline = tmp_path / 'baseline'
    baseline_args = [str(baseline) if value == str(out) else value for value in args]
    result = run(baseline_args)
    assert result.returncode == 0, result.stdout + result.stderr
    interrupt(workflow, monkeypatch)
    assert runner.main(args[2:] + ['--resume', '--checkpoint-every', '2']) == 0
    assert verify(out, data)['passed']
    comparison = compare_runs(out, baseline)
    assert comparison['ok'], comparison
    assert len((out / 'daily-run.jsonl').read_text().splitlines()) == 5


@pytest.mark.parametrize('change', ['strategy', 'output', 'database'])
def test_changed_input_or_committed_output_cannot_resume(workflow, monkeypatch, change):
    args, data, out = workflow
    interrupt(workflow, monkeypatch)
    if change == 'strategy':
        path = Path(args[args.index('--strategy') + 1])
        spec = json.loads(path.read_text()); spec['entry']['threshold'] = '-.5'
        path.write_text(json.dumps(spec))
    elif change == 'output':
        path = out / 'daily-run.jsonl'
        path.write_text(path.read_text().replace('10000', '10001', 1))
    else:
        pointer = json.loads((out / 'checkpoint.json').read_text())
        path = out / 'checkpoints' / pointer['generation'] / 'workspace.sqlite3'
        with path.open('ab') as stream:
            stream.write(b'corruption')
    before = (out / 'daily-run.jsonl').read_bytes()
    with pytest.raises(Exception):
        runner.main(args[2:] + ['--resume'])
    assert (out / 'daily-run.jsonl').read_bytes() == before
    assert not (out / 'run_manifest.json').exists()
