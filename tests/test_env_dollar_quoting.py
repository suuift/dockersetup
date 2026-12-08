"""fix/rerun-safety: values containing `$` must survive compose interpolation.

Compose expands `$VAR` in unquoted and double-quoted .env values, so a
password such as `p$ssw0rd` would reach the container altered. quote_env_value
writes such values in single quotes (literal); with a `'` inside, they go in
double quotes with `$` backslash-escaped. unquote_env_value undoes both.
"""
import pytest

from src.gui import format_env_line, write_env_file
from src.modules.env_wizard import quote_env_value, read_env_file, unquote_env_value

VALUES = [
    "p$ssw0rd",
    "$start",
    "end$",
    "a$$b",
    "${HOME}x",
    "$ with space #1",
    " $lead",
    "it's$mine",
    "$'q'",
    'say "hi" $x',
    "back\\slash$x",
    "it's\\$x",
    "plain",
    "pw #1",
    "'single",
]


def test_dollar_value_is_single_quoted_literal():
    assert quote_env_value("p$ssw0rd") == "'p$ssw0rd'"


def test_dollar_and_single_quote_goes_double_quoted_with_escaped_dollar():
    assert quote_env_value("it's$mine") == '"it\'s\\$mine"'


def test_value_without_dollar_is_unchanged():
    assert quote_env_value("plain") == "plain"
    assert quote_env_value("pw #1") == '"pw #1"'


@pytest.mark.parametrize("value", VALUES)
def test_quote_unquote_round_trip(value):
    assert unquote_env_value(quote_env_value(value)) == value


@pytest.mark.parametrize("value", VALUES)
def test_no_unescaped_dollar_outside_single_quotes(value):
    """What compose would interpolate: a `$` in an unquoted or double-quoted
    spelling that is not backslash-escaped."""
    q = quote_env_value(value)
    if q.startswith("'") and q.endswith("'"):
        return
    body = q[1:-1] if q.startswith('"') else q
    assert "$" not in body.replace("\\$", "")


@pytest.mark.parametrize("value", VALUES)
def test_file_round_trip_through_gui_writer_and_reader(tmp_path, value):
    p = str(tmp_path / ".env")
    write_env_file(p, {"A_PASSWORD": value})
    assert read_env_file(p) == {"A_PASSWORD": value}
    write_env_file(p, {"A_PASSWORD": read_env_file(p)["A_PASSWORD"]})
    assert read_env_file(p) == {"A_PASSWORD": value}


def test_format_env_line_single_quotes_dollar():
    assert format_env_line("K", "a$b") == "K='a$b'\n"
