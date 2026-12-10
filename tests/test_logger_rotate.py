"""GUI startup keeps the previous setup.log as setup.old.log.

On Windows an open FileHandler locks setup.log against rename. The GUI used to call
set_log_path() (opens the handler) and only then rename, so the rename failed silently and the
next step truncated setup.log: the previous run's log was lost. configure_logging() also dropped
handlers without closing them, which kept the file locked.
"""
import os

import pytest

from src.utils import logger


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("SETUP_LOG_DIR", raising=False)
    monkeypatch.setattr(logger, "_gui_log_callback", None)
    return tmp_path


def _gui_startup(log_dir):
    """What DockerSetupGUI.__init__ does with the log."""
    logger.rotate_log(str(log_dir))
    logger.set_log_path(str(log_dir))


def test_startup_keeps_previous_log_as_old_log(log_dir):
    (log_dir / "setup.log").write_text("previous run\n", encoding="utf-8")

    _gui_startup(log_dir)
    logger.write_log("new run", level="INFO")

    assert _read(log_dir / "setup.old.log") == "previous run\n"
    text = _read(log_dir / "setup.log")
    assert "new run" in text and "previous run" not in text


def test_startup_replaces_an_older_old_log(log_dir):
    (log_dir / "setup.old.log").write_text("two runs ago\n", encoding="utf-8")
    (log_dir / "setup.log").write_text("previous run\n", encoding="utf-8")

    _gui_startup(log_dir)

    assert _read(log_dir / "setup.old.log") == "previous run\n"


def test_startup_with_empty_log_makes_no_old_log(log_dir):
    (log_dir / "setup.log").write_text("", encoding="utf-8")

    _gui_startup(log_dir)

    assert not (log_dir / "setup.old.log").exists()


def test_rotate_closes_a_handler_this_process_already_has_on_the_log(log_dir):
    logger.set_log_path(str(log_dir))  # e.g. an earlier write_log opened it
    logger.write_log("earlier line", level="INFO")

    _gui_startup(log_dir)

    assert "earlier line" in _read(log_dir / "setup.old.log")
    assert sum(isinstance(h, logger.logging.FileHandler) for h in logger._logger.handlers) == 1


def test_failed_rotation_does_not_lose_the_previous_log(log_dir, monkeypatch):
    (log_dir / "setup.log").write_text("previous run\n", encoding="utf-8")

    def locked(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "rename", locked)
    _gui_startup(log_dir)

    assert "previous run" in _read(log_dir / "setup.log")


def test_reconfigure_closes_the_handler_it_removes(log_dir):
    logger.set_log_path(str(log_dir))
    old = logger._file_handler

    logger.configure_logging()

    assert old is not logger._file_handler
    assert old.stream is None  # closed: setup.log is not kept locked by the dropped handler
