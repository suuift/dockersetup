"""Build-order step 3 of the apply design: current_state.snapshot() reads a deploy
folder (files only) and changes nothing. Unit tests on a tmp folder; no docker.
"""
import json
import os

import pytest

from src.modules.current_state import snapshot


@pytest.fixture(autouse=True)
def other_deploy_dir(tmp_path, monkeypatch):
    """The process points at a different folder: snapshot() must use the one it is given."""
    other = tmp_path / "somewhere-else"
    other.mkdir()
    monkeypatch.setenv("DEPLOY_DIR", str(other))


@pytest.fixture
def deploy(tmp_path):
    d = tmp_path / "deploy"
    (d / "stacks" / "media").mkdir(parents=True)
    (d / "stacks" / "maintenance").mkdir(parents=True)
    (d / "stacks" / ".removed" / "old-20261208").mkdir(parents=True)
    (d / "stacks" / ".hidden").mkdir(parents=True)
    (d / "stacks" / "empty-folder").mkdir(parents=True)
    (d / "appdata" / "sonarr").mkdir(parents=True)
    (d / ".metadata.json").write_text(json.dumps({
        "selected_services": ["sonarr", "radarr", "sonarr"], "template_hash": "ABC123",
        "generated_stacks": [{"Name": "media", "Apps": "sonarr, radarr"}], "seed_opt_in": False, "tier": "config",
        "env_vars": {"HTTP_PASSWORD": "form-copy-secret"}}), encoding="utf-8")
    (d / ".env").write_text("TZ=Europe/Berlin\nPUID=1000\nSONARR_PORT=8990\nHTTP_PASSWORD=pw-secret\n"
                            "MYSQL_ROOT_PASSWORD=db-secret\nSONARR_API_KEY=\n", encoding="utf-8")
    (d / "stacks" / "media" / "docker-compose.yml").write_text(
        "services:\n  sonarr:\n    image: x\n  radarr:\n    image: y\n", encoding="utf-8")
    (d / "stacks" / "maintenance" / "docker-compose.yml").write_text(
        "services:\n  watchtower:\n    image: z\n", encoding="utf-8")
    (d / "stacks" / ".removed" / "old-20261208" / "docker-compose.yml").write_text(
        "services:\n  gone:\n    image: q\n", encoding="utf-8")
    # a dot-folder is an archive, never a stack, even with a compose file straight inside it
    (d / "stacks" / ".hidden" / "docker-compose.yml").write_text(
        "services:\n  hidden:\n    image: q\n", encoding="utf-8")
    return d


def _tree(root):
    """(relative path, bytes, mtime) of everything under root, to prove nothing changed."""
    out = []
    for base, dirs, files in os.walk(root):
        dirs.sort()
        out.append((os.path.relpath(base, root), None, None))
        for name in sorted(files):
            p = os.path.join(base, name)
            with open(p, "rb") as f:
                out.append((os.path.relpath(p, root), f.read(), os.stat(p).st_mtime_ns))
    return out


def test_an_empty_folder_is_not_deployed(tmp_path):
    state = snapshot(str(tmp_path))
    assert not state.has_metadata and not state.deployed
    assert state.selected_services == [] and state.stacks == [] and state.env == {}
    assert state.problems == []
    assert state.templates_fingerprint  # templates are known even with nothing deployed


def test_reads_metadata_env_and_stacks(deploy):
    from src.apps.loader import get_templates_fingerprint
    state = snapshot(str(deploy))
    assert state.has_metadata and state.deployed
    assert state.selected_services == ["sonarr", "radarr"]  # order kept, duplicates dropped
    assert state.template_hash == "ABC123"
    assert state.generated_stacks == [{"Name": "media", "Apps": "sonarr, radarr"}]
    assert state.seed_opt_in is False and state.tier == "config"
    assert state.env == {"TZ": "Europe/Berlin", "PUID": "1000", "SONARR_PORT": "8990"}
    assert [(s.name, s.services) for s in state.stacks] == [("maintenance", ["watchtower"]),
                                                            ("media", ["radarr", "sonarr"])]
    assert state.templates_fingerprint == get_templates_fingerprint()
    assert state.problems == []


def test_secret_values_are_never_exposed(deploy):
    state = snapshot(str(deploy))
    assert state.secrets_set == ["HTTP_PASSWORD", "MYSQL_ROOT_PASSWORD"]  # blank SONARR_API_KEY is not "set"
    shown = repr(state) + repr(vars(state).get("env")) + json.dumps(state.generated_stacks)
    for secret in ("pw-secret", "db-secret", "form-copy-secret"):
        assert secret not in shown
        assert secret not in repr(sorted(state.env.values()))
    assert state.secret_matches("HTTP_PASSWORD", "pw-secret")
    assert not state.secret_matches("HTTP_PASSWORD", "other")
    assert not state.secret_matches("SONARR_API_KEY", "")
    assert not state.secret_matches("NOT_THERE", "x")


def test_snapshot_changes_nothing(deploy):
    before = _tree(deploy)
    snapshot(str(deploy))
    assert _tree(deploy) == before


def test_a_corrupt_metadata_file_is_reported_and_left_alone(deploy):
    (deploy / ".metadata.json").write_text("{not json", encoding="utf-8")
    before = _tree(deploy)
    state = snapshot(str(deploy))
    assert not state.has_metadata and state.selected_services == []
    assert any(".metadata.json could not be read" in p for p in state.problems)
    assert _tree(deploy) == before  # state.get_metadata() would have renamed it to .corrupt-<stamp>


def test_an_unreadable_compose_file_is_reported(deploy):
    (deploy / "stacks" / "media" / "docker-compose.yml").write_text("services: [unclosed\n", encoding="utf-8")
    state = snapshot(str(deploy))
    media = next(s for s in state.stacks if s.name == "media")
    assert media.error and media.services == []
    assert any("stacks/media/docker-compose.yml" in p for p in state.problems)
    assert [s.name for s in state.stacks] == ["maintenance", "media"]


def test_a_non_object_metadata_root_is_a_problem(deploy):
    (deploy / ".metadata.json").write_text("[1, 2]", encoding="utf-8")
    state = snapshot(str(deploy))
    assert not state.deployed and state.problems


def test_account_names_count_as_private(tmp_path):
    (tmp_path / ".env").write_text("OPENVPN_USER=acct\nVPN_USER=acct2\nHTTP_USERNAME=admin\nTZ=UTC\n", encoding="utf-8")
    state = snapshot(str(tmp_path))
    assert state.secrets_set == ["OPENVPN_USER", "VPN_USER"]
    assert state.env == {"HTTP_USERNAME": "admin", "TZ": "UTC"}


def test_a_metadata_that_cannot_be_read_sets_metadata_error(deploy):
    assert snapshot(str(deploy)).metadata_error is None
    (deploy / ".metadata.json").write_text("{nope", encoding="utf-8")
    assert snapshot(str(deploy)).metadata_error.startswith(".metadata.json could not be read")


def test_the_fingerprint_is_computed_for_the_given_folder_and_the_environment_is_restored(deploy, monkeypatch):
    seen = []
    monkeypatch.setattr("src.apps.loader.get_templates_fingerprint",
                        lambda: seen.append(os.environ["DEPLOY_DIR"]) or "FP")
    before = os.environ["DEPLOY_DIR"]
    assert snapshot(str(deploy)).templates_fingerprint == "FP"
    assert seen == [str(deploy).replace("\\", "/")]
    assert os.environ["DEPLOY_DIR"] == before
