"""``blas_threads`` — on Windows the app starts with one OpenBLAS thread,
because numpy and scipy each commit a per-thread buffer on load (issue #191:
1,506 MB on a 48-thread PC, 42 MB with one thread)."""
import os
import subprocess
import sys
import textwrap

from services.blas_threads import VARIABLE, limit_blas_threads

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_windows_gets_one_thread():
    env = {}
    assert limit_blas_threads(env, platform='win32')
    assert env == {VARIABLE: '1'}


def test_a_value_already_set_wins():
    env = {VARIABLE: '8'}
    assert not limit_blas_threads(env, platform='win32')
    assert env[VARIABLE] == '8'


def test_macos_and_linux_are_left_alone():
    for platform in ('darwin', 'linux'):
        env = {}
        assert not limit_blas_threads(env, platform=platform)
        assert env == {}


def test_main_sets_it_before_numpy_loads(tmp_path):
    # Run main.py's top with `--help` under an import hook that records the
    # variable at the moment numpy is first imported. Pretends to be Windows
    # for the limiter only, so it runs on every CI runner.
    probe = tmp_path / 'probe.py'
    probe.write_text(textwrap.dedent(f"""
        import os, sys, runpy, importlib.abc
        seen = []
        class Watch(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path, target=None):
                if name == 'numpy' and not seen:
                    seen.append(os.environ.get({VARIABLE!r}))
                return None
        sys.meta_path.insert(0, Watch())
        sys.path.insert(0, {ROOT!r})
        import services.blas_threads as bt
        real = bt.limit_blas_threads
        bt.limit_blas_threads = lambda environ=None, platform=None: real(environ, 'win32')
        sys.argv = ['main.py', '--help']
        try:
            runpy.run_path(os.path.join({ROOT!r}, 'main.py'), run_name='__main__')
        except SystemExit:
            pass
        print('NUMPY_SAW', seen[0] if seen else 'never imported')
    """))
    env = {k: v for k, v in os.environ.items() if k != VARIABLE}
    env['QT_QPA_PLATFORM'] = 'offscreen'
    env['PFR_MALLOC_LARGE_CACHE'] = '1'      # no macOS re-exec inside the test
    out = subprocess.run([sys.executable, str(probe)], env=env, capture_output=True,
                         text=True, timeout=180)
    line = [x for x in out.stdout.splitlines() if x.startswith('NUMPY_SAW')]
    assert line == ['NUMPY_SAW 1'], (out.stdout[-2000:], out.stderr[-2000:])
