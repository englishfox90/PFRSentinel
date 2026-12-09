"""
Windows: one BLAS thread, because the math libraries' per-thread buffers are
committed memory there.

numpy and scipy each bundle OpenBLAS, which commits a work buffer for every
thread it may start as soon as it loads, sized by the machine's core count.
On a 48-thread Windows PC (issue #191, 2026-12-08) importing numpy committed
748 MB and scipy.linalg 758 MB, never touched: private bytes (commit charge)
read ~1.8 GB at startup against a 377 MB working set, and that commit counts
against RAM + page file. With ``OPENBLAS_NUM_THREADS=1`` the same imports
committed 42 MB in all.

macOS and Linux reserve those buffers as address space that is never
touched, so they cost nothing there and are left alone. The app's BLAS work
is small (calibration least-squares fits, a few matrix products, about 12 %
slower on one thread in the calibration tests); the per-frame work is OpenCV
and ONNX Runtime, which keep their own thread pools. OpenBLAS reads the
variable once, when it loads, so it is set first thing in ``main.py``. A
value already in the environment wins.
"""
from __future__ import annotations

import os
import sys
from typing import MutableMapping, Optional

VARIABLE = 'OPENBLAS_NUM_THREADS'
DEFAULT = '1'


def limit_blas_threads(environ: Optional[MutableMapping[str, str]] = None,
                       platform: str = sys.platform) -> bool:
    """On Windows, set ``OPENBLAS_NUM_THREADS`` to 1 unless it is already set.

    Returns True if this call set it. Has no effect on a library already
    loaded, so call it before numpy is imported.
    """
    environ = os.environ if environ is None else environ
    if platform != 'win32' or environ.get(VARIABLE):
        return False
    environ[VARIABLE] = DEFAULT
    return True
