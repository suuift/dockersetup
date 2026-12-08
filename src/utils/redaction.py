"""Masks secrets (passwords, tokens, API keys, cookies) in free text such as
container logs and recorded failure messages before they are stored or shown."""

import os
import re

_SECRET_WORDS = r"(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|credential|claim)s?"
_REDACTED = "[REDACTED]"
# A value: a whole quoted string (spaces included), "Bearer x" / "Basic x", or
# a bare run of non-delimiter characters.
_VALUE = r"""(?:"[^"\n]*"|'[^'\n]*'|(?:Bearer|Basic)\s+[^\s"',;&]+|[^\s"',;&]+)"""
# key=value / key: value / "key": "value" / ?apikey=value / Authorization: Bearer value
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b[\w.-]*" + _SECRET_WORDS + r"""[\w.-]*["']?\s*[:=]\s*)""" + _VALUE)
# *arr field lists: {"name": "apiKey", "value": "..."} (either order)
_NAME_VALUE_FIELD = re.compile(
    r'(?i)("name"\s*:\s*"[^"]*' + _SECRET_WORDS + r'[^"]*"\s*,\s*"value"\s*:\s*)' + _VALUE)
_VALUE_NAME_FIELD = re.compile(
    r'(?i)("value"\s*:\s*)(' + _VALUE + r')(\s*,\s*"name"\s*:\s*"[^"]*' + _SECRET_WORDS + r'[^"]*")')
# Cookie / Set-Cookie headers: the rest of the line is the value.
_COOKIE_HEADER = re.compile(r"(?i)(\b(?:set-)?cookie2?\s*:[ \t]*)[^\n]+")
# "apikey <value>" with a space separator; the value must contain a digit so
# that ordinary prose ("apikey rejected") is left alone.
_APIKEY_SPACE = re.compile(r"(?i)(\bapi[_-]?key\s+)(?=[\w+/=.-]*\d)[\w+/=.-]{8,}")
# Prose such as qBittorrent's "A temporary password is provided for this
# session: X" - a qualified secret word, then a colon later on the same line.
# Plain words ("Token validation failed: expired") are not secrets.
_SECRET_PROSE = re.compile(
    r"(?i)(\b(?:(?:temporary|generated|initial|default|random|one-time)\s+"
    r"(?:pass(?:word|wd|phrase)|secret|token|api[_-]?key)|"
    r"(?:pass(?:word|wd|phrase)|secret|token|api[_-]?key)\s+(?:is|was))\b[^\n:=]{0,80}?:[ \t]*)[^\s\"',;]+")
_URL_CREDENTIALS = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s/:@]+:)[^\s/@]+(@)")
# Bare JWTs (header.payload.signature).
_JWT = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]*")
# Bare 32+ character hex strings: *arr API keys and similar tokens. A 64+ digit
# string (container ID, image digest, longer) is an identifier, not a secret.
_LONG_HEX = re.compile(r"(?<!sha256:)\b[0-9a-fA-F]{32,}\b")


def _mask_long_hex(match: "re.Match") -> str:
    return match.group(0) if len(match.group(0)) >= 64 else _REDACTED


def _masked_value(value: str) -> str:
    """[REDACTED] wrapped in the same quotes as `value`, if it had any."""
    return value[0] + _REDACTED + value[0] if value[:1] in ("'", '"') else _REDACTED


def _secret_env_values() -> list:
    """Values of secret-looking environment variables: by name pattern, or
    flagged is_secret in an app's config schema (e.g. TS_AUTHKEY)."""
    names = set()
    try:
        from src.apps.loader import load_apps
        for app in load_apps().values():
            model = getattr(app, "config_model", None)
            for field_name, info in (getattr(model, "model_fields", None) or {}).items():
                if (info.json_schema_extra or {}).get("is_secret"):
                    names.add(field_name)
    except Exception:
        pass
    return [value for name, value in os.environ.items()
            if len(value) >= 6 and (name in names or re.search(_SECRET_WORDS, name, re.IGNORECASE))]


def _mask_after_prefix(match: "re.Match") -> str:
    """Keeps group 1 (key and separator) and masks the rest of the match."""
    return match.group(1) + _masked_value(match.group(0)[len(match.group(1)):])


def redact_secrets(text: str) -> str:
    """Masks passwords, tokens and API keys in container log text before it is
    stored in the metadata or shown. Pattern based (key=value pairs, JSON
    name/value fields, cookies, prose like qBittorrent's temporary password
    line, URL credentials, JWTs, long hex strings) plus the exact values of
    secret-looking environment variables."""
    for value in _secret_env_values():
        text = text.replace(value, _REDACTED)
    text = _COOKIE_HEADER.sub(lambda m: m.group(1) + _REDACTED, text)
    text = _NAME_VALUE_FIELD.sub(_mask_after_prefix, text)
    text = _VALUE_NAME_FIELD.sub(lambda m: m.group(1) + _masked_value(m.group(2)) + m.group(3), text)
    text = _SECRET_ASSIGNMENT.sub(_mask_after_prefix, text)
    text = _APIKEY_SPACE.sub(lambda m: m.group(1) + _REDACTED, text)
    text = _SECRET_PROSE.sub(lambda m: m.group(1) + _REDACTED, text)
    text = _URL_CREDENTIALS.sub(lambda m: m.group(1) + _REDACTED + m.group(2), text)
    text = _JWT.sub(_REDACTED, text)
    return _LONG_HEX.sub(_mask_long_hex, text)
