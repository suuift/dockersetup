"""The GUI copies the master .env into each stack folder after the containers
start. stacks/.removed (stacks retired by a deploy) is not a stack and must not
receive the secrets."""

from tests.gui.test_manual_checklist import Entry, deploy


def test_gui_env_copy_skips_the_removed_folder(tk_root, make_controller, isolated_deploy):
    (isolated_deploy / "stacks" / "media-server").mkdir(parents=True)
    (isolated_deploy / "stacks" / ".removed" / "media-pvr-20260101-000000").mkdir(parents=True)
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw-for-env")})
    deploy(tk_root, ctl)
    assert (isolated_deploy / "stacks" / "media-server" / ".env").exists()
    assert not (isolated_deploy / "stacks" / ".removed" / ".env").exists()
