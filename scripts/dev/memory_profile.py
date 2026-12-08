"""Per-feature memory profile of the real app against an Alpaca camera.

Runs the real MainWindow offscreen, one fresh process per feature set, for N
frames each, and reports the process's private memory (Linux RssAnon, macOS
phys_footprint) at idle, while capturing, at the per-frame peak, and after the
allocator is asked to hand freed heap back (malloc_trim / malloc_zone_pressure_
relief) — the gap there is memory the allocator kept, not memory in use.

Never touches the real app-data folder: every run gets a temporary data root
($XDG_DATA_HOME on Linux, $HOME on macOS). Quit PFR Sentinel first if it is
capturing from the same camera — two clients on one camera skip frames.

    # synthetic camera (3552x3552 Bayer, 12-bit, like an ASI676MC):
    python scripts/dev/alpaca_camera_sim.py --port 11112 --width 3552 \\
        --height 3552 --sensor-type 2 --max-adu 4095 --scene sky --no-discovery
    python scripts/dev/memory_profile.py --host 127.0.0.1 --port 11112

    # your camera, starting from a copy of your own config, dropping one
    # enabled feature at a time:
    python scripts/dev/memory_profile.py --host 192.168.1.20 --port 7624 --mine

Not shipped and not imported by the app. Windows is not supported (it has no
per-run data root override that leaves the real one alone).
"""
import argparse
import ctypes
import gc
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LINUX = sys.platform.startswith('linux')
MAC = sys.platform == 'darwin'

FEATURES = {
    'stretch': {'auto_stretch': {'enabled': True}, 'sharpening': {'enabled': True}},
    'ml': {'ml_models': {'enabled': True}},
    'conditions': {'imaging_conditions': {'enabled': True}},
    'library': {'library': {'enabled': True}},
    'overlay': {'allsky_overlay': {'enabled': True}},
    'meteor': {'meteor': {'enabled': True}},
    'timelapse': {'timelapse': {'enabled': True, 'window_mode': 'always'}},
    'web': {'output': {'webserver_enabled': True}},
    'devmode': {'dev_mode': {'enabled': True}},
}
OFF = {
    'stretch': {'auto_stretch': {'enabled': False}, 'sharpening': {'enabled': False}},
    'ml': {'ml_models': {'enabled': False}},
    'conditions': {'imaging_conditions': {'enabled': False}},
    'library': {'library': {'enabled': False}},
    'overlay': {'allsky_overlay': {'enabled': False}},
    'meteor': {'meteor': {'enabled': False}},
    'timelapse': {'timelapse': {'enabled': False}},
    'web': {'output': {'webserver_enabled': False}},
    'devmode': {'dev_mode': {'enabled': False}},
}
# Things a profile run must never do with a copy of a real config.
SILENCE = {
    'analytics_enabled': False,
    'allsky': {'enabled': False},
    'discord': {'enabled': False, 'periodic_enabled': False},
    'hermes': {'enabled': False, 'periodic_enabled': False},
    'youtube': {'enabled': False},
    'ml_contribution': {'enabled': False},
    'cleanup_enabled': False,
    'ml_models': {'alpaca_safety_monitor': {'enabled': False},
                  'ascom_safety_file': {'enabled': False}},
}


def deep_merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            deep_merge(a[k], v)
        else:
            a[k] = json.loads(json.dumps(v))
    return a


# --------------------------------------------------------------------------- #
#  Memory counters                                                             #
# --------------------------------------------------------------------------- #

def memory():
    """{'private', 'rss', 'peak'} in MB for this process."""
    if LINUX:
        f = {}
        with open('/proc/self/status') as fh:
            for line in fh:
                k, _, v = line.partition(':')
                p = v.split()
                if len(p) == 2 and p[1] == 'kB':
                    f[k] = int(p[0]) / 1024
        return {'private': f['RssAnon'], 'rss': f['VmRSS'], 'peak': f['VmHWM']}
    from services.performance import get_process_memory
    m = get_process_memory() or {}
    return {'private': m.get('private_mb', -1), 'rss': m.get('working_set_mb', -1),
            'peak': m.get('peak_working_set_mb', -1)}


def reset_peak():
    """Linux only: restart VmHWM so each frame's peak is its own. macOS has no
    reset, so its per-frame peak is the run's high-water mark so far."""
    if LINUX:
        try:
            with open('/proc/self/clear_refs', 'w') as fh:
                fh.write('5')
        except OSError:
            pass


def release_free_heap():
    try:
        if LINUX:
            ctypes.CDLL('libc.so.6').malloc_trim(0)
        elif MAC:
            lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
            lib.malloc_zone_pressure_relief.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            lib.malloc_zone_pressure_relief(None, 0)
    except (OSError, AttributeError):
        pass


# --------------------------------------------------------------------------- #
#  Large-buffer inventory                                                      #
# --------------------------------------------------------------------------- #

def _holder(obj, skip):
    out = []
    for r in gc.get_referrers(obj):
        if id(r) in skip:
            continue
        if isinstance(r, dict):
            keys = [str(k) for k, v in r.items() if v is obj][:2]
            owner = next((type(o).__name__ for o in gc.get_referrers(r)
                          if getattr(o, '__dict__', None) is r), 'dict')
            out.append(f"{owner}[{','.join(keys)}]")
        elif isinstance(r, (list, tuple)):
            out.append(f"{type(r).__name__}[{','.join(type(x).__name__ for x in r[:5])}]")
        else:
            out.append(type(r).__name__)
        if len(out) >= 3:
            break
    return out


def inventory(min_mb=4.0):
    """Every live numpy array / PIL image / byte buffer of at least min_mb,
    with what refers to it. An empty holder list means only C code (Qt,
    a queued signal) holds it."""
    import numpy as np
    from PIL import Image
    gc.collect()
    objs = gc.get_objects()
    found = []
    for o in objs:
        try:
            if isinstance(o, np.ndarray) and o.base is None:
                mb, what = o.nbytes / 2**20, f'ndarray {o.dtype}{list(o.shape)}'
            elif isinstance(o, Image.Image) and getattr(o, 'im', None) is not None:
                bpp = {'I;16': 2, 'I': 4, 'F': 4}.get(o.mode, 1) * len(o.getbands())
                mb, what = o.width * o.height * bpp / 2**20, f'PIL {o.mode}{o.size}'
            elif isinstance(o, (bytes, bytearray)):
                mb, what = len(o) / 2**20, type(o).__name__
            elif isinstance(o, memoryview):
                mb, what = o.nbytes / 2**20, 'memoryview'
            else:
                continue
        except Exception:
            continue
        if mb >= min_mb:
            found.append((mb, what, o))
    skip = {id(objs), id(found)} | {id(t) for t in found}
    del objs
    rows = [{'mb': round(mb, 1), 'what': what, 'held_by': _holder(o, skip)}
            for mb, what, o in sorted(found, key=lambda t: -t[0])]
    return rows


# --------------------------------------------------------------------------- #
#  One run (child process)                                                     #
# --------------------------------------------------------------------------- #

def real_data_dir():
    if MAC:
        return os.path.expanduser('~/Library/Application Support/PFRSentinel')
    base = os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share')
    return os.path.join(base, 'PFRSentinel')


def build_config(args, overrides, outdir, app_dir, real):
    capture = {
        'capture_mode': 'camera', 'camera_source': 'alpaca',
        'alpaca_camera': {'host': args.host, 'port': args.port,
                          'device_number': args.device},
        'output_directory': outdir,
        'zwo_interval': float(args.interval),
        'scheduled_capture_mode': 'always', 'scheduled_capture_enabled': False,
        'output': {'webserver_port': 18080},
    }
    if args.mine:
        with open(os.path.join(real, 'config.json'), encoding='utf-8') as fh:
            cfg = json.load(fh)
        for name in ('allsky_calibration.json', 'allsky_obstruction.npz'):
            if os.path.exists(os.path.join(real, name)):
                shutil.copy2(os.path.join(real, name), app_dir)
        cfg.pop('alpaca_camera', None)
        if args.exposure_ms:
            for prof in cfg.get('camera_profiles', {}).values():
                if isinstance(prof, dict):
                    prof['exposure_ms'] = float(args.exposure_ms)
    else:
        exposure = float(args.exposure_ms or 2000)
        cfg = {
            'zwo_auto_exposure': False,
            'weather': {'latitude': str(args.lat), 'longitude': str(args.lon)},
            'camera_profiles': {f'alpaca:{args.host}:{args.port}:{args.device}':
                                {'exposure_ms': exposure, 'gain': 100}},
        }
        for off in OFF.values():
            deep_merge(cfg, off)
    deep_merge(cfg, capture)
    deep_merge(cfg, SILENCE)
    deep_merge(cfg, overrides)
    return cfg


def ensure_calibration(width):
    from services.app_config import get_calibration_path
    path = get_calibration_path()
    if os.path.exists(path):
        return
    from services.allsky.fisheye import FisheyeModel
    FisheyeModel(cx=width / 2, cy=width / 2, a1=width * 0.45 / 1.5708, rms_residual=1.5,
                 n_matches=400, n_images=30, calibrated_at='2026-12-08T00:00:00Z',
                 image_width=width, image_height=width, provenance='guided',
                 final_tol_px=4.0, chance_ratio=6.0).save(path)


def child(args):
    overrides = json.loads(args.overrides)
    root = tempfile.mkdtemp(prefix='pfrmem_')
    real = real_data_dir()
    if LINUX:
        os.environ['XDG_DATA_HOME'] = root
    elif MAC:
        os.environ['HOME'] = root
    else:
        sys.exit("Windows is not supported")
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    sys.path.insert(0, REPO)

    from services.utils_paths import get_app_data_dir
    app_dir = get_app_data_dir()
    if os.path.realpath(app_dir).startswith(os.path.realpath(real)):
        sys.exit(f"refusing: data root resolved to the real folder {app_dir}")
    outdir = os.path.join(root, 'out')
    os.makedirs(outdir, exist_ok=True)
    cfg = build_config(args, overrides, outdir, app_dir, real)
    with open(os.path.join(app_dir, 'config.json'), 'w', encoding='utf-8') as fh:
        json.dump(cfg, fh, indent=1)
    if cfg.get('allsky_overlay', {}).get('enabled'):
        ensure_calibration(args.width)

    marks = {'python': memory()}
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QApplication
    app = QApplication([sys.argv[0]])
    from services import gc_scheduler
    gc_scheduler.install()
    from ui.theme.styles import apply_theme
    apply_theme()
    marks['qt'] = memory()
    from ui.main_window import MainWindow
    win = MainWindow()
    win.show()

    def pump(seconds):
        end = time.time() + seconds
        while time.time() < end:
            app.processEvents(QEventLoop.AllEvents, 50)
            time.sleep(0.01)

    pump(5)
    gc.collect()
    marks['idle'] = memory()
    win.start_capture()
    t0, last, frames = time.time(), win.image_count, []
    reset_peak()
    deadline = time.time() + args.timeout
    while win.image_count < args.frames and time.time() < deadline:
        pump(0.2)
        if win.image_count != last:
            pump(0.8)
            m = memory()
            frames.append({'frame': win.image_count, 't': round(time.time() - t0, 1), **m})
            print(f"  frame {win.image_count}: private {m['private']:.0f} MB, "
                  f"peak {m['peak']:.0f} MB", flush=True)
            last = win.image_count
            reset_peak()
    pump(2)
    gc.collect()
    marks['capturing'] = memory()
    try:
        marks['gauges'] = win.resource_monitor.gauges() if win.resource_monitor else {}
    except Exception as e:  # noqa: BLE001 - report, never fail the run
        marks['gauges'] = {'error': str(e)}
    marks['inventory'] = inventory()
    release_free_heap()
    marks['capturing_released'] = memory()
    win.stop_capture()
    pump(3)
    gc.collect()
    release_free_heap()
    marks['stopped'] = memory()
    with open(args.out, 'w', encoding='utf-8') as fh:
        json.dump({'marks': marks, 'frames': frames, 'secs': round(time.time() - t0, 1)},
                  fh, indent=1, default=str)
    os._exit(0)


# --------------------------------------------------------------------------- #
#  Matrix (parent process)                                                     #
# --------------------------------------------------------------------------- #

def enabled_features(cfg):
    on = []
    for name, off in OFF.items():
        for section, values in off.items():
            if any(cfg.get(section, {}).get(k) for k in values):
                on.append(name)
                break
    return on


def plan(args):
    if not args.mine:
        runs = [('baseline', {})] + [(n, FEATURES[n]) for n in args.features]
        runs.append(('all', deep_merge({}, {k: v for n in args.features for k, v in FEATURES[n].items()})))
        return runs
    with open(os.path.join(real_data_dir(), 'config.json'), encoding='utf-8') as fh:
        mine = json.load(fh)
    runs = [('mine', {})]
    for name in enabled_features(mine):
        if name in args.features:
            runs.append((f'mine-no-{name}', OFF[name]))
    none = {}
    for off in OFF.values():
        deep_merge(none, off)
    runs.append(('mine-none', none))
    return runs


def summarise(results, reference):
    def steady(r):
        fr = r['frames'][2:] or r['frames']
        return statistics.median(f['private'] for f in fr) if fr else float('nan')

    def peak(r):
        return max((f['peak'] for f in r['frames']), default=float('nan'))

    ref = results.get(reference)
    print(f"\n{'run':22} {'frames':>6} {'idle':>6} {'steady':>7} {'peak':>6} "
          f"{'released':>8} {'stopped':>7} {'Δsteady':>8} {'Δreleased':>9}")
    for name, r in results.items():
        m = r['marks']
        d1 = steady(r) - steady(ref) if ref else 0
        d2 = m['capturing_released']['private'] - ref['marks']['capturing_released']['private'] if ref else 0
        print(f"{name:22} {len(r['frames']):6} {m['idle']['private']:6.0f} {steady(r):7.0f} "
              f"{peak(r):6.0f} {m['capturing_released']['private']:8.0f} "
              f"{m['stopped']['private']:7.0f} {d1:+8.0f} {d2:+9.0f}")
    print("\nMB, private memory (Linux RssAnon / macOS phys_footprint); peak is RSS"
          " (per frame on Linux, high-water mark on macOS);\n'released' = while"
          " capturing, after the allocator returned freed heap. Δ vs", reference)
    for name, r in results.items():
        inv = r['marks'].get('inventory') or []
        print(f"\n[{name}] gauges {r['marks'].get('gauges')}")
        for row in inv[:12]:
            print(f"   {row['mb']:7.1f} MB  {row['what']:28} {row['held_by']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=11112)
    ap.add_argument('--device', type=int, default=0)
    ap.add_argument('--frames', type=int, default=8)
    ap.add_argument('--interval', type=float, default=5.0, help='seconds between captures')
    ap.add_argument('--exposure-ms', type=float, default=None)
    ap.add_argument('--timeout', type=float, default=900.0, help='per run, seconds')
    ap.add_argument('--width', type=int, default=3552, help='for the synthetic calibration')
    ap.add_argument('--lat', type=float, default=-33.9)
    ap.add_argument('--lon', type=float, default=151.2)
    ap.add_argument('--mine', action='store_true',
                    help='start from a copy of your config; drop one enabled feature per run')
    ap.add_argument('--features', default=','.join(FEATURES),
                    help='subset, comma separated: ' + ','.join(FEATURES))
    ap.add_argument('--out-dir', default=None)
    ap.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--overrides', default='{}', help=argparse.SUPPRESS)
    ap.add_argument('--out', default=None, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.child:
        return child(args)
    if not (LINUX or MAC):
        sys.exit("Linux and macOS only")
    args.features = [f for f in args.features.split(',') if f in FEATURES]
    out_dir = args.out_dir or tempfile.mkdtemp(prefix='pfr_memory_profile_')
    os.makedirs(out_dir, exist_ok=True)
    results = {}
    for name, overrides in plan(args):
        out = os.path.join(out_dir, f'{name}.json')
        print(f"{name} ...", flush=True)
        cmd = [sys.executable, os.path.abspath(__file__), '--child', '--overrides', json.dumps(overrides),
               '--out', out] + [a for a in sys.argv[1:] if a != '--child']
        with open(os.path.join(out_dir, f'{name}.log'), 'w') as log:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=log, text=True,
                                  timeout=args.timeout + 120)
        print(''.join(line + '\n' for line in proc.stdout.splitlines() if line.startswith('  frame')), end='')
        if os.path.exists(out):
            with open(out, encoding='utf-8') as fh:
                results[name] = json.load(fh)
        else:
            print(f"  {name} failed, see {out_dir}/{name}.log")
    if results:
        summarise(results, 'mine' if args.mine else 'baseline')
    print(f"\nRaw results: {out_dir}")


if __name__ == '__main__':
    main()
