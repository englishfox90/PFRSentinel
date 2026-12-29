"""The test suite never writes the developer's real log file.

``tests/conftest.py`` sets ``PFRSENTINEL_LOG_DIR`` before ``services`` is
imported and then moves ``app_logger`` into pytest's temp root. Before that,
a local ``pytest`` run appended mocked lines ("Discord alert sent: PFR
Sentinel Started", disallowed Host 'evil.example', pytest-of-... calibration
paths) to ``<app-data>/logs/sentinel.log``, and the Logs page's diagnostics
ZIP shipped them.
"""
import logging
import os
from pathlib import Path

from services import utils_paths
from services.app_config import APP_NAME, LOG_FILE
from services.logger import AppLogger, app_logger


def _is_under(path, root):
    path, root = Path(path).resolve(), Path(root).resolve()
    return path == root or root in path.parents


def test_app_logger_file_is_under_pytest_temp_root(tmp_path_factory):
    root = tmp_path_factory.getbasetemp()
    handlers = [h for h in logging.getLogger(APP_NAME).handlers
                if isinstance(h, logging.FileHandler)]

    assert handlers, "app_logger has no file handler"
    for handler in handlers:
        assert _is_under(handler.baseFilename, root), handler.baseFilename
    assert _is_under(app_logger.get_log_location(), root)
    assert Path(app_logger.get_log_location()).name == LOG_FILE


def test_app_logger_file_is_not_the_default_log_dir(tmp_path_factory, monkeypatch):
    monkeypatch.delenv(utils_paths.LOG_DIR_ENV, raising=False)
    real_log = Path(utils_paths.get_app_data_dir()) / "logs" / LOG_FILE

    assert Path(app_logger.get_log_location()).resolve() != real_log.resolve()


def test_a_logged_line_lands_in_the_temp_file(tmp_path_factory):
    app_logger.info("isolation probe line")
    for handler in logging.getLogger(APP_NAME).handlers:
        handler.flush()

    text = Path(app_logger.get_log_location()).read_text(encoding="utf-8")
    assert "isolation probe line" in text


def test_override_moves_only_the_log_dir(tmp_path, monkeypatch):
    target = tmp_path / "elsewhere" / "logs"
    monkeypatch.setenv(utils_paths.LOG_DIR_ENV, str(target))

    assert utils_paths.get_log_dir() == str(target)
    assert target.is_dir()
    assert not _is_under(utils_paths.get_app_data_dir(), tmp_path)


def test_unset_override_is_the_app_data_logs_dir(tmp_path, monkeypatch):
    monkeypatch.delenv(utils_paths.LOG_DIR_ENV, raising=False)
    monkeypatch.setattr(utils_paths, "get_app_data_dir", lambda: str(tmp_path))

    assert utils_paths.get_log_dir() == os.path.join(str(tmp_path), "logs")


def test_use_log_directory_reopens_the_file_there(tmp_path, request):
    name = "TestLoggerUseLogDirectory"
    inst = AppLogger.__new__(AppLogger)
    inst.file_logger = logging.getLogger(name)
    inst.file_handler = None

    first, second = tmp_path / "a", tmp_path / "b"

    real_setup = AppLogger._setup_file_logging

    def _setup_on_private_logger(self):
        # The real method binds to the APP_NAME logger; keep this test off
        # the singleton's handler by running it against a private name.
        import services.logger as logger_module
        original = logger_module.APP_NAME
        logger_module.APP_NAME = name
        try:
            real_setup(self)
        finally:
            logger_module.APP_NAME = original

    inst._setup_file_logging = _setup_on_private_logger.__get__(inst)

    def _cleanup():
        for h in list(inst.file_logger.handlers):
            inst.file_logger.removeHandler(h)
            h.close()
    request.addfinalizer(_cleanup)

    inst.use_log_directory(first)
    inst.file_logger.info("one")
    inst.use_log_directory(second)
    inst.file_logger.info("two")
    inst.file_handler.flush()

    assert inst.log_dir == second
    assert len(inst.file_logger.handlers) == 1
    assert "one" in (first / LOG_FILE).read_text(encoding="utf-8")
    assert "two" not in (first / LOG_FILE).read_text(encoding="utf-8")
    assert "two" in (second / LOG_FILE).read_text(encoding="utf-8")
