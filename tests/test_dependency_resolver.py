"""Unit test for src/utils/dependency_resolver.resolve_database_dependencies:
several apps needing the same database engine must auto-select it only once."""

from src.utils.dependency_resolver import MARIADB_KEY, resolve_database_dependencies
from tests.gui.helpers import make_app


def test_two_mysql_apps_add_exactly_one_mariadb_key_and_one_notification():
    apps = {k: make_app(k, k.title(), 9000 + i, required_database_type="mysql")
            for i, k in enumerate(["bookstack", "nextcloud"])}
    updated, notes = resolve_database_dependencies(["bookstack", "nextcloud"], apps)
    assert updated.count(MARIADB_KEY) == 1
    assert updated == ["bookstack", "nextcloud", MARIADB_KEY]
    assert len(notes) == 1
    assert "MariaDB" in notes[0] and "Bookstack" in notes[0]
