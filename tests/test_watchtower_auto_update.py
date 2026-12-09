"""Watchtower ships selected by default and keeps the stack up to date: it
updates containers once a day at a quiet hour and removes the old images. A
user who wants it to only report sets WATCHTOWER_MONITOR_ONLY=true in the .env.

Facts checked against the nickfedor/watchtower docs (github.com/nicholas-fedor/watchtower,
docs/configuration/scheduling and update-behavior): WATCHTOWER_SCHEDULE is a
cron expression (5 or 6 fields, seconds first), is evaluated in TZ, and cannot
be combined with WATCHTOWER_POLL_INTERVAL; WATCHTOWER_CLEANUP removes old
images after an update; WATCHTOWER_MONITOR_ONLY defaults to false."""

import re

from ruamel.yaml import YAML

from src.apps.watchtower import WatchtowerApp
from src.modules.compose_build import COMPOSE_HEADER, indent_service_block
from src.modules.tier_select import MINIMAL_KEYS


def _service() -> dict:
    document = COMPOSE_HEADER + "\n" + indent_service_block(WatchtowerApp().get_compose_template())
    return YAML(typ="safe").load(document)["services"]["watchtower"]


def _environment() -> dict:
    return _service()["environment"]


def _resolve(value, env: dict) -> str:
    """Docker Compose interpolation for ${NAME:-default}: the default applies
    when NAME is unset or empty."""
    match = re.fullmatch(r"\$\{(\w+):-(.*)\}", str(value))
    if not match:
        return str(value)
    return env.get(match.group(1)) or match.group(2)


def test_watchtower_is_in_the_default_selection():
    assert "watchtower" in MINIMAL_KEYS


def test_watchtower_updates_containers_by_default():
    assert _resolve(_environment()["WATCHTOWER_MONITOR_ONLY"], {}) == "false"


def test_explicit_monitor_only_true_in_the_env_still_wins():
    value = _environment()["WATCHTOWER_MONITOR_ONLY"]
    assert _resolve(value, {"WATCHTOWER_MONITOR_ONLY": "true"}) == "true"


def test_monitor_only_is_read_from_the_env_variable_of_the_same_name():
    value = str(_environment()["WATCHTOWER_MONITOR_ONLY"])
    match = re.fullmatch(r"\$\{(\w+):-false\}", value)
    assert match and match.group(1) == "WATCHTOWER_MONITOR_ONLY"


def test_old_images_are_cleaned_up_after_an_update():
    assert str(_environment()["WATCHTOWER_CLEANUP"]).lower() == "true"


def test_runs_once_a_day_at_a_quiet_hour_in_the_users_timezone():
    environment = _environment()
    schedule = _resolve(environment["WATCHTOWER_SCHEDULE"], {})
    fields = schedule.split()
    assert len(fields) == 6, "6-field cron (seconds first)"
    seconds, minute, hour, day, month, weekday = fields
    assert (day, month, weekday) == ("*", "*", "*"), "every day"
    assert hour == "4", "04:xx local time"
    # The docs warn that shared registry buckets (GHCR, used by lscr.io images)
    # are empty for the first minutes of every hour, so not minute 0.
    assert minute.isdigit() and 5 <= int(minute) <= 55
    # The schedule is evaluated in TZ, which the shared environment anchor sets.
    assert environment["TZ"] == "$TZ"


def test_schedule_can_be_overridden_from_the_env():
    value = _environment()["WATCHTOWER_SCHEDULE"]
    assert _resolve(value, {"WATCHTOWER_SCHEDULE": "0 30 2 * * *"}) == "0 30 2 * * *"


def test_no_poll_interval_is_set_next_to_the_schedule():
    """Watchtower refuses to start when schedule and interval are both set."""
    assert "WATCHTOWER_POLL_INTERVAL" not in _environment()


def test_description_says_it_updates_automatically_and_how_to_stop_that():
    """The app list shows this text; it must not promise monitor-only any more."""
    description = WatchtowerApp().description
    assert "automatically" in description
    assert "WATCHTOWER_MONITOR_ONLY=true" in description
    assert "never" not in description.lower()


def test_changelog_describes_the_old_polling_correctly():
    """Before this change no schedule or interval was set, so the fork's default
    applied: WATCHTOWER_POLL_INTERVAL 86400 s (24 hours), counted from container
    start. The entry must not call that a short interval."""
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "CHANGELOG.md")
    with open(path, encoding="utf-8") as handle:
        entries = [line for line in handle.read().splitlines() if line.startswith("- **[Watchtower]** Watchtower now updates")]
    assert len(entries) == 1
    assert "short interval" not in entries[0]
    assert "every 24 hours counted from when the container started" in entries[0]
