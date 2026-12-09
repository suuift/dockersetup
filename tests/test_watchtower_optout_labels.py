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
- pihole (docker-pi-hole README, "Upgrade Notes": v5 to v6 needs a migration),
  authentik (docs: upgrades must follow the sequence of major releases, "do not
  skip"), paperless-ngx (docs: breaking changes with a migration guide per major),
  kasm (linuxserver README: recreating the container does not upgrade Kasm, the
  installer must be run with KASM_SETUP=true), adguardhome and seafile (owner
  decision; no upstream document checked).
- docker-prune: a Watchtower recreate mid-prune would interrupt it, and its
  `latest` image has nothing to gain from an unattended update.

Image tags (linuxserver/docker-lidarr README tag table: `latest` is the stable
release, `nightly` the nightly one; gluetun wiki "Docker image tags": `:latest`
is the edge of development, `:v3` the latest stable release).
"""

import re

from ruamel.yaml import YAML

from src.apps.loader import load_apps
from src.modules.compose_build import COMPOSE_HEADER, indent_service_block

OPT_OUT = "com.centurylinklabs.watchtower.enable=false"
DATABASE_IMAGE = re.compile(
    r"^(?:[\w.\-]+(?::\d+)?/)*(?:postgres|mariadb|mysql|mongo|redis|valkey)(?::|$)", re.IGNORECASE
)
NEEDS_MANUAL_UPGRADE = {
    "nextcloud": "nextcloud:latest",
    "immich": "ghcr.io/immich-app/immich-server:release",
    "pihole": "pihole/pihole:latest",
    "adguardhome": "adguard/adguardhome:latest",
    "authentik": "ghcr.io/goauthentik/server:latest",
    "seafile": "seafileltd/seafile-mc:latest",
    "paperless": "ghcr.io/paperless-ngx/paperless-ngx:latest",
    "kasm": "lscr.io/linuxserver/kasm:latest",
}
NEVER_RECREATED = {"docker-prune": "softonic/docker-system-prune:latest"}
PINNED_IMAGES = {
    "lidarr": "lscr.io/linuxserver/lidarr:latest",
    "gluetun": "qmcgaw/gluetun:v3",
}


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


def test_docker_prune_is_never_recreated_by_watchtower():
    by_image = {str(s.get("image")): s for _, _, s in _services()}
    for app_key, image in NEVER_RECREATED.items():
        assert image in by_image, f"{app_key}: image changed, update this test"
        assert OPT_OUT in _labels(by_image[image]), f"{app_key} ({image}) lacks the opt-out label"


def test_lidarr_and_gluetun_follow_stable_tags():
    images = {str(s.get("image")) for _, _, s in _services()}
    for app_key, image in PINNED_IMAGES.items():
        assert image in images, f"{app_key}: expected {image}"


def test_no_service_auto_updates_from_a_nightly_or_untagged_image():
    """Untagged means :latest, and gluetun's :latest is its development edge."""
    bad = []
    for key, name, service in _services():
        image = str(service.get("image", ""))
        last = image.rsplit("/", 1)[-1]
        if ":" not in last or last.endswith((":nightly", ":develop", ":dev")):
            bad.append(f"{key}/{name}: {image}")
    assert not bad, bad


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
