"""fix/rerun-safety QC follow-up: .env values survive repeated read/write cycles.

read_env_file returns the real value (quotes removed, escapes undone), so the
GUI writer (format_env_line) and the CLI wizard re-quote it exactly once.
"""
import os
import shutil

import pytest

from src.gui import write_env_file
from src.modules.env_wizard import read_env_file

TRICKY = {
    "HTTP_PASSWORD": "pw #1",
    "MYSQL_ROOT_PASSWORD": ' lead',
    "MONGO_PASS": 'trail ',
    "KOPIA_PASSWORD": '"quoted" and ' + chr(92) + 'back',
    "CROWDSEC_API_KEY": "'single",
}


@pytest.fixture
def env_path(tmp_path):
    return str(tmp_path / ".env")


def test_read_env_file_unquotes_and_unescapes(env_path):
    bs = chr(92)
    lines = [
        'A="pw #1"',
        'B=" lead"',
        'C="say ' + bs + '"hi' + bs + '" ' + bs + bs + 'x"',  # say \"hi\" \\x
        "D='sq val'",
        "E=plain",
        "F=",
        'G="unterminated',
    ]
    with open(env_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    got = read_env_file(env_path)
    assert got["A"] == "pw #1"
    assert got["B"] == " lead"
    assert got["C"] == 'say "hi" ' + bs + 'x'
    assert got["D"] == "sq val"
    assert got["E"] == "plain"
    assert got["F"] == ""
    assert got["G"] == '"unterminated'


def test_gui_writer_round_trip_is_stable_over_three_runs(env_path):
    write_env_file(env_path, dict(TRICKY))
    first = open(env_path, encoding="utf-8").read().splitlines()
    assert read_env_file(env_path) == {**TRICKY}
    for _ in range(3):
        # the form did not carry the secrets -> they are carried over from the .env
        write_env_file(env_path, {"TZ": "UTC"})
        lines = open(env_path, encoding="utf-8").read().splitlines()
        assert [l for l in lines if not l.startswith("TZ=")] == first
        assert read_env_file(env_path) == {**TRICKY, "TZ": "UTC"}


def test_cli_wizard_rerun_keeps_quoted_values_stable(env_path, monkeypatch):
    """A .env written by the GUI, then re-written by the headless wizard three times."""
    from unittest.mock import patch
    from src.modules import env_wizard
    from src.utils.state import clear_metadata_cache, get_metadata, set_metadata

    deploy_dir = os.path.dirname(env_path)
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", deploy_dir)
    clear_metadata_cache()
    md = get_metadata()
    md["selected_services"] = ["sonarr", "crowdsec"]
    set_metadata(md)
    try:
        write_env_file(env_path, dict(TRICKY))
        seen = []
        for _ in range(3):
            with patch("src.modules.env_wizard.questionary"), \
                 patch("src.modules.env_wizard.safe_confirm", return_value=True):
                assert env_wizard.configure_environment() is True
            seen.append(read_env_file(env_path))
        for got in seen:
            for k, v in TRICKY.items():
                assert got[k] == v, k
        raw = open(env_path, encoding="utf-8").read()
        assert 'HTTP_PASSWORD="pw #1"\n' in raw
    finally:
        clear_metadata_cache()
