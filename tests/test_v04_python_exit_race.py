"""Reproduce a live guardian outlasting its exited evaluator on real macOS."""
import errno
import os
from pathlib import Path
import shutil
import signal
import threading
import time

import pytest

from lqw import v04_python as runner
from lqw.contracts import ResearchBlocked


def test_exited_executor_does_not_require_guardian_to_finish_within_100ms(monkeypatch, tmp_path):
    original_ready = runner._guarded_pid
    original_reader = runner._rss_reader
    missing = threading.Event()
    metadata = {}
    workers = []
    source_dir = Path(runner.__file__).parent
    helper = (source_dir / 'v04_python_child.py').read_text()
    anchor = '            if ended:\n                child = None\n'
    assert helper.count(anchor) == 1
    # Pause the trusted test guardian after it reaps the executor, when the
    # executor PID really has disappeared, but before the guardian exits.
    (tmp_path / 'v04_python_child.py').write_text(helper.replace(
        anchor, anchor + '                os.kill(os.getpid(), signal.SIGSTOP)\n'))
    shutil.copy2(source_dir / 'v04_python_wire.py', tmp_path / 'v04_python_wire.py')
    monkeypatch.setattr(runner, '__file__', str(tmp_path / 'v04_python.py'))

    def reader():
        read = original_reader()
        def wrapped(pid):
            try:
                return read(pid)
            except OSError as error:
                metadata['rss_errno'] = error.errno
                missing.set()
                raise
        return wrapped

    def ready(child, descriptor, deadline):
        pid = original_ready(child, descriptor, deadline)
        metadata.update(guardian=child.pid, executor=pid)
        def resume():
            missing.wait(3)
            time.sleep(.3)
            try:
                os.kill(child.pid, signal.SIGCONT)
            except ProcessLookupError:
                pass
        worker = threading.Thread(target=resume)
        workers.append(worker)
        worker.start()
        return pid

    monkeypatch.setattr(runner, '_rss_reader', reader)
    monkeypatch.setattr(runner, '_guarded_pid', ready)
    try:
        result = runner.run_python("def evaluate(c,p,s): return {'value': c['value']}", {'value': 7})
        assert result['output'] == {'value': 7}
        assert missing.is_set() and metadata['rss_errno'] == errno.ESRCH
    finally:
        if 'guardian' in metadata:
            try:
                os.kill(metadata['guardian'], signal.SIGCONT)
            except ProcessLookupError:
                pass
        for worker in workers:
            worker.join(4)
            assert not worker.is_alive()


@pytest.mark.parametrize('error_number', [errno.EIO, errno.ESRCH])
def test_missing_rss_while_executor_is_live_is_still_rejected(monkeypatch, error_number):
    original_reader = runner._rss_reader
    def reader():
        read = original_reader()
        def wrapped(pid):
            if pid != os.getpid():
                raise OSError(error_number, 'controlled live-process read failure')
            return read(pid)
        return wrapped
    monkeypatch.setattr(runner, '_rss_reader', reader)
    with pytest.raises(ResearchBlocked) as failure:
        runner.run_python("def evaluate(c,p,s): return {'ok': True}", {})
    assert failure.value.code == 'python_monitor_unavailable'
