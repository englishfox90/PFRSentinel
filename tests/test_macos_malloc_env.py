"""``macos_malloc_env`` — the macOS app starts with libmalloc's large-block
cache off (issue #191: freed frames stayed in the footprint, 469 MB vs 21 MB
in macos_heap_probe), by replacing itself once at startup."""
import os
import subprocess
import sys
import textwrap

import pytest

from services import macos_malloc_env as m


def test_only_macos_without_the_setting_restarts():
    assert m.needs_restart({}, 'darwin')
    assert not m.needs_restart({}, 'linux')
    assert not m.needs_restart({}, 'win32')
    assert not m.needs_restart({'MallocLargeCache': '0'}, 'darwin')
    assert m.needs_restart({'MallocLargeCache': '1'}, 'darwin')


def test_never_twice_and_the_opt_out_is_honoured():
    assert not m.needs_restart({m.APPLIED_MARK: '1'}, 'darwin')
    assert not m.needs_restart({m.KEEP_CACHE: '1'}, 'darwin')


def test_argv_starts_the_same_command():
    assert m.restart_argv(['/A.app/Contents/MacOS/PFRSentinel', '--tray'], '/A.app/Contents/MacOS/PFRSentinel',
                          frozen=True) == ['/A.app/Contents/MacOS/PFRSentinel', '--tray']
    got = m.restart_argv(['main.py', '--auto-start'], '/venv/bin/python', frozen=False)
    assert got[0] == '/venv/bin/python' and got[1] == os.path.abspath('main.py') and got[2:] == ['--auto-start']


def test_env_carries_the_setting_and_the_mark():
    env = m.restart_env({'PATH': '/bin'}, frozen=False)
    assert env['MallocLargeCache'] == '0' and env[m.APPLIED_MARK] == '1' and env['PATH'] == '/bin'
    assert 'PYINSTALLER_RESET_ENVIRONMENT' not in env
    assert m.restart_env({}, frozen=True)['PYINSTALLER_RESET_ENVIRONMENT'] == '1'


@pytest.fixture(autouse=True)
def _no_debugger(monkeypatch):
    # apply_at_startup stands down under a trace function (a debugger, or a
    # coverage run); these tests are about everything else.
    monkeypatch.setattr(m.sys, 'gettrace', lambda: None)


def test_source_run_keeps_interpreter_options_and_wrappers():
    orig = ['python3', '-X', 'dev', '-m', 'cProfile', 'main.py', '--tray']
    got = m.restart_argv(['main.py', '--tray'], '/venv/bin/python', frozen=False, orig_argv=orig)
    assert got == ['/venv/bin/python', '-X', 'dev', '-m', 'cProfile', 'main.py', '--tray']


def test_never_under_a_debugger(monkeypatch):
    monkeypatch.setattr(m.sys, 'gettrace', lambda: (lambda *a: None))

    def never(*_):
        raise AssertionError('exec')
    assert not m.apply_at_startup(never, environ={}, argv=['main.py'], platform='darwin')


def test_apply_execs_once_with_the_setting():
    calls = []
    assert m.apply_at_startup(lambda exe, argv, env: calls.append((exe, argv, env)),
                              environ={'HOME': '/h'}, argv=['main.py', '--tray'], platform='darwin')
    exe, argv, env = calls[0]
    assert exe == sys.executable and argv[-1] == '--tray' and env['MallocLargeCache'] == '0'


@pytest.mark.parametrize('environ,platform', [({}, 'linux'), ({'MallocLargeCache': '0'}, 'darwin'),
                                              ({m.APPLIED_MARK: '1'}, 'darwin')])
def test_apply_leaves_the_process_alone(environ, platform):
    def never(*_):
        raise AssertionError('exec')
    assert not m.apply_at_startup(never, environ=environ, argv=['main.py'], platform=platform)


def test_a_failed_exec_lets_the_app_run():
    def refuse(*_):
        raise OSError('denied')
    assert not m.apply_at_startup(refuse, environ={}, argv=['main.py'], platform='darwin')


def test_status_line_only_on_macos():
    assert m.status_line({}, 'linux') is None
    assert 'off' in m.status_line({'MallocLargeCache': '0'}, 'darwin')
    assert 'on' in m.status_line({}, 'darwin')


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows execve spawns a child and does not quote arguments')
def test_real_exec_restarts_the_script_once(tmp_path):
    # platform='darwin' so the exec runs on every CI runner; elsewhere the
    # variable is simply ignored by the C library.
    script = tmp_path / 'probe.py'
    script.write_text(textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, {os.getcwd()!r})
        from services.macos_malloc_env import apply_at_startup
        apply_at_startup(platform='darwin')
        print(os.environ.get('MallocLargeCache'), os.environ.get('{m.APPLIED_MARK}'), sys.argv[1:])
    """))
    env = {k: v for k, v in os.environ.items() if k not in ('MallocLargeCache', m.APPLIED_MARK)}
    out = subprocess.run([sys.executable, str(script), '--tray'], env=env, capture_output=True,
                         text=True, timeout=60)
    assert out.stdout.strip() == "0 1 ['--tray']", out.stderr
