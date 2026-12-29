"""
Hand freed heap back to the operating system after each frame.

A frame's temporaries are freed when it is done, but the C allocator keeps
the pages for reuse rather than returning them. The issue #191 memory
profile (2026-12-08, 3552 px frames on Linux) measured 170-250 MB of private
memory that was freed-but-kept while capturing; ``malloc_trim(0)`` from the
processing worker returned 190-430 MB per call at 4-10 ms (max 28 ms), with
the next frame's peak unchanged. Memory freed later by other threads waits
for the next frame's call.

On Linux that retention is what RSS and the resource monitor's private
figure (RssAnon) see. On macOS the call was measured on the Mac mini
(2026-12-08, scripts/dev/macos_heap_probe.py) and released 0 MB: what kept
freed frames in the footprint there is libmalloc's large-block cache, which
the app turns off at launch instead (macos_malloc_env.py). The call stays,
harmless, for small and medium blocks.

* Linux (glibc): ``malloc_trim(0)`` — releases the free top of every arena
  and madvises free pages inside them.
* macOS: ``malloc_zone_pressure_relief(NULL, 0)`` — every zone returns what
  it can, including libmalloc's cache of freed large blocks.
* Windows: nothing to do here. Large allocations are released by the heap
  as they are freed; the working-set trim (``working_set.py``) is the
  separate, cosmetic Task Manager step.

Never raises. The first failure (musl libc, an exotic platform) disables it
for the life of the process.
"""
import ctypes
import ctypes.util
import sys
import time

from .logger import app_logger

_release = None          # callable, or False once known to be unavailable


def _resolve():
    if sys.platform.startswith('linux'):
        libc = ctypes.CDLL(ctypes.util.find_library('c') or 'libc.so.6')
        trim = libc.malloc_trim             # AttributeError on non-glibc
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        return lambda: trim(0)
    if sys.platform == 'darwin':
        lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        relief = lib.malloc_zone_pressure_relief
        relief.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        relief.restype = ctypes.c_size_t
        return lambda: relief(None, 0)
    return None


def release_free_heap() -> bool:
    """Ask the C allocator to return freed memory to the OS.

    Returns True if a release call was made. Cheap (a few ms on a heap that
    has just freed a frame), so it is safe at capture cadence.
    """
    global _release
    if _release is False:
        return False
    try:
        if _release is None:
            _release = _resolve() or False
            if _release is False:
                return False
        started = time.perf_counter()
        _release()
        elapsed_ms = (time.perf_counter() - started) * 1000
        if elapsed_ms > 50:
            app_logger.debug(f"Heap release took {elapsed_ms:.0f} ms")
        return True
    except (OSError, AttributeError, ValueError) as e:
        _release = False
        app_logger.debug(f"Heap release unavailable: {e}")
        return False
