"""A GUI deploy rewrites the .env from the form. Keys the user set by hand
(for example WATCHTOWER_MONITOR_ONLY or WATCHTOWER_SCHEDULE) are not form
fields and must survive it; a value the form does set still wins."""

from src.gui import write_env_file
from src.modules.env_wizard import read_env_file


def _seed(path):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(
            "TZ=Europe/Berlin\n"
            "WATCHTOWER_MONITOR_ONLY=true\n"
            "WATCHTOWER_SCHEDULE=0 30 2 * * *\n"
            "SONARR_API_KEY=abc123\n"
        )


def test_gui_deploy_keeps_hand_set_env_keys(tmp_path):
    path = str(tmp_path / ".env")
    _seed(path)
    write_env_file(path, {"PUID": "1000", "HTTP_PASSWORD": "h"})
    env = read_env_file(path)
    assert env["WATCHTOWER_MONITOR_ONLY"] == "true"
    assert env["WATCHTOWER_SCHEDULE"] == "0 30 2 * * *"
    assert env["SONARR_API_KEY"] == "abc123"
    assert env["TZ"] == "Europe/Berlin"
    assert env["PUID"] == "1000"


def test_form_values_still_win_over_the_existing_file(tmp_path):
    path = str(tmp_path / ".env")
    _seed(path)
    write_env_file(path, {"TZ": "UTC", "WATCHTOWER_MONITOR_ONLY": "false"})
    env = read_env_file(path)
    assert env["TZ"] == "UTC"
    assert env["WATCHTOWER_MONITOR_ONLY"] == "false"
    assert env["WATCHTOWER_SCHEDULE"] == "0 30 2 * * *"


def test_a_secret_the_form_blanked_stays_blank(tmp_path):
    path = str(tmp_path / ".env")
    _seed(path)
    write_env_file(path, {"SONARR_API_KEY": ""})
    assert read_env_file(path)["SONARR_API_KEY"] == ""


def _raw_lines(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read().splitlines()


def test_kept_keys_with_an_invalid_name_are_skipped_with_a_warning(tmp_path, monkeypatch):
    """`export FOO=1` and `MY KEY=1` are not names format_env_line accepts; the
    deploy must not fail at the Dirs step over a line the user wrote by hand."""
    import src.gui as gui

    logged = []
    monkeypatch.setattr(gui, "write_log", lambda message, level="INFO", **kw: logged.append((level, message)))
    path = str(tmp_path / ".env")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("export FOO=1\nMY KEY=1\nexport MY_API_KEY=secret\nWATCHTOWER_SCHEDULE=0 30 2 * * *\n")
    write_env_file(path, {"PUID": "1000"})
    env = read_env_file(path)
    assert env["WATCHTOWER_SCHEDULE"] == "0 30 2 * * *"
    assert env["PUID"] == "1000"
    assert not any(" " in key for key in env)
    warned = " ".join(message for level, message in logged if level == "WARN")
    assert "export FOO" in warned and "MY KEY" in warned and "export MY_API_KEY" in warned


def test_a_hand_set_reference_still_expands_in_compose(tmp_path):
    """`X=${BASE}/a` must not be single-quoted (that makes it literal)."""
    path = str(tmp_path / ".env")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("BASE=/data\nX=${BASE}/a\nY=\"${BASE}/b\"\nZ=$BASE/c\n")
    write_env_file(path, {"PUID": "1000"})
    lines = _raw_lines(path)
    assert "X=${BASE}/a" in lines
    assert 'Y="${BASE}/b"' in lines
    assert "Z=$BASE/c" in lines


def test_inline_comments_are_dropped_only_when_the_value_is_unchanged(tmp_path):
    path = str(tmp_path / ".env")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(
            "A=abc # note\n"
            'B="a #b" # note\n'
            "C='x y'   # note\n"
            "D=  padded  \n"
            "E=a#b\n"
        )
    write_env_file(path, {"PUID": "1000"})
    lines = _raw_lines(path)
    assert "A=abc" in lines
    assert 'B="a #b"' in lines
    assert "C='x y'" in lines
    assert "D=padded" in lines
    assert "E=a#b" in lines
    env = read_env_file(path)
    assert (env["A"], env["B"], env["C"], env["D"], env["E"]) == ("abc", "a #b", "x y", "padded", "a#b")
