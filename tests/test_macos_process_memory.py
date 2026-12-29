"""macOS memory counters through Mach task_info.

The first macOS ``resources_sampled`` event (2026-12-06) carried CPU and
frame times but no memory figure: there was no counter source on a Mac.
"""
import ctypes
import sys

import pytest

from services import macos_process_memory as mpm
from services import performance

darwin_only = pytest.mark.skipif(sys.platform != 'darwin', reason="Mach task_info is macOS only")


def test_struct_matches_the_kernels_revision_1_layout():
    # <mach/task_info.h>: TASK_VM_INFO_REV1_COUNT is 38 natural_t, phys_footprint
    # at byte 144, resident_size_peak straight after resident_size. An invented
    # field here shifted every later read by 8 bytes (peak 0, footprint unread).
    assert mpm._TaskVmInfo.resident_size_peak.offset == 24
    assert mpm._TaskVmInfo.phys_footprint.offset == 144
    assert ctypes.sizeof(mpm._TaskVmInfo) == 152
    assert mpm._COUNT_REV1 == 38


def test_reads_nothing_off_macos(monkeypatch):
    monkeypatch.setattr(mpm.sys, 'platform', 'linux')
    assert mpm.read_task_vm_info() is None


def test_get_process_memory_asks_mach_on_macos(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_psutil(name, *args, **kwargs):
        if name == 'psutil':
            raise ImportError
        return real_import(name, *args, **kwargs)

    counters = {'working_set_mb': 300.0, 'peak_working_set_mb': 400.0,
                'private_mb': 250.0, 'page_faults': -1}
    monkeypatch.setattr(builtins, '__import__', no_psutil)
    monkeypatch.setattr(performance.sys, 'platform', 'darwin')
    monkeypatch.setattr(mpm, 'read_task_vm_info', lambda: counters)
    assert performance.get_process_memory() == counters


@darwin_only
def test_real_counters_on_macos():
    info = mpm.read_task_vm_info()
    assert info is not None
    assert set(info) == {'working_set_mb', 'peak_working_set_mb', 'private_mb', 'page_faults'}
    assert info['working_set_mb'] > 10
    assert info['peak_working_set_mb'] >= info['working_set_mb']
    assert info['private_mb'] > 10


@darwin_only
def test_footprint_follows_a_held_allocation():
    import mmap
    # A fresh anonymous mapping: malloc/numpy can be served from pages the
    # process already owns (a worker that ran the ML tests holds GBs of freed
    # heap), which leaves the footprint unchanged. The rise is also read back
    # as the fall on unmapping: other memory in a shared xdist worker can be
    # released while the mapping is filled (PR #202's macOS run read a 163 MB
    # drop across a held 200 MB), but rarely in the instant of the unmap.
    size = 200 * 1024 * 1024
    deltas = []
    for _ in range(3):
        before = mpm.read_task_vm_info()['private_mb']
        held = mmap.mmap(-1, size)
        for off in range(0, size, mmap.PAGESIZE):
            held[off] = 1
        during = mpm.read_task_vm_info()['private_mb']
        held.close()
        after = mpm.read_task_vm_info()['private_mb']
        deltas.append((during - before, during - after))
        if max(deltas[-1]) > 150:
            break
    assert max(max(d) for d in deltas) > 150, deltas
