"""write_log(clear=True) must leave setup.log writable.

configure_logging() always attaches a GuiLogHandler (a no-op without a GUI callback), so
`_logger.handlers` is never empty after set_log_path()/set_gui_log_callback(). The clear path
used to drop the file handler and rely on "no handlers left" to rebuild it, so every line after
the clear (the whole install run) never reached setup.log.
"""
import os

from src.utils import logger


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def test_clear_with_gui_handler_keeps_writing_setup_log(tmp_path, monkeypatch):
    monkeypatch.delenv("SETUP_LOG_DIR", raising=False)
    monkeypatch.setattr(logger, "_gui_log_callback", None)
    seen = []
    logger.set_gui_log_callback(seen.append)
    logger.set_log_path(str(tmp_path))  # real call sequence: GUI handler attached, log dir chosen
    log_path = os.path.join(str(tmp_path), "setup.log")

    logger.write_log("before clear", level="INFO")
    assert "before clear" in _read(log_path)

    logger.write_log("Initializing install...", level="INFO", clear=True)
    logger.write_log("after clear", level="INFO")

    text = _read(log_path)
    assert "before clear" not in text  # clear still truncates
    assert "Initializing install..." in text
    assert "after clear" in text
    assert any("after clear" in m for m in seen)  # the GUI still gets the lines
    file_handlers = [h for h in logger._logger.handlers if h is logger._file_handler]
    assert len(file_handlers) == 1
    assert sum(isinstance(h, logger.GuiLogHandler) for h in logger._logger.handlers) == 1
