"""Elapsed time whose suspension semantics are explicit and inspectable."""
from __future__ import annotations

import ctypes
import sys
import time


def _select_clock():
    if sys.platform == "darwin":
        try:
            library = ctypes.CDLL(None)

            class Timebase(ctypes.Structure):
                _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]

            info = Timebase()
            library.mach_timebase_info.argtypes = [ctypes.POINTER(Timebase)]
            library.mach_timebase_info.restype = ctypes.c_int
            clock = library.mach_continuous_time
            clock.argtypes = []
            clock.restype = ctypes.c_uint64
            if library.mach_timebase_info(ctypes.byref(info)) != 0 or not info.numer or not info.denom:
                raise ValueError("Unavailable Mach timebase")
            ratio = info.numer / info.denom / 1_000_000_000
            return lambda: clock() * ratio, "mach_continuous_time", True
        except (AttributeError, OSError, ValueError):
            pass
    if hasattr(time, "CLOCK_BOOTTIME"):
        try:
            time.clock_gettime(time.CLOCK_BOOTTIME)
            return lambda: time.clock_gettime(time.CLOCK_BOOTTIME), "clock_gettime_CLOCK_BOOTTIME", True
        except OSError:
            pass
    return time.monotonic, "time_monotonic_suspend_semantics_unverified", False


_CLOCK, _BASIS, _INCLUDES_SUSPEND = _select_clock()


def continuous_seconds():
    return _CLOCK()


def clock_info():
    return {"basis": _BASIS, "includes_suspend": _INCLUDES_SUSPEND}
