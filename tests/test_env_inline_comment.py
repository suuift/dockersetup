"""fix/rerun-safety: an old unquoted `KEY=pw #1` reads as compose reads it.

Compose strips an inline comment (whitespace then #) from an unquoted value,
so the effective password is `pw`. The reader must agree, otherwise a re-run
would keep `pw #1` and then write it quoted, silently changing the password.
"""
import pytest

from src.modules.env_wizard import read_env_file, unquote_env_value


@pytest.mark.parametrize("raw,expected", [
    ("pw #1", "pw"),
    ("pw   #1 more", "pw"),
    ("pw\t#1", "pw"),
    ("pw", "pw"),
    ("pw#1", "pw#1"),          # no whitespace before #: part of the value
    ("  pw  ", "pw"),
    ('"pw #1"', "pw #1"),      # quoted: the # is data
    ('"pw" # note', "pw"),
    ("'pw #1'", "pw #1"),
    ("'pw' # note", "pw"),
    ("", ""),
])
def test_unquote_env_value_inline_comment(raw, expected):
    assert unquote_env_value(raw) == expected


def test_read_env_file_drops_inline_comment_on_unquoted_value(tmp_path):
    p = tmp_path / ".env"
    p.write_text("HTTP_PASSWORD=pw #1\nOTHER=\"a #b\"\n", encoding="utf-8")
    assert read_env_file(str(p)) == {"HTTP_PASSWORD": "pw", "OTHER": "a #b"}
