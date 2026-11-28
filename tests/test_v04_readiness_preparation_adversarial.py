"""Independent raw-response completeness check for the offline readiness bundle."""
from pathlib import Path
import hashlib
import json
import os

import pytest

from scripts import v04_readiness_prepare_daily as prepare
from lqw.contracts import ResearchBlocked
from lqw.store import canonical


def test_full_company_response_with_explicit_next_page_cannot_prove_no_event(monkeypatch):
    source = Path(os.environ.get('LQW_READINESS_TEST_SOURCE', '/tmp/lqw-v04-ui-smoke-20261023'))
    if not (source / 'workspace.sqlite3').is_file():
        if 'LQW_READINESS_TEST_SOURCE' in os.environ:
            pytest.fail('The explicitly selected retained readiness test source is unavailable')
        pytest.skip('The preserved real readiness seed is unavailable')
    read = prepare.checked_file
    receipt = json.loads(read(prepare.ROOT, prepare.DIVIDEND_RECEIPT))
    body = json.loads(read(prepare.ROOT, receipt['raw_path'], receipt['raw_sha256']))
    # Keep all 98 real observed rows and a self-consistent receipt. An explicit
    # continuation means these rows still cannot establish a complete inventory.
    body['data']['has_more'] = True
    raw = canonical(body).encode()
    receipt['raw_sha256'] = hashlib.sha256(raw).hexdigest()
    encoded = canonical(receipt).encode()

    def changed(root, relative, expected=None):
        if relative == prepare.DIVIDEND_RECEIPT:
            return encoded
        if relative == receipt['raw_path']:
            assert expected == receipt['raw_sha256']
            return raw
        return read(root, relative, expected)

    monkeypatch.setattr(prepare, 'checked_file', changed)
    with pytest.raises(ValueError, match="后续分页"):
        # This fixed Oct26-30 fixture must reach pagination validation on later dates.
        prepare.build_bundle(source, checked_at="2026-10-26T08:00:00+08:00")
