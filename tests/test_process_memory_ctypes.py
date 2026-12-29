"""The Windows memory readers must not define a ctypes type per call.

Up to Python 3.13 ``ctypes.POINTER()`` keeps every pointer type in the
module-level ``ctypes._pointer_type_cache``, so a Structure class defined
inside a function and passed to ``POINTER()`` lives for the whole process:
~8 KB a call. ``memory_timeline`` reads private memory every 50 ms during each
frame, which made that ~1 MB a frame on Windows dev builds of 3.8.1 (a rig
went from 840 MB to 3.4 GB in two nights). Python 3.14 caches the pointer
type on the class instead, so a memory measurement there would not catch a
regression; counting the classes does, on every version.
"""
import ctypes
import gc

import pytest

from services import performance, resource_telemetry


def _structures_named(name):
    return [c for c in ctypes.Structure.__subclasses__() if c.__name__ == name]


@pytest.mark.requires_windows
def test_win32_process_memory_defines_its_structure_once():
    assert performance._win32_process_memory() is not None
    before = len(_structures_named('PROCESS_MEMORY_COUNTERS'))
    gc.disable()           # a leaked class sits in a reference cycle: keep it countable
    try:
        for _ in range(200):
            info = performance._win32_process_memory()
        after = len(_structures_named('PROCESS_MEMORY_COUNTERS'))
    finally:
        gc.enable()
    assert after == before
    assert info['private_mb'] > 0


@pytest.mark.requires_windows
def test_win32_memory_api_is_built_once():
    assert performance._win32_memory_api() is performance._win32_memory_api()


def test_system_memory_is_read_once(monkeypatch):
    calls = []
    monkeypatch.setattr(resource_telemetry, '_system_ram_mb', None)
    monkeypatch.setattr(resource_telemetry, '_read_system_memory_mb',
                        lambda: calls.append(1) or 16384.0)
    assert resource_telemetry.system_memory_mb() == 16384.0
    assert resource_telemetry.system_memory_mb() == 16384.0
    assert len(calls) == 1
