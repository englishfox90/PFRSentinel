"""macOS memory counters through Mach task_info.

The first macOS ``resources_sampled`` event (2026-12-06) carried CPU and
frame times but no memory figure: there was no counter source on a Mac.
"""
import ctypes
import os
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
    # Measured in a fresh process: in a long-lived xdist worker, heap freed by
    # earlier tests is returned to the OS mid-measurement and the footprint can
    # fall by more than the allocation adds.
    import subprocess
    import sys
    code = (
        "import mmap\n"
        "from services import macos_process_memory as mpm\n"
        "before = mpm.read_task_vm_info()['private_mb']\n"
        "size = 200 * 1024 * 1024\n"
        "held = mmap.mmap(-1, size)\n"
        "for off in range(0, size, mmap.PAGESIZE):\n"
        "    held[off] = 1\n"
        "during = mpm.read_task_vm_info()['private_mb']\n"
        "print(during - before)\n"
    )
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = subprocess.run([sys.executable, '-c', code], cwd=root,
                         env={**os.environ, 'PYTHONPATH': root},
                         capture_output=True, text=True, timeout=120, check=True)
    assert float(out.stdout.strip().splitlines()[-1]) > 150
