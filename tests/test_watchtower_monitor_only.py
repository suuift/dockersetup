"""Watchtower ships selected by default but only watches: it reports new
images and never restarts a container with an update unless the user turns
that on (WATCHTOWER_MONITOR_ONLY=false in the .env)."""

import re

from ruamel.yaml import YAML

from src.apps.watchtower import WatchtowerApp
from src.modules.compose_build import COMPOSE_HEADER, indent_service_block
from src.modules.tier_select import MINIMAL_KEYS


def _environment() -> dict:
    document = COMPOSE_HEADER + "\n" + indent_service_block(WatchtowerApp().get_compose_template())
    return YAML(typ="safe").load(document)["services"]["watchtower"]["environment"]


def test_watchtower_is_in_the_default_selection():
    assert "watchtower" in MINIMAL_KEYS


def test_watchtower_defaults_to_monitor_only():
    # Compose substitutes the default when the .env has no value.
    assert str(_environment()["WATCHTOWER_MONITOR_ONLY"]) == "${WATCHTOWER_MONITOR_ONLY:-true}"


def test_monitor_only_can_be_switched_off_from_the_env():
    value = str(_environment()["WATCHTOWER_MONITOR_ONLY"])
    match = re.fullmatch(r"\$\{(\w+):-true\}", value)
    assert match and match.group(1) == "WATCHTOWER_MONITOR_ONLY"


def test_description_does_not_promise_automatic_updates():
    """The app list shows this text; with monitor-only as the default it must
    say that Watchtower reports and does not restart or update containers."""
    description = WatchtowerApp().description.lower()
    assert "monitor-only" in description or "monitor only" in description
    assert "never" in description or "does not" in description
    assert "restarting them when" not in description
