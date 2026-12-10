"""Build-order step 13: `--generate-config [path]` copies <deploy>/dockersetup.yml when the
deployment has one (its own record, without secrets), else it falls back to the sample generator."""
import os
import sys

import dockersetup
from tests.test_plan import deploy  # noqa: F401  (fixture: sonarr + radarr, a setup file, .env)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(monkeypatch, out, *extra):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--generate-config", str(out), *extra])
    return dockersetup.run_generate_config(PROJECT_ROOT)


def test_the_setup_file_is_copied_as_it_is(deploy, tmp_path, monkeypatch):  # noqa: F811
    out = tmp_path / "copy.yml"
    assert _run(monkeypatch, out) == 0
    assert out.read_bytes() == (deploy / "dockersetup.yml").read_bytes()
    text = out.read_text(encoding="utf-8")
    assert "pw-secret" not in text and "db-secret" not in text
    assert not text.startswith("# WARNING: This file can contain PLAINTEXT SECRETS")  # not the generator's sample


def test_a_deploy_dir_flag_picks_the_deployment(deploy, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("DEPLOY_DIR", raising=False)
    out = tmp_path / "copy.yml"
    assert _run(monkeypatch, out, "--deploy-dir", str(deploy)) == 0
    assert out.read_bytes() == (deploy / "dockersetup.yml").read_bytes()


def test_without_a_setup_file_the_sample_generator_runs(deploy, tmp_path, monkeypatch):  # noqa: F811
    (deploy / "dockersetup.yml").unlink()
    out = tmp_path / "sample.yml"
    assert _run(monkeypatch, out) == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# ") and "PLAINTEXT SECRETS" in text and "selected_services" in text


def test_generating_onto_the_setup_file_itself_leaves_it_alone(deploy, monkeypatch):  # noqa: F811
    before = (deploy / "dockersetup.yml").read_bytes()
    assert _run(monkeypatch, deploy / "dockersetup.yml") == 0
    assert (deploy / "dockersetup.yml").read_bytes() == before
