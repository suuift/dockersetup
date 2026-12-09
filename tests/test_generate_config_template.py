"""D3 (feat/fewer-questions): `--generate-config` writes a commented template with
every supported key and the detected defaults, with or without a deployment.
No docker, no network.
"""
import os
import re
import sys

import pytest

import dockersetup
from src.modules import answer_file
from src.modules.answer_file import (
    AnswerFile, AnswerFileEnv, AnswerFileFlags, generate_sample_config, load_answer_file,
    recommended_services,
)

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def detected(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.delenv("DEPLOY_DIR", raising=False)
    from src.modules import env_wizard
    monkeypatch.setattr(env_wizard, "detect_timezone", lambda: "Pacific/Auckland")
    monkeypatch.setattr(env_wizard, "detect_puid_pgid", lambda *a, **k: ("4242", "4343"))


def _write(tmp_path, **kw):
    out = str(tmp_path / "answers.yml")
    generate_sample_config(out, **kw)
    return out, open(out, encoding="utf-8").read()


def _loadable(path, tmp_path, uncomment=False):
    text = open(path, encoding="utf-8").read()
    if uncomment:
        text = re.sub(r"^  # ([A-Z][A-Z0-9_]*: )", r"  \1", text, flags=re.M)
    text = re.sub(r"^deploy_dir: .*$", f"deploy_dir: {tmp_path.as_posix()}/deploy", text, flags=re.M)
    fixed = str(tmp_path / "fixed.yml")
    with open(fixed, "w", encoding="utf-8") as f:
        f.write(text)
    return load_answer_file(fixed)


def test_template_without_a_deployment_uses_the_recommended_preset_and_detected_values(tmp_path):
    path, text = _write(tmp_path)
    answer = _loadable(path, tmp_path)
    assert sorted(answer.selected_services) == sorted(recommended_services())
    assert answer.env.tz == "Pacific/Auckland"
    assert (answer.env.puid, answer.env.pgid) == ("4242", "4343")
    assert answer.env.http_password == "generate"
    assert answer.flags.seed_opt_in is True


def test_every_supported_key_is_present_and_explained(tmp_path):
    _, text = _write(tmp_path)
    keys = (set(AnswerFile.model_fields) | {f"  {k}" for k in AnswerFileEnv.model_fields}
            | {f"  {k}" for k in AnswerFileFlags.model_fields})
    for key in keys:
        assert re.search(rf"^{re.escape(key)}:", text, flags=re.M), f"missing key {key!r}"
    # every key line is preceded by a comment line explaining it
    lines = text.splitlines()
    for i, line in enumerate(lines):
        # pgid shares the comment above puid
        if re.match(r"^(deploy_dir|selected_services):|^  (tz|puid|datadrive|http_username|seed_opt_in|skip_sections):", line):
            j = i - 1
            while j >= 0 and lines[j] == "":
                j -= 1
            assert lines[j].lstrip().startswith("#"), f"unexplained: {line}"


def test_available_service_keys_are_listed(tmp_path):
    from src.apps.loader import load_apps
    _, text = _write(tmp_path)
    comment_block = "\n".join(l for l in text.splitlines() if l.startswith("#"))
    for key in load_apps():
        assert key in comment_block, f"service key {key!r} not listed"


def test_per_service_settings_are_listed_for_the_selected_services_and_secrets_stay_blank(tmp_path):
    from src.apps.loader import load_apps
    apps = load_apps()
    with_fields = [k for k, a in apps.items() if getattr(a, "config_model", None)]
    assert with_fields
    path, text = _write(tmp_path, metadata={"selected_services": with_fields})
    for key in with_fields:
        for field in apps[key].config_model.model_fields:
            assert re.search(rf"^  # {re.escape(field)}: ", text, flags=re.M), f"{key}.{field} missing"
    # secrets are never generated or copied
    assert "PLEX_CLAIM: \"\"" in text
    # uncommenting every optional line still yields a valid answer file
    answer = _loadable(path, tmp_path, uncomment=True)
    assert "PLEX_CLAIM" in (answer.env.model_extra or {})


def test_existing_deployment_values_are_kept_but_secrets_are_not_copied(tmp_path):
    env = {"TZ": "Asia/Tokyo", "PUID": "77", "DATADRIVE": "D:/My Media: films", "HTTP_USERNAME": "boss",
           "HTTP_PASSWORD": "hunter2-secret", "PLEX_CLAIM": "claim-secret"}
    path, text = _write(tmp_path, metadata={"selected_services": ["plex"]}, env_vars=env)
    assert "hunter2-secret" not in text and "claim-secret" not in text
    answer = _loadable(path, tmp_path)
    assert (answer.env.tz, answer.env.puid, answer.env.http_username) == ("Asia/Tokyo", "77", "boss")
    assert answer.env.datadrive == "D:/My Media: films"
    assert answer.env.http_password == "generate"


@pytest.mark.parametrize("value", ["plain", "D:/Media", "C:" + chr(92) + "media", "has: colon", "x #y", "yes", "123", "", " lead", "q\"uote"])
def test_yaml_scalar_loads_back_as_the_same_string(value):
    from ruamel.yaml import YAML
    doc = YAML(typ="safe").load("k: " + answer_file._yaml_scalar(value))
    assert doc["k"] == value


def test_cli_generate_config_works_without_any_deployment(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--generate-config", str(tmp_path / "out.yml")])
    assert dockersetup.run_generate_config(TEST_PROJECT_ROOT) == 0
    assert os.path.exists(tmp_path / "out.yml")
    assert not (tmp_path / ".metadata.json").exists()


def test_cli_generate_config_with_a_deploy_dir_that_does_not_exist_creates_nothing(tmp_path, monkeypatch):
    missing = tmp_path / "nothing-here"
    monkeypatch.setenv("DEPLOY_DIR", str(missing))
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--generate-config=" + str(tmp_path / "out.yml")])
    assert dockersetup.run_generate_config(TEST_PROJECT_ROOT) == 0
    assert not missing.exists()
    assert "Pacific/Auckland" in open(tmp_path / "out.yml", encoding="utf-8").read()


def test_cli_generate_config_reads_a_quoted_env_value_without_its_quotes(tmp_path, monkeypatch):
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / ".env").write_text('PUID="77"\nTZ=Asia/Tokyo # home\nHTTP_PASSWORD=topsecret\n', encoding="utf-8")
    monkeypatch.setenv("DEPLOY_DIR", str(deploy))
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--generate-config", str(tmp_path / "out.yml")])
    assert dockersetup.run_generate_config(TEST_PROJECT_ROOT) == 0
    text = (tmp_path / "out.yml").read_text(encoding="utf-8")
    assert "topsecret" not in text
    answer = _loadable(str(tmp_path / "out.yml"), tmp_path)
    assert (answer.env.puid, answer.env.tz) == ("77", "Asia/Tokyo")
