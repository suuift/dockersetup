"""Summary page, Service Status tab: how the last-verification section, the
Action Needed panel and the per-service table stack in the scroll area, and
the proxy links in the table.

The real SummaryFrame is built on the withdrawn Tk root with the main-thread
guard installed; docker is the scripted fake. Nothing is shown.
"""

from unittest.mock import MagicMock

import customtkinter as ctk
import pytest

from tests.gui.helpers import FakeController, walk

VERIFICATION = {
    "summary": "PARTIAL",
    "counts": {"ok": 1, "warn": 1, "fail": 0, "info": 0, "total": 2},
    "services": [
        {"service": "sonarr", "status": "ok", "reason": "HTTP 200"},
        {"service": "radarr", "status": "warn", "reason": "slow"},
    ],
}


@pytest.fixture
def summary(tk_root, guarded_tk, fake_docker):
    from src.gui.summary_frame import SummaryFrame

    ctrl = FakeController(tk_root, [])
    ctrl.destroy = MagicMock()  # the "Done & Exit" command; never close the shared root
    frame = SummaryFrame(tk_root, ctrl)
    yield frame
    frame.destroy()


@pytest.fixture
def scroll(tk_root):
    frame = ctk.CTkScrollableFrame(tk_root)
    yield frame
    frame.destroy()


def _label(root, text):
    return next(w for w in walk(root) if isinstance(w, ctk.CTkLabel) and w.cget("text") == text)


def _row(widget):
    return int(widget.grid_info()["row"])


def _section_rows(scroll):
    """Grid rows of the direct children of `scroll` that are frames (sections)."""
    return sorted(_row(w) for w in scroll.winfo_children()
                  if isinstance(w, ctk.CTkFrame) and w.grid_info())


# ---------------------------------------------------------------------------
# build_last_verification_section(start_row)
# ---------------------------------------------------------------------------


def test_last_verification_section_is_placed_at_start_row_and_returns_the_next_row(summary, scroll):
    next_row = summary.build_last_verification_section(scroll, {"last_verification": VERIFICATION}, 3)
    assert next_row == 4
    assert summary._has_last_verification is True
    assert _section_rows(scroll) == [3]


@pytest.mark.parametrize("metadata", [
    {},
    {"last_verification": "garbage"},
    {"last_verification": {"summary": "PASS", "services": []}},
    {"last_verification": {"summary": "PASS", "services": ["not-a-dict", {"no_service_key": 1}]}},
])
def test_absent_or_malformed_last_verification_leaves_the_row_free(summary, scroll, metadata):
    assert summary.build_last_verification_section(scroll, metadata, 3) == 3
    assert summary._has_last_verification is False
    assert _section_rows(scroll) == []


def test_start_row_defaults_to_zero(summary, scroll):
    assert summary.build_last_verification_section(scroll, {"last_verification": VERIFICATION}) == 1
    assert _section_rows(scroll) == [0]


# ---------------------------------------------------------------------------
# build_status_tab: the service table starts below whatever sections rendered
# ---------------------------------------------------------------------------


def _status_header_row(summary, metadata):
    from src.utils.state import set_metadata

    set_metadata(dict({"selected_services": []}, **metadata))
    summary.build_status_tab(summary.tab_status)
    return _row(_label(summary.tab_status, "Service Name"))


def test_service_table_header_sits_below_the_verification_section(summary):
    assert _status_header_row(summary, {"last_verification": VERIFICATION}) == 1


def test_service_table_header_is_first_without_a_verification_section(summary):
    assert _status_header_row(summary, {}) == 0


# ---------------------------------------------------------------------------
# build_action_needed_section: metadata["auto_config_failures"]
# ---------------------------------------------------------------------------

KOPIA_MSG = (
    "kopia: repository initialization needs one manual step - the kopia image has no "
    "unattended 'create repository' entrypoint hook. Run "
    "`docker exec -it kopia sh /app/config/kopia-setup.sh` once to create the backup "
    "repository. KOPIA_PASSWORD has already been generated and stored in .env."
)
SEED_MSG = "prowlarr: failed to seed free indexer 'ExampleTracker' (site down)"
REAL_FAILURE = "sonarr: live service rejected its API key even after refresh and restart"


def _texts(root):
    return [w.cget("text") for w in walk(root) if isinstance(w, ctk.CTkLabel)]


def test_no_failures_renders_nothing_and_keeps_the_row(summary, scroll):
    assert summary.build_action_needed_section(scroll, {}, 2) == 2
    assert summary.build_action_needed_section(scroll, {"auto_config_failures": []}, 2) == 2
    assert summary.build_action_needed_section(scroll, {"auto_config_failures": "oops"}, 2) == 2
    assert summary._has_action_needed is False
    assert _section_rows(scroll) == []


def test_expected_manual_steps_go_under_action_needed_and_real_failures_under_partial(summary, scroll):
    meta = {"auto_config_failures": [KOPIA_MSG, SEED_MSG, REAL_FAILURE]}
    assert summary.build_action_needed_section(scroll, meta, 2) == 3
    assert summary._has_action_needed is True
    assert _section_rows(scroll) == [2]

    texts = _texts(scroll)
    assert "Action Needed" in texts and "Partially Failed Automations" in texts
    assert texts.index("Action Needed") < texts.index(KOPIA_MSG) < texts.index(SEED_MSG)
    assert texts.index(SEED_MSG) < texts.index("Partially Failed Automations")
    assert f"- {REAL_FAILURE}" in texts
    assert REAL_FAILURE not in texts and f"- {SEED_MSG}" not in texts


def test_only_real_failures_show_no_action_needed_heading(summary, scroll):
    summary.build_action_needed_section(scroll, {"auto_config_failures": [REAL_FAILURE]}, 0)
    texts = _texts(scroll)
    assert "Action Needed" not in texts
    assert "Partially Failed Automations" in texts and f"- {REAL_FAILURE}" in texts


def test_kopia_entry_gets_a_copyable_docker_exec_command(summary, scroll, guarded_tk, monkeypatch):
    copied = []
    monkeypatch.setattr("src.gui.summary_frame.copy_to_clipboard", lambda c: copied.append(c) or True)
    summary.build_action_needed_section(scroll, {"auto_config_failures": [KOPIA_MSG]}, 0)

    entry = next(w for w in walk(scroll) if isinstance(w, ctk.CTkEntry))
    cmd = "docker exec -it kopia sh /app/config/kopia-setup.sh"
    assert entry.get() == cmd
    assert str(entry.cget("state")) == "readonly"

    next(w for w in walk(scroll) if isinstance(w, ctk.CTkButton) and w.cget("text") == "Copy").invoke()
    assert copied == [cmd]
    assert guarded_tk.messages[-1][:2] == ("showinfo", "Clipboard")


def test_other_action_needed_entries_have_no_command_box(summary, scroll):
    summary.build_action_needed_section(scroll, {"auto_config_failures": [SEED_MSG]}, 0)
    assert not [w for w in walk(scroll) if isinstance(w, ctk.CTkEntry)]


def test_status_tab_stacks_verification_then_action_needed_then_the_table(summary):
    from src.utils.state import set_metadata

    set_metadata({"selected_services": [], "last_verification": VERIFICATION,
                  "auto_config_failures": [SEED_MSG]})
    summary.build_status_tab(summary.tab_status)
    scroll = _label(summary.tab_status, "Service Name").master
    assert _section_rows(scroll) == [0, 1]
    assert _row(_label(scroll, "Service Name")) == 2
    assert summary._has_action_needed is True


def test_status_tab_without_failures_has_no_action_needed_panel(summary):
    from src.utils.state import set_metadata

    set_metadata({"selected_services": [], "auto_config_failures": []})
    summary.build_status_tab(summary.tab_status)
    assert "Action Needed" not in _texts(summary.tab_status)
    assert summary._has_action_needed is False


# ---------------------------------------------------------------------------
# "Open (Proxy)" links in the service table
# ---------------------------------------------------------------------------


def _app(key, port):
    from types import SimpleNamespace
    return SimpleNamespace(key=key, port=str(port), type="app")


@pytest.fixture
def proxy_tab(summary, monkeypatch):
    """Builds the status tab for sonarr + a reverse proxy and returns a helper
    to read the table's link buttons per service."""
    from src.apps import infra_helpers
    from src.utils.state import set_metadata

    def _build(selected, targets=("sonarr",), home_domain="media.lan"):
        monkeypatch.setenv("HOME_DOMAIN", home_domain)
        monkeypatch.setattr(infra_helpers, "get_web_service_targets",
                            lambda: [{"key": k, "name": k, "port": 1, "container": k} for k in targets])
        set_metadata({"selected_services": list(selected)})
        summary.controller.registry = [_app("sonarr", 8989), _app("caddy", 80), _app("plex", 32400)]
        summary.build_status_tab(summary.tab_status)
        return summary.tab_status

    return _build


def _link_row(tab, service):
    """(button text, copy-link text, fallback label text or None) for a service row."""
    name = _label(tab, service)
    row = _row(name)
    frame = next(w for w in name.master.winfo_children()
                 if isinstance(w, ctk.CTkFrame) and w.grid_info() and _row(w) == row)
    texts = [w.cget("text") for w in walk(frame) if isinstance(w, (ctk.CTkButton, ctk.CTkLabel))]
    fallback = next((t for t in texts if t.startswith("(fallback")), None)
    return [t for t in texts if t != fallback], fallback, frame


def test_proxied_service_links_to_its_proxy_hostname_with_a_localhost_fallback(proxy_tab):
    tab = proxy_tab(["caddy", "sonarr"])
    buttons, fallback, _ = _link_row(tab, "sonarr")
    assert buttons == ["Open (Proxy)", "Copy Link"]
    assert fallback.rstrip() == "(fallback: localhost:8989)"


def test_fallback_label_keeps_its_trailing_space(proxy_tab):
    """The italic ")" overhangs the label's right edge and is clipped without
    the trailing space; nothing may strip it."""
    tab = proxy_tab(["caddy", "sonarr"])
    _, fallback, _ = _link_row(tab, "sonarr")
    assert fallback == "(fallback: localhost:8989) "


def test_proxy_buttons_open_and_copy_the_proxy_url(proxy_tab, guarded_tk, monkeypatch):
    import webbrowser
    opened, copied = [], []
    monkeypatch.setattr(webbrowser, "open", lambda u, *a, **k: opened.append(u))
    monkeypatch.setattr("src.gui.summary_frame.copy_to_clipboard", lambda u: copied.append(u) or True)
    tab = proxy_tab(["caddy", "sonarr"], home_domain="media.lan")
    _, _, frame = _link_row(tab, "sonarr")
    buttons = {w.cget("text"): w for w in walk(frame) if isinstance(w, ctk.CTkButton)}
    buttons["Open (Proxy)"].invoke()
    buttons["Copy Link"].invoke()
    assert opened == ["http://sonarr.media.lan"]
    assert copied == ["http://sonarr.media.lan"]


def test_without_a_reverse_proxy_the_link_stays_on_localhost(proxy_tab, monkeypatch):
    import webbrowser
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda u, *a, **k: opened.append(u))
    tab = proxy_tab(["sonarr"])
    buttons, fallback, frame = _link_row(tab, "sonarr")
    assert buttons == ["Open Web UI", "Copy Link"] and fallback is None
    next(w for w in walk(frame) if isinstance(w, ctk.CTkButton) and w.cget("text") == "Open Web UI").invoke()
    assert opened == ["http://localhost:8989"]


def test_services_the_proxy_does_not_publish_keep_the_localhost_link(proxy_tab):
    # plex is selected but is not among the proxy targets; the proxy itself never gets a hostname
    tab = proxy_tab(["caddy", "sonarr", "plex"], targets=("sonarr",))
    assert _link_row(tab, "plex")[:2] == (["Open Web UI", "Copy Link"], None)
    assert _link_row(tab, "caddy")[:2] == (["Open Web UI", "Copy Link"], None)
    assert _link_row(tab, "sonarr")[0][0] == "Open (Proxy)"


def test_proxy_lookup_failure_falls_back_to_localhost_links(proxy_tab, summary, monkeypatch):
    from src.apps import infra_helpers

    def boom():
        raise RuntimeError("registry unavailable")
    tab = proxy_tab(["caddy", "sonarr"])
    monkeypatch.setattr(infra_helpers, "get_web_service_targets", boom)
    summary.build_status_tab(tab)  # rebuild with the failing lookup
    assert _link_row(tab, "sonarr")[:2] == (["Open Web UI", "Copy Link"], None)


# ---------------------------------------------------------------------------
# The real registry (BaseApp plugins: int ports, no `type` attribute)
# ---------------------------------------------------------------------------


@pytest.fixture
def real_registry(summary, monkeypatch):
    from src.apps.loader import get_apps_list
    from src.modules import auto_configure
    from src.utils.state import set_metadata

    monkeypatch.setattr(auto_configure, "test_port", lambda *a, **k: False)  # no socket probes
    set_metadata({"selected_services": ["sonarr", "plex", "mariadb (+adminer)", "watchtower"]})
    summary.controller.registry = get_apps_list()
    return summary


def test_status_tab_builds_from_the_real_plugin_registry(real_registry):
    summary = real_registry
    summary.build_status_tab(summary.tab_status)
    texts = _texts(summary.tab_status)
    assert {"sonarr", "plex", "mariadb (+adminer)"} <= set(texts)
    buttons, fallback, _ = _link_row(summary.tab_status, "sonarr")
    assert buttons == ["Open Web UI", "Copy Link"]
    assert "No Web Interface" in texts  # the database row


def test_next_steps_tab_builds_from_the_real_plugin_registry(real_registry):
    summary = real_registry
    summary.build_guide_tab(summary.tab_guide)  # raised AttributeError (entry.type / int.isdigit)
    assert any(isinstance(w, ctk.CTkButton) for w in walk(summary.tab_guide))
