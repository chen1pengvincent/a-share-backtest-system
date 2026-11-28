"""Real signals and subprocesses: an HTTP-library mock cannot catch re-raise."""
import signal
import sys

import pytest

from scripts.check_service_lifecycle import run_case


@pytest.mark.parametrize('active', [False, True], ids=['idle', 'active'])
@pytest.mark.parametrize('sig', [signal.SIGTERM, signal.SIGINT], ids=['terminate', 'interrupt'])
def test_service_signal_cleans_worker_task_and_reopens_without_replay(tmp_path, sig, active):
    result = run_case([sys.executable, '-m', 'lqw'], tmp_path / 'service', sig, active)
    assert result['status'] == 'passed'
