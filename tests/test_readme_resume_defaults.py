"""The resume entry re-runs the same command with `--config` and `--defaults`
(src/modules/preflight.py `_resume_argv`, covered in test_defaults_mode.py), so
the README paragraph that describes the resume entry must say so too."""

import os

README = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "README.md")


def _resume_paragraph() -> str:
    with open(README, encoding="utf-8") as handle:
        lines = [line for line in handle.read().splitlines() if "--resumed" in line and "RunOnce" in line]
    assert len(lines) == 1, "expected exactly one README paragraph describing the resume entry"
    return lines[0]


def test_resume_paragraph_says_defaults_is_kept():
    assert "`--defaults`" in _resume_paragraph()


def test_resume_paragraph_still_says_config_and_resumed():
    paragraph = _resume_paragraph()
    assert "`--config`" in paragraph and "`--resumed`" in paragraph
