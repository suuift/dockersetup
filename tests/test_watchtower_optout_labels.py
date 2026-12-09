"""Watchtower updates every container by default, so the ones that must not be
updated blindly opt out with the label the nickfedor/watchtower docs describe
(docs/getting-started/container-selection, "Enable/Disable Labels"):
`com.centurylinklabs.watchtower.enable=false`, set on the container to exclude.

Opted out:
- databases: postgres, mariadb, mysql, mongo, redis (and valkey). A major
  upgrade needs a manual step (linuxserver/mariadb asks you to stop dependents
  and run mariadb-upgrade; PostgreSQL needs pg_upgrade; mongo:latest moves major).
- nextcloud:latest: the image documents that only one major version can be
  upgraded at a time, and :latest can jump several.
- immich-server:release: the Immich docs say to read the release notes for
  breaking changes before every upgrade.
"""

import re

from ruamel.yaml import YAML

from src.apps.loader import load_apps
from src.modules.compose_build import COMPOSE_HEADER, indent_service_block

OPT_OUT = "com.centurylinklabs.watchtower.enable=false"
DATABASE_IMAGE = re.compile(
    r"^(?:[\w.\-]+(?::\d+)?/)*(?:postgres|mariadb|mysql|mongo|redis|valkey)(?::|$)", re.IGNORECASE
)
NEEDS_MANUAL_UPGRADE = {"nextcloud": "nextcloud:latest", "immich": "ghcr.io/immich-app/immich-server:release"}


def _services() -> list[tuple[str, str, dict]]:
    """(app key, service name, service mapping) for every service of every app."""
    found = []
    for key, app in load_apps().items():
        template = app.get_compose_template()
        if not template.strip():
            continue
        document = COMPOSE_HEADER + "\n" + indent_service_block(template)
        for name, service in (YAML(typ="safe").load(document).get("services") or {}).items():
            found.append((key, name, service))
    return found


def _labels(service: dict) -> list[str]:
    labels = service.get("labels") or []
    if isinstance(labels, dict):
        return [f"{k}={str(v).lower()}" for k, v in labels.items()]
    return [str(item) for item in labels]


def test_the_catalog_has_database_services_to_protect():
    images = [str(s.get("image", "")) for _, _, s in _services()]
    assert sum(1 for image in images if DATABASE_IMAGE.match(image)) >= 3


def test_every_database_service_opts_out_of_watchtower():
    missing = [
        f"{key}/{name} ({service['image']})"
        for key, name, service in _services()
        if DATABASE_IMAGE.match(str(service.get("image", ""))) and OPT_OUT not in _labels(service)
    ]
    assert not missing, f"databases Watchtower would update blindly: {missing}"


def test_moving_major_tag_apps_opt_out_of_watchtower():
    by_image = {str(s.get("image")): s for _, _, s in _services()}
    for app_key, image in NEEDS_MANUAL_UPGRADE.items():
        assert image in by_image, f"{app_key}: image changed, update this test"
        assert OPT_OUT in _labels(by_image[image]), f"{app_key} ({image}) lacks the opt-out label"


def test_ordinary_services_are_still_updated():
    """Opting out is the exception: the web UIs and *arr apps stay on auto-update."""
    by_image = {str(s.get("image")): s for _, _, s in _services()}
    for image in ("lscr.io/linuxserver/sonarr:latest", "adminer:latest", "lscr.io/linuxserver/plex:latest"):
        assert image in by_image
        assert OPT_OUT not in _labels(by_image[image])


def test_opt_out_label_is_only_ever_false():
    """A stray `...enable=true` would be harmless but misleading: only the opt-out form exists."""
    for key, name, service in _services():
        for label in _labels(service):
            if label.startswith("com.centurylinklabs.watchtower."):
                assert label == OPT_OUT, f"{key}/{name}: {label}"
