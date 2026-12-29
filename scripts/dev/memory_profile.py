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

    # your own setup: a copy of your config (camera, its profile, interval,
    # every processing setting, calibration), dropping one enabled feature
    # per run. --host / --port / --interval override the saved ones.
    python scripts/dev/memory_profile.py --mine

With --mine the copy still differs from the real app in what SILENCE turns
off (weather fetches, Discord / Hermes / YouTube posts, ML contribution,
cleanup, analytics, the ASCOM safety outputs) and in where it writes.

On Windows each run's data root is a temporary %LOCALAPPDATA%, which
get_app_data_dir() reads before anything else; private memory there is the
process's private bytes, and the Windows heap has nothing to ask for back,
so "released" equals the plain sample.

    # long run, to see what each frame leaves behind:
    python scripts/dev/memory_profile.py --frames 200 --interval 1 --features ml

Not shipped and not imported by the app.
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
WIN = sys.platform == 'win32'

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
    'weather': {'enabled': False},          # never spend the user's API key
    'ml_models': {'alpaca_safety_monitor': {'enabled': False},
                  'ascom_safety_file': {'enabled': False}},
}


# Files the copied config refers to are copied up to this size each.
COPY_FILE_LIMIT = 64 * 1024 * 1024


def running_app():
    """Command line of a running PFR Sentinel (the app, or main.py from a
    source checkout), or None. A USB camera opens in one process only, so a
    profile run beside the app steals it, and the app loses its camera."""
    if WIN:
        ps = ("Get-CimInstance Win32_Process | ForEach-Object "
              "{ \"$($_.ProcessId) $($_.CommandLine)\" }")
        argv = ['powershell', '-NoProfile', '-Command', ps]
    else:
        argv = ['ps', '-axo', 'pid=,command=']
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    mine = {os.getpid(), os.getppid()}
    for line in out.splitlines():
        pid, _, command = line.strip().partition(' ')
        if not pid.isdigit() or int(pid) in mine or 'memory_profile.py' in command:
            continue
        frozen = ('PFR Sentinel.app/Contents/MacOS' in command
                  or command.split(' ')[0].endswith('/PFRSentinel')
                  or 'PFRSentinel.exe' in command)
        source = 'main.py' in command and 'PFRSentinel' in command
        if frozen or source:
            return command.strip()
    return None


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


class Sampler:
    """Private memory every ``interval`` seconds on its own thread: one
    sample at an arbitrary point in the frame cycle read anywhere from the
    trough to the peak (377-730 MB within one run)."""

    def __init__(self, interval=0.05):
        import threading
        self._values, self._stop = [], threading.Event()
        self._thread = threading.Thread(target=self._run, args=(interval,), daemon=True)
        self._thread.start()

    def _run(self, interval):
        while not self._stop.wait(interval):
            self._values.append(memory()['private'])

    def stop(self):
        self._stop.set()
        self._thread.join(2)
        v = sorted(self._values)
        if not v:
            return {}
        return {'n': len(v), 'mean': sum(v) / len(v), 'min': v[0],
                'p95': v[min(len(v) - 1, int(0.95 * len(v)))], 'max': v[-1]}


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
    """Live PIL images and memoryviews of at least min_mb, with what refers
    to them. numpy arrays, bytes and bytearrays are not gc-tracked, so the
    collector cannot list them: this is a partial census, never proof that
    nothing else is held. An empty holder list means only C code (Qt, a
    queued signal) holds the object."""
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
    if WIN:
        return os.path.join(os.environ['LOCALAPPDATA'], 'PFRSentinel')
    base = os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share')
    return os.path.join(base, 'PFRSentinel')


def build_config(args, overrides, outdir, app_dir, real):
    capture = {
        'capture_mode': 'camera',
        'output_directory': outdir,
        'scheduled_capture_mode': 'always', 'scheduled_capture_enabled': False,
        'output': {'webserver_port': 18080},
    }
    # --mine keeps the saved camera (source, address, learned UniqueID, so the
    # run uses the same camera profile) and capture interval unless told
    # otherwise; the synthetic run always talks to the simulator.
    camera = {k: v for k, v in (('host', args.host), ('port', args.port),
                                ('device_number', args.device)) if v is not None}
    if camera:
        capture['alpaca_camera'] = camera
    if not args.mine:
        capture['camera_source'] = 'alpaca'
    if args.interval is not None:
        capture['zwo_interval'] = float(args.interval)
    if args.mine:
        with open(os.path.join(real, 'config.json'), encoding='utf-8') as fh:
            cfg = json.load(fh)
        for name in ('allsky_calibration.json', 'allsky_obstruction.npz'):
            if os.path.exists(os.path.join(real, name)):
                shutil.copy2(os.path.join(real, name), app_dir)
        if camera and 'host' in camera and camera['host'] != cfg.get('alpaca_camera', {}).get('host'):
            # Another camera than the saved one: its UniqueID would fail the gate.
            cfg.pop('alpaca_camera', None)
        overlay = cfg.setdefault('allsky_overlay', {})
        cal = overlay.get('calibration_file') or ''
        if cal and os.path.isfile(cal):
            shutil.copy2(cal, os.path.join(app_dir, os.path.basename(cal)))
            overlay['calibration_file'] = os.path.join(app_dir, os.path.basename(cal))
        elif cal:
            overlay['calibration_file'] = ''
        # Every path into the real folder points at the copy instead: a
        # calibration refinement or a library write must never reach it.
        cfg = _repoint(cfg, real, app_dir)
        # Paths the user may have pointed anywhere: blank falls back to the
        # app-data default, which is now the temp root.
        cfg.setdefault('timelapse', {})['output_dir'] = ''
        cfg.setdefault('meteor', {}).update(log_file='', annotated_dir='')
        if args.exposure_ms:
            for prof in cfg.get('camera_profiles', {}).values():
                if isinstance(prof, dict):
                    prof['exposure_ms'] = float(args.exposure_ms)
    else:
        exposure = float(args.exposure_ms or 2000)
        cfg = {
            'zwo_auto_exposure': False,
            'weather': {'latitude': str(args.lat), 'longitude': str(args.lon)},
            'camera_profiles': {f'alpaca:{args.host}:{args.port}:{args.device or 0}':
                                {'exposure_ms': exposure, 'gain': 100}},
        }
        for off in OFF.values():
            deep_merge(cfg, off)
    deep_merge(cfg, capture)
    deep_merge(cfg, SILENCE)
    deep_merge(cfg, overrides)
    return cfg


def _repoint(value, real, copy):
    if isinstance(value, dict):
        return {k: _repoint(v, real, copy) for k, v in value.items()}
    if isinstance(value, list):
        return [_repoint(v, real, copy) for v in value]
    if isinstance(value, str) and value and os.path.isabs(value):
        try:
            if os.path.commonpath([os.path.realpath(value), os.path.realpath(real)]) == os.path.realpath(real):
                target = os.path.join(copy, os.path.relpath(os.path.realpath(value), os.path.realpath(real)))
                # A file the config points at (an overlay logo, a mask) comes
                # along, or the run skips that work; folders stay empty.
                if (os.path.isfile(value) and not os.path.exists(target)
                        and os.path.getsize(value) <= COPY_FILE_LIMIT):
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    shutil.copy2(value, target)
                return target
        except ValueError:
            pass
    return value


def ensure_calibration(cfg, width):
    """The overlay loads only ``allsky_overlay.calibration_file``: point it at
    the copied calibration, or a synthetic one when there is none."""
    from services.app_config import get_calibration_path
    overlay = cfg.setdefault('allsky_overlay', {})
    path = overlay.get('calibration_file') or get_calibration_path()
    overlay['calibration_file'] = path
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
        os.environ['LOCALAPPDATA'] = root
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    sys.path.insert(0, REPO)

    from services.utils_paths import get_app_data_dir
    app_dir = get_app_data_dir()
    if os.path.realpath(app_dir).startswith(os.path.realpath(real)):
        sys.exit(f"refusing: data root resolved to the real folder {app_dir}")
    outdir = os.path.join(root, 'out')
    os.makedirs(outdir, exist_ok=True)
    cfg = build_config(args, overrides, outdir, app_dir, real)
    if cfg.get('allsky_overlay', {}).get('enabled'):
        ensure_calibration(cfg, args.width)
    with open(os.path.join(app_dir, 'config.json'), 'w', encoding='utf-8') as fh:
        json.dump(cfg, fh, indent=1)
    # No update check: it reaches the network and is not what is measured.
    from services import update_checker
    update_checker.UpdateChecker.check_for_update = lambda *a, **k: None
    update_checker.UpdateChecker.start_delayed_check = lambda *a, **k: None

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
    sampler = Sampler()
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
    marks['capturing_samples'] = sampler.stop()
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
        samples = r['marks'].get('capturing_samples') or {}
        if samples:
            return samples['mean']
        fr = r['frames'][2:] or r['frames']
        return statistics.median(f['private'] for f in fr) if fr else float('nan')

    def p95(r):
        return (r['marks'].get('capturing_samples') or {}).get('p95', float('nan'))

    def peak(r):
        return max((f['peak'] for f in r['frames']), default=float('nan'))

    ref = results.get(reference)
    print(f"\n{'run':22} {'frames':>6} {'idle':>6} {'mean':>6} {'p95':>6} {'peak':>6} "
          f"{'released':>8} {'stopped':>7} {'Δmean':>6} {'Δreleased':>9}")
    for name, r in results.items():
        m = r['marks']
        d1 = steady(r) - steady(ref) if ref else 0
        d2 = m['capturing_released']['private'] - ref['marks']['capturing_released']['private'] if ref else 0
        print(f"{name:22} {len(r['frames']):6} {m['idle']['private']:6.0f} {steady(r):6.0f} "
              f"{p95(r):6.0f} {peak(r):6.0f} {m['capturing_released']['private']:8.0f} "
              f"{m['stopped']['private']:7.0f} {d1:+6.0f} {d2:+9.0f}")
    print("\nMB. mean / p95: private memory (Linux RssAnon / macOS phys_footprint)"
          " sampled every 50 ms while capturing.\npeak: RSS high-water mark, file"
          " pages included (per frame on Linux, whole run on macOS), so not"
          " comparable with private.\nreleased: one sample after the allocator"
          " returned freed heap; idle, stopped: one sample each.\nSingle-feature"
          " differences under ~50 MB are within run-to-run noise. Δ vs", reference)
    for name, r in results.items():
        inv = r['marks'].get('inventory') or []
        print(f"\n[{name}] gauges {r['marks'].get('gauges')}")
        for row in inv[:12]:
            print(f"   {row['mb']:7.1f} MB  {row['what']:28} {row['held_by']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--host', default=None, help='default: 127.0.0.1, or the saved camera with --mine')
    ap.add_argument('--port', type=int, default=None, help='default: 11112, or the saved camera with --mine')
    ap.add_argument('--device', type=int, default=None)
    ap.add_argument('--frames', type=int, default=8)
    ap.add_argument('--interval', type=float, default=None,
                    help='seconds between captures; default 5, or your own with --mine')
    ap.add_argument('--exposure-ms', type=float, default=None)
    ap.add_argument('--timeout', type=float, default=None,
                    help='per run, seconds; default fits --frames at the interval')
    ap.add_argument('--width', type=int, default=3552, help='for the synthetic calibration')
    ap.add_argument('--lat', type=float, default=-33.9)
    ap.add_argument('--lon', type=float, default=151.2)
    ap.add_argument('--mine', action='store_true',
                    help='start from a copy of your config; drop one enabled feature per run')
    ap.add_argument('--features', default=','.join(FEATURES),
                    help='subset, comma separated: ' + ','.join(FEATURES))
    ap.add_argument('--out-dir', default=None)
    ap.add_argument('--keep-malloc-cache', action='store_true',
                    help="macOS: keep libmalloc's large-block cache, as builds before issue #191's fix did")
    ap.add_argument('--allow-running', action='store_true',
                    help='run even though PFR Sentinel is open (not with the same camera)')
    ap.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--overrides', default='{}', help=argparse.SUPPRESS)
    ap.add_argument('--out', default=None, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if not args.mine:
        args.host = args.host or '127.0.0.1'
        args.port = args.port or 11112
        args.interval = 5.0 if args.interval is None else args.interval
    if args.timeout is None:
        interval = args.interval
        if interval is None:
            with open(os.path.join(real_data_dir(), 'config.json'), encoding='utf-8') as fh:
                interval = float(json.load(fh).get('zwo_interval', 5) or 5)
        args.timeout = max(900.0, 3 * args.frames * interval + 300)
    if args.child:
        return child(args)
    app = running_app()
    if app and not args.allow_running:
        sys.exit(f"PFR Sentinel is running ({app[:80]}). Quit it first: the profile run "
                 "would take its camera. --allow-running if it uses another camera.")
    args.features = [f for f in args.features.split(',') if f in FEATURES]
    out_dir = args.out_dir or tempfile.mkdtemp(prefix='pfr_memory_profile_')
    os.makedirs(out_dir, exist_ok=True)
    results = {}
    for name, overrides in plan(args):
        out = os.path.join(out_dir, f'{name}.json')
        print(f"{name} ...", flush=True)
        cmd = [sys.executable, os.path.abspath(__file__), '--child', '--overrides', json.dumps(overrides),
               '--out', out] + [a for a in sys.argv[1:] if a != '--child']
        env = dict(os.environ)
        if MAC and not args.keep_malloc_cache:
            # What the app runs with (services/macos_malloc_env.py).
            env.update(MallocLargeCache='0')
        if WIN:
            # What main.py sets before numpy loads (services/blas_threads.py).
            env.setdefault('OPENBLAS_NUM_THREADS', '1')
        with open(os.path.join(out_dir, f'{name}.log'), 'w') as log:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=log, text=True,
                                  timeout=args.timeout + 120, env=env)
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
