"""Does macOS give freed frame-sized memory back? (issue #191)

The Mac mini's memory profile kept ~1.4 GB of footprint after capture stopped,
with every feature off as well, and asking the allocator to release changed
nothing. This replays the pipeline's allocation pattern with nothing kept
alive, so whatever footprint is left afterwards is the allocator's, not the
app's:

* large   — whole-frame numpy arrays (76 / 50 / 38 MB at 3552 px)
* bands   — 4 MB row bands (the banded stretch / white balance / enhance)
* pil     — 3552 px PIL RGB images (Pillow's own block allocator)

after each phase it reads phys_footprint (Activity Monitor's "Memory"), then
calls malloc_zone_pressure_relief and reads it again. Each variant runs in a
fresh process with libmalloc settings from the environment:

    python scripts/dev/macos_heap_probe.py

Touches no files, no camera, no network. macOS only. Takes about a minute.
"""
import ctypes
import json
import os
import subprocess
import sys

VARIANTS = {
    'default': {},
    'aggressive-madvise': {'MallocAggressiveMadvise': '1'},
    'no-medium-zone': {'MallocMediumZone': '0'},
    'large-cache-off': {'MallocLargeCache': '0'},
}
ROUNDS = 6
SIZE = 3552


def footprint_mb():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from services.macos_process_memory import read_task_vm_info
    info = read_task_vm_info() or {}
    return round(info.get('phys_footprint', -1) / 2**20) if info.get('phys_footprint', -1) > 0 else None


def relieve():
    lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    fn = lib.malloc_zone_pressure_relief
    fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    fn.restype = ctypes.c_size_t
    return round(fn(None, 0) / 2**20)


def child():
    import numpy as np
    from PIL import Image
    rows = {}

    def mark(name):
        before = footprint_mb()
        released = relieve()
        rows[name] = {'kept': before, 'relief_released': released, 'after_relief': footprint_mb()}

    rows['start'] = {'kept': footprint_mb()}
    for _ in range(ROUNDS):
        a = np.ones((SIZE, SIZE, 3), np.uint16)
        b = np.ones((SIZE, SIZE), np.float32)
        c = np.ones((SIZE, SIZE, 3), np.uint8)
        del a, b, c
    mark('large')
    for _ in range(ROUNDS):
        bands = [np.ones((256, SIZE, 3), np.float32) for _ in range(SIZE // 256 + 1)]
        out = np.ones((SIZE, SIZE, 3), np.uint8)
        del bands, out
    mark('bands')
    for _ in range(ROUNDS):
        im = Image.new('RGB', (SIZE, SIZE), (10, 20, 30))
        im2 = im.convert('RGBA').convert('RGB')
        del im, im2
    mark('pil')
    print(json.dumps(rows))


def main():
    if sys.platform != 'darwin':
        sys.exit("macOS only")
    if '--child' in sys.argv:
        return child()
    print(f"{'variant':20} {'phase':6} {'kept':>6} {'relief':>7} {'after':>6}   (MB; start = after imports)")
    for name, env in VARIANTS.items():
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), '--child'],
                              env={**os.environ, **env}, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            print(f"{name:20} failed: {proc.stderr.strip()[-300:]}")
            continue
        rows = json.loads(proc.stdout.strip().splitlines()[-1])
        for phase, r in rows.items():
            print(f"{name:20} {phase:6} {r['kept']!s:>6} {r.get('relief_released', '')!s:>7} "
                  f"{r.get('after_relief', '')!s:>6}")
    print("\nkept: footprint with every array of the phase freed; relief: what "
          "malloc_zone_pressure_relief says it returned; after: footprint then.")


if __name__ == '__main__':
    main()
