"""Unattended bootstrap: auto_install default (G1), resume after a reboot (G2),
Windows UAC self-elevation (G3) and continuing on Linux after `usermod -aG docker`
(G4). Everything system-facing (registry, ShellExecuteW, systemctl, sg, subprocess)
is mocked; nothing here may touch the real machine."""
import os
import sys
import pytest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_unattended import _write_config, TEST_DEPLOY_DIR


def _load(tmp_path, flags_yaml=""):
    from src.modules.answer_file import load_answer_file
    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
{flags_yaml}""")
    return load_answer_file(path)


def _apply(tmp_path, flags_yaml=""):
    from src.modules.answer_file import apply_answer_file
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    apply_answer_file(_load(tmp_path, flags_yaml))


# --- G1: auto_install defaults to true in answer-file mode ---------------------

def test_g1_auto_install_unset_defaults_to_true(tmp_path, monkeypatch):
    from src.modules import preflight
    monkeypatch.setenv("AUTO_INSTALL", "false")
    _apply(tmp_path)
    assert os.environ["AUTO_INSTALL"] == "true"
    assert preflight._should_auto_install() is True


def test_g1_flags_block_without_auto_install_defaults_to_true(tmp_path):
    _apply(tmp_path, "flags:\n  seed_opt_in: false\n")
    assert os.environ["AUTO_INSTALL"] == "true"


def test_g1_explicit_false_still_wins(tmp_path):
    from src.modules import preflight
    _apply(tmp_path, "flags:\n  auto_install: false\n")
    assert os.environ["AUTO_INSTALL"] == "false"
    assert preflight._should_auto_install() is False


def test_g1_explicit_true_still_true(tmp_path):
    _apply(tmp_path, "flags:\n  auto_install: true\n")
    assert os.environ["AUTO_INSTALL"] == "true"


def test_g1_unset_is_not_materialised_as_false_in_the_model(tmp_path):
    assert _load(tmp_path).flags.auto_install is None
    assert _load(tmp_path, "flags:\n  auto_install: false\n").flags.auto_install is False


def test_g1_generated_sample_config_does_not_opt_out(tmp_path):
    from src.modules.answer_file import generate_sample_config, load_answer_file
    out = generate_sample_config(str(tmp_path / "s.yml"), metadata={}, env_vars={})
    assert load_answer_file(out).flags.auto_install is not False


def test_g1_interactive_mode_is_unchanged(monkeypatch):
    from src.modules import preflight
    monkeypatch.delenv("AUTO_INSTALL", raising=False)
    assert preflight._should_auto_install() is False
