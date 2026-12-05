"""Headless-GUI fixtures: one withdrawn Tk root per session and an isolated
deployment dir. Tests skip cleanly if Tk is unavailable (e.g. a display-less
CI box). No window is ever shown."""

import pytest


@pytest.fixture(scope="session")
def tk_root():
    try:
        import customtkinter as ctk
        root = ctk.CTk()
    except Exception as e:  # TclError / ImportError: no display or no ctk
        pytest.skip(f"Tk unavailable: {e}")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def isolated_deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    return tmp_path
