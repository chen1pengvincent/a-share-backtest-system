"""Elapsed clock semantics must be explicit, including an honest fallback."""
import sys

from lqw import timing


def test_host_continuous_clock_moves_forward_and_has_explicit_semantics():
    before = timing.continuous_seconds()
    after = timing.continuous_seconds()
    assert after >= before > 0
    info = timing.clock_info()
    assert type(info["includes_suspend"]) is bool
    if sys.platform == "darwin":
        assert info == {"basis": "mach_continuous_time", "includes_suspend": True}


def test_unavailable_clock_does_not_claim_suspend_support(monkeypatch):
    monkeypatch.setattr(timing.sys, "platform", "unsupported-for-test")
    monkeypatch.delattr(timing.time, "CLOCK_BOOTTIME", raising=False)
    clock, basis, includes_suspend = timing._select_clock()
    assert clock is timing.time.monotonic
    assert basis == "time_monotonic_suspend_semantics_unverified"
    assert includes_suspend is False


def test_broken_mach_clock_uses_honest_fallback(monkeypatch):
    monkeypatch.setattr(timing.sys, "platform", "darwin")
    monkeypatch.setattr(timing.ctypes, "CDLL", lambda *_: object())
    monkeypatch.delattr(timing.time, "CLOCK_BOOTTIME", raising=False)
    _, basis, includes_suspend = timing._select_clock()
    assert basis == "time_monotonic_suspend_semantics_unverified"
    assert includes_suspend is False
