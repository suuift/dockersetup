"""Watchtower must only ever update the containers dockersetup generated, never
the user's other containers on the same Docker host. It runs with
WATCHTOWER_LABEL_ENABLE=true, which (nickfedor/watchtower docs,
configuration/container-selection "Enable Label Filter") restricts monitoring
to containers whose `com.centurylinklabs.watchtower.enable` label is `true`;
containers with `false` stay excluded (the disabled-label check runs first in
the documented selection order). So every generated service carries the label:
`true`, or `false` where the service opted out."""

import os
import shutil

import pytest
from ruamel.yaml import YAML

from src.apps.loader import load_apps
from src.apps.watchtower import WatchtowerApp
from src.modules.compose_build import COMPOSE_HEADER, add_watchtower_enable_labels, indent_service_block

LABEL = "com.centurylinklabs.watchtower.enable"
TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_watchtower_scope")


def _parse(template: str) -> dict:
    document = COMPOSE_HEADER + "\n" + indent_service_block(template)
    return YAML(typ="safe").load(document)["services"]


def _label_values(service: dict) -> list[str]:
    labels = service.get("labels") or []
    if isinstance(labels, dict):
        return [str(v).lower() for k, v in labels.items() if k == LABEL]
    return [str(item).split("=", 1)[1] for item in labels if str(item).startswith(LABEL + "=")]


def test_watchtower_only_monitors_labelled_containers():
    environment = _parse(WatchtowerApp().get_compose_template())["watchtower"]["environment"]
    assert str(environment["WATCHTOWER_LABEL_ENABLE"]).lower() == "true"


def test_label_is_added_to_every_service_of_a_multi_service_template():
    template = (
        "  one:\n    image: a\n    container_name: one\n"
        "  two:\n    image: b\n    container_name: two\n    ports:\n      - 1:1\n"
    )
    services = _parse(add_watchtower_enable_labels(template))
    assert _label_values(services["one"]) == ["true"]
    assert _label_values(services["two"]) == ["true"]
    assert services["two"]["ports"] == ["1:1"]


def test_an_existing_opt_out_is_left_alone():
    template = (
        "  one:\n    image: a\n    labels:\n      - com.centurylinklabs.watchtower.enable=false\n"
        "  two:\n    image: b\n    labels:\n      - other=1\n"
    )
    services = _parse(add_watchtower_enable_labels(template))
    assert _label_values(services["one"]) == ["false"]
    assert sorted(services["two"]["labels"]) == sorted(["other=1", f"{LABEL}=true"])


def test_mapping_style_labels_are_extended_not_duplicated():
    template = "  two:\n    image: b\n    labels:\n      other: x\n"
    services = _parse(add_watchtower_enable_labels(template))
    assert _label_values(services["two"]) == ["true"]
    assert services["two"]["labels"]["other"] == "x"


def test_a_comment_mentioning_the_label_does_not_count_as_the_label():
    template = (
        "  one:\n    image: a\n"
        "    # opt out with com.centurylinklabs.watchtower.enable=false\n"
    )
    services = _parse(add_watchtower_enable_labels(template))
    assert _label_values(services["one"]) == ["true"]


def test_adding_the_label_twice_changes_nothing():
    template = "  one:\n    image: a\n"
    once = add_watchtower_enable_labels(template)
    assert add_watchtower_enable_labels(once) == once


@pytest.fixture
def sandbox(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    yield
    shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)


def test_every_generated_service_carries_the_label(sandbox):
    from src.modules import compose_build
    from src.utils.state import save_env_vars, set_metadata

    keys = sorted(k for k, app in load_apps().items() if app.get_compose_template().strip())
    set_metadata({"selected_services": keys, "tier": "1"})
    save_env_vars({"PUID": "1000", "PGID": "1000", "TZ": "UTC"},
                  file_path=os.path.join(TEST_DEPLOY_DIR, ".env"))
    assert compose_build.build_compose_stacks() is True

    seen = 0
    unlabelled = []
    stacks = os.path.join(TEST_DEPLOY_DIR, "stacks")
    for stack in os.listdir(stacks):
        with open(os.path.join(stacks, stack, "docker-compose.yml"), encoding="utf-8") as handle:
            services = YAML(typ="safe").load(handle.read())["services"]
        for name, service in services.items():
            seen += 1
            values = _label_values(service)
            if len(values) != 1 or values[0] not in ("true", "false"):
                unlabelled.append(f"{stack}/{name}: {values}")
    assert seen > 50
    assert not unlabelled, unlabelled
