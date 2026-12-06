"""
This process's memory counters on macOS, through Mach ``task_info``.

macOS has no ``/proc`` and the app does not bundle psutil, so before this
every memory counter read -1 on a Mac: the resource monitor's growth warning
could never fire there and PostHog's ``resources_sampled`` arrived with no
memory figures at all (first macOS sample, 2026-12-06).

``TASK_VM_INFO`` gives:

* ``phys_footprint`` — what Activity Monitor's "Memory" column shows: dirty
  private memory, compressed pages included. It is the closest match to
  Windows' private bytes, so it is reported as ``private_mb``.
* ``resident_size`` / ``resident_size_peak`` — RSS and its high-water mark,
  reported as the working set and its peak.

Pure ctypes against libSystem, no third-party package. Any failure returns
None, which the caller reads as "no counters on this platform".
"""
import ctypes
import sys
from typing import Optional

_MB = 1024 * 1024
_TASK_VM_INFO = 22
_KERN_SUCCESS = 0


class _TaskVmInfo(ctypes.Structure):
    """``task_vm_info_data_t`` up to ``phys_footprint`` (revision 1).

    The kernel fills as many fields as the count passed in asks for, so a
    shorter struct is safe on every macOS since 10.11."""
    _fields_ = [
        ("virtual_size", ctypes.c_uint64),
        ("region_count", ctypes.c_int32),
        ("page_size", ctypes.c_int32),
        ("resident_size", ctypes.c_uint64),
        ("resident_size_compressed", ctypes.c_uint64),
        ("resident_size_peak", ctypes.c_uint64),
        ("device", ctypes.c_uint64),
        ("device_peak", ctypes.c_uint64),
        ("internal", ctypes.c_uint64),
        ("internal_peak", ctypes.c_uint64),
        ("external", ctypes.c_uint64),
        ("external_peak", ctypes.c_uint64),
        ("reusable", ctypes.c_uint64),
        ("reusable_peak", ctypes.c_uint64),
        ("purgeable_volatile_pmap", ctypes.c_uint64),
        ("purgeable_volatile_resident", ctypes.c_uint64),
        ("purgeable_volatile_virtual", ctypes.c_uint64),
        ("compressed", ctypes.c_uint64),
        ("compressed_peak", ctypes.c_uint64),
        ("compressed_lifetime", ctypes.c_uint64),
        ("phys_footprint", ctypes.c_uint64),
    ]


_COUNT_REV1 = ctypes.sizeof(_TaskVmInfo) // 4   # counted in natural_t (4 bytes)
_libsystem = None


def _task_info_fn():
    global _libsystem
    if _libsystem is None:
        lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        lib.task_info.restype = ctypes.c_int
        lib.task_info.argtypes = [ctypes.c_uint32, ctypes.c_int,
                                  ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        _libsystem = lib
    return _libsystem


def read_task_vm_info() -> Optional[dict]:
    """Counters in the shape ``performance.get_process_memory`` returns, or None."""
    if sys.platform != 'darwin':
        return None
    try:
        lib = _task_info_fn()
        # mach_task_self() is a macro over this global in C.
        task = ctypes.c_uint32.in_dll(lib, 'mach_task_self_').value
        info = _TaskVmInfo()
        count = ctypes.c_uint32(_COUNT_REV1)
        if lib.task_info(task, _TASK_VM_INFO, ctypes.byref(info), ctypes.byref(count)) != _KERN_SUCCESS:
            return None
        if info.resident_size == 0:
            return None
        footprint = info.phys_footprint if count.value >= _COUNT_REV1 else 0
        return {
            'working_set_mb': info.resident_size / _MB,
            'peak_working_set_mb': info.resident_size_peak / _MB,
            # A kernel too old to fill phys_footprint leaves it 0; -1 means "unknown".
            'private_mb': footprint / _MB if footprint else -1.0,
            'page_faults': -1,
        }
    except (OSError, AttributeError, ValueError):
        return None
