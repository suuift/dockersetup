"""Build-order step 1 (apply design), GUI side: the deploy worker writes
<deploy>/dockersetup.yml after the compose step. Fake Docker, real worker thread,
real filesystem; the file reloads through load_answer_file and holds no secret.
"""

import os

from tests.gui.test_manual_checklist import Entry, completed_steps, deploy, read_env


def test_gui_deploy_writes_the_setup_file_without_secrets(tk_root, make_controller, isolated_deploy):
    from src.modules.answer_file import load_answer_file
    ctl = make_controller({"HTTP_PASSWORD": Entry("gui-pass-plaintext"), "TZ": Entry("Europe/Paris")},
                          selected=("sonarr", "radarr"))
    deploy(tk_root, ctl)
    assert len(completed_steps(ctl)) == 6, ctl.logs
    path = os.path.join(str(isolated_deploy), "dockersetup.yml")
    assert os.path.isfile(path)
    loaded = load_answer_file(path)
    assert sorted(loaded.selected_services) == ["radarr", "sonarr"]
    assert loaded.env.tz == "Europe/Paris"
    assert loaded.env.http_password == "generate"
    text = open(path, encoding="utf-8").read()
    assert "gui-pass-plaintext" in read_env(isolated_deploy)
    assert "gui-pass-plaintext" not in text
    # the metadata form copy holds the passwords; none of its secret values may reach the file
    from src.modules.env_wizard import is_secret_name
    from src.utils.state import get_metadata
    for key, value in get_metadata()["env_vars"].items():
        if value and is_secret_name(key):
            assert value not in text, key


def test_gui_deploy_then_plan_finds_nothing_to_change_even_with_backslash_paths(tk_root, make_controller,
                                                                                isolated_deploy):
    """Round trip: what the GUI deploys is what the setup file says, so `--plan` is clean.
    The media folder is typed with backslashes, as on Windows; the compose step is stubbed in
    the scenarios, so the template hash it would record is set here."""
    from src.apps.loader import get_templates_fingerprint
    from src.modules.answer_file import load_answer_file
    from src.modules.current_state import snapshot
    from src.modules.plan import make_plan
    from src.utils import state
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw"), "DATADRIVE": Entry(r"D:\Media" + "\\")},
                          selected=("sonarr", "radarr"))
    deploy(tk_root, ctl)
    assert len(completed_steps(ctl)) == 6, ctl.logs
    metadata = state.get_metadata()
    metadata["template_hash"] = get_templates_fingerprint()
    state.set_metadata(metadata)
    answer = load_answer_file(os.path.join(str(isolated_deploy), "dockersetup.yml"))
    assert answer.env.datadrive.replace("\\", "/").rstrip("/") == "D:/Media"
    plan = make_plan(answer, snapshot(str(isolated_deploy)))
    assert plan.changes == [], plan.changes
