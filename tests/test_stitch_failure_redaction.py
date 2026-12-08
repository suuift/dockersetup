"""Stitching failure messages are redacted where they are recorded: REST error
text carries the request URL, including `?apikey=<key>`, and the messages end
up in the run summary, the log and the stored metadata."""

import pytest

from src.apps import stitch_helpers

KEY = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def clean_failures():
    stitch_helpers.pop_failures()
    yield
    stitch_helpers.pop_failures()


def test_run_link_test_failure_message_does_not_contain_the_api_key():
    def invoker(url, method="GET", json_payload=None):
        raise RuntimeError(f"404 Client Error for url: http://sonarr:8989/api/v3/downloadclient/test?apikey={KEY}")

    assert stitch_helpers.run_link_test("http://sonarr:8989/api/v3/downloadclient/test", {}, invoker,
                                        "Sonarr -> qBittorrent") is False

    (message,) = stitch_helpers.pop_failures()
    assert KEY not in message
    assert message.startswith("Sonarr -> qBittorrent: post-link connectivity test failed")


def test_record_failure_redacts_any_message_and_the_log_line(monkeypatch):
    logged = []
    monkeypatch.setattr(stitch_helpers, "write_log", lambda msg, level="INFO": logged.append(msg))

    stitch_helpers.record_failure("Prowlarr: login failed with password=hunter2hunter2 at ?apikey=" + KEY)

    (message,) = stitch_helpers.pop_failures()
    assert "hunter2hunter2" not in message and KEY not in message
    assert all("hunter2hunter2" not in m and KEY not in m for m in logged)
