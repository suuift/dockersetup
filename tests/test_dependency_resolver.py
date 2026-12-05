"""Unit test for src/utils/dependency_resolver.resolve_database_dependencies:
several apps needing the same database engine must auto-select it only once."""

from src.utils.dependency_resolver import MARIADB_KEY, POSTGRES_KEY, resolve_database_dependencies
from tests.gui.helpers import make_app


def test_two_mysql_apps_add_exactly_one_mariadb_key_and_one_notification():
    apps = {k: make_app(k, k.title(), 9000 + i, required_database_type="mysql")
            for i, k in enumerate(["bookstack", "nextcloud"])}
    updated, notes = resolve_database_dependencies(["bookstack", "nextcloud"], apps)
    assert updated.count(MARIADB_KEY) == 1
    assert updated == ["bookstack", "nextcloud", MARIADB_KEY]
    assert len(notes) == 1
    assert "MariaDB" in notes[0] and "Bookstack" in notes[0]


def test_two_postgres_apps_add_exactly_one_postgres_key_and_one_notification():
    apps = {k: make_app(k, k.title(), 9000 + i, required_database_type="postgres")
            for i, k in enumerate(["immich", "paperless"])}
    updated, notes = resolve_database_dependencies(["immich", "paperless"], apps)
    assert updated.count(POSTGRES_KEY) == 1
    assert len(notes) == 1


def test_mysql_and_postgres_apps_each_get_their_own_database_once():
    apps = {k: make_app(k, k.title(), 9000 + i, required_database_type=t)
            for i, (k, t) in enumerate([("bookstack", "mysql"), ("nextcloud", "mysql"),
                                        ("immich", "postgres"), ("paperless", "postgres")])}
    updated, notes = resolve_database_dependencies(["bookstack", "immich", "nextcloud", "paperless"], apps)
    assert updated.count(MARIADB_KEY) == 1 and updated.count(POSTGRES_KEY) == 1
    assert len(notes) == 2


def test_already_selected_database_is_not_added_or_announced():
    apps = {k: make_app(k, k.title(), 9000 + i, required_database_type="mysql")
            for i, k in enumerate(["bookstack", "nextcloud"])}
    updated, notes = resolve_database_dependencies(["bookstack", MARIADB_KEY, "nextcloud"], apps)
    assert updated.count(MARIADB_KEY) == 1
    assert notes == []
