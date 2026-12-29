"""Directory Watch started the way the Start button starts it.

`_start_watch_mode` imported `ui.main_window.controllers.watch_controller`, a
package that does not exist, so Directory Watch could not start in the desktop
app. The other watch tests build `WatchControllerQt` themselves and never ran
that line, and a function-level import is only resolved when it executes.
"""
import ast
import time
from pathlib import Path

import pytest

QtCore = pytest.importorskip("PySide6.QtCore")
from PIL import Image
from PySide6.QtWidgets import QApplication

from services.config import Config
from ui.main_window.capture import _MainWindowCaptureMixin

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ('services', 'ui', 'ml')


class _CropController:
    def __init__(self):
        self.previews = []

    def on_preview_ready(self, frame, info):
        self.previews.append((frame, info))


class _WatchHost(_MainWindowCaptureMixin, QtCore.QObject):
    """The main window's real watch-mode methods without its widgets."""

    def __init__(self, config):
        QtCore.QObject.__init__(self)
        self.config = config
        self.weather_service = None
        self.watch_controller = None
        self.output_crop_controller = _CropController()
        self.frames = []

    def _on_image_processed(self, preview, output, metadata, path, dispatch):
        self.frames.append((output, path, QtCore.QThread.currentThread()))


@pytest.fixture
def watch_host(tmp_path):
    app = QApplication.instance() or QApplication([])
    incoming, output = tmp_path / 'incoming', tmp_path / 'output'
    incoming.mkdir()
    output.mkdir()
    config = Config(str(tmp_path / 'config.json'))
    config.set('capture_mode', 'watch')
    config.set('watch_directory', str(incoming))
    config.set('output_directory', str(output))
    config.set('ml_models', {**config.get('ml_models', {}), 'enabled': False})
    host = _WatchHost(config)
    yield host
    controller = host.watch_controller
    if controller is not None:
        handler = controller.watcher.handler if controller.watcher else None
        controller.stop_watching()
        if handler is not None:
            handler.shutdown()
        controller.deleteLater()
    host.deleteLater()
    app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
    app.processEvents()


def test_start_watch_mode_processes_a_dropped_file(watch_host):
    watch_host._start_watch_mode()
    assert watch_host.watch_controller.is_watching

    incoming = Path(watch_host.config.get('watch_directory'))
    Image.new('RGB', (160, 120), (40, 50, 60)).save(incoming / 'frame.png')

    deadline = time.monotonic() + 30
    while not watch_host.frames and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.02)

    assert watch_host.frames, "the dropped file never reached the main window"
    output, path, thread = watch_host.frames[0]
    assert output is not None
    assert Path(path).is_file()
    assert thread is watch_host.thread()
    assert watch_host.output_crop_controller.previews


def test_start_watch_mode_refuses_a_missing_directory(watch_host, tmp_path):
    watch_host.config.set('watch_directory', str(tmp_path / 'gone'))
    with pytest.raises(ValueError, match="Invalid watch directory"):
        watch_host._start_watch_mode()


def _module_exists(name):
    path = REPO_ROOT.joinpath(*name.split('.'))
    return path.with_suffix('.py').is_file() or path.is_dir()


def _internal_imports(source):
    package = source.relative_to(REPO_ROOT).parent.parts
    for node in ast.walk(ast.parse(source.read_text(encoding='utf-8-sig'))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level:
            base = package[:len(package) - node.level + 1]
            names = ['.'.join((*base, *filter(None, [node.module])))]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module]
        else:
            continue
        for name in names:
            if name.split('.')[0] in PACKAGES:
                yield node.lineno, name


def test_every_internal_import_names_a_module_that_exists():
    broken = [
        f"{source.relative_to(REPO_ROOT).as_posix()}:{line} {name}"
        for package in PACKAGES
        for source in sorted((REPO_ROOT / package).rglob('*.py'))
        for line, name in _internal_imports(source)
        if not _module_exists(name)
    ]
    assert broken == []
