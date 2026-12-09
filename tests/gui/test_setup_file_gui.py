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
