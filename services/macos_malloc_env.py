"""
Start the macOS app with libmalloc's large-block cache off.

libmalloc keeps freed large blocks (frame-sized numpy arrays, Pillow's image
blocks) in a cache for reuse and still counts them in the process footprint,
which is the "Memory" figure Activity Monitor shows. A frame's temporaries
therefore stayed on the books after the frame: on the Mac mini (issue #191,
2026-12-08) a capture run with every feature off sat at 1.1 GB after
stopping, against 320 MB idle, and ``malloc_zone_pressure_relief`` released
0 MB of it. ``scripts/dev/macos_heap_probe.py`` replayed the pattern with
nothing kept alive: 469 MB of footprint left by default, 21 MB with
``MallocLargeCache=0``; aggressive madvise and turning the medium zone off
changed nothing.

libmalloc reads its settings once, when the process starts, so the app
replaces itself (``execve``: same PID, nothing has run yet) with the setting
in its environment. Processes it starts (ffmpeg, the self-restart waiter and
the app it relaunches) inherit the setting and the mark, so a restart does not
exec again. Not under a debugger. ``PFR_MALLOC_LARGE_CACHE=1`` keeps the cache.
"""
from __future__ import annotations

import os
import sys
from typing import Callable, List, Mapping, Optional

SETTINGS = {'MallocLargeCache': '0'}
# Set on the exec'd process: never exec twice, whatever libmalloc made of it.
APPLIED_MARK = 'PFR_MALLOC_ENV_APPLIED'
KEEP_CACHE = 'PFR_MALLOC_LARGE_CACHE'


def needs_restart(environ: Mapping[str, str], platform: str = sys.platform) -> bool:
    if platform != 'darwin':
        return False
    if environ.get(APPLIED_MARK) or environ.get(KEEP_CACHE) == '1':
        return False
    return any(environ.get(k) != v for k, v in SETTINGS.items())


def restart_argv(argv: List[str], executable: str, frozen: bool,
                 orig_argv: Optional[List[str]] = None) -> List[str]:
    """The argv that starts this same command again.

    A source run repeats the interpreter's own command line (``sys.orig_argv``)
    so ``-X`` options and ``-m`` wrappers survive; only the interpreter path
    is made absolute."""
    if frozen:
        return [executable] + list(argv[1:])
    if orig_argv:
        return [executable] + list(orig_argv[1:])
    return [executable, os.path.abspath(argv[0])] + list(argv[1:])


def restart_env(environ: Mapping[str, str], frozen: bool) -> dict:
    env = dict(environ)
    env.update(SETTINGS)
    env[APPLIED_MARK] = '1'
    if frozen:
        # PyInstaller: start as a fresh instance, not as a child of this one.
        env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    return env


def apply_at_startup(execve: Callable = os.execve, environ: Optional[Mapping[str, str]] = None,
                     argv: Optional[List[str]] = None, platform: str = sys.platform) -> bool:
    """Exec this process again with ``SETTINGS`` when they are missing.

    Call first thing in ``main.py``, before Qt or numpy load. Returns False
    when nothing was needed or the exec failed (the app then runs as it is);
    on success it never returns.
    """
    environ = os.environ if environ is None else environ
    if not needs_restart(environ, platform):
        return False
    if sys.gettrace() is not None:
        # Under a debugger: an exec would drop the session without a word.
        return False
    frozen = bool(getattr(sys, 'frozen', False))
    orig_argv = getattr(sys, 'orig_argv', None) if argv is None else None
    argv = sys.argv if argv is None else argv
    if not argv or not argv[0]:
        return False
    try:
        execve(sys.executable, restart_argv(argv, sys.executable, frozen, orig_argv),
               restart_env(environ, frozen))
    except OSError:
        return False
    return True


def status_line(environ: Optional[Mapping[str, str]] = None, platform: str = sys.platform) -> Optional[str]:
    """One line for the startup log on macOS, else None."""
    if platform != 'darwin':
        return None
    environ = os.environ if environ is None else environ
    if all(environ.get(k) == v for k, v in SETTINGS.items()):
        return "macOS: large-block malloc cache off (MallocLargeCache=0), freed frames leave the footprint"
    return "macOS: large-block malloc cache on; freed frames stay in the footprint until reused"
