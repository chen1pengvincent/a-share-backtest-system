"""Isolate existing rule tests from admission; never grants real qualification.

These tests exercise synthetic state, price-rule and address compilation. The
public admission boundary has separate tests and real worker acceptance runs.
"""
from unittest.mock import patch

from lqw import historical_data
from lqw.multiyear_inputs import check_bundle, compile_inputs


def compile_component_inputs(path):
    manifest=check_bundle(path)[0]
    with patch.object(historical_data,'LEGACY_MANIFESTS',historical_data.LEGACY_MANIFESTS | {manifest['id']}):
        return compile_inputs(path)
