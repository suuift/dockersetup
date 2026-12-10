"""Build-order step 13: <deploy>/.dockersetup.lock stops two runs from applying at once.

The lock holds the pid and start time of the run; a dead pid is a stale lock and is taken
over, a live one refuses the second run. Wired into --config/--defaults (_run_answer) and the
interactive menu; the GUI case is in tests/gui/test_run_lock_gui.py. No docker, no prompts.
"""
import json
import os
import subprocess
import sys

import pytest

import dockersetup
from src.utils import run_lock
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker)
from tests.test_menu_confirm import _main, menu  # noqa: F401  (fixtures and driver)
from tests.test_plan import deploy  # noqa: F401  (fixture)


@pytest.fixture
def other_run(tmp_path):
    """A live process standing in for another DockerSetup run, and one that is gone."""
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    try:
        yield live.pid, gone.pid
    finally:
        live.kill()
        live.wait()


def _write_lock(deploy_dir, pid):
    (deploy_dir / run_lock.LOCK_NAME).write_text(json.dumps({"pid": pid, "started": "2026-12-09T10:00:00"}),
                                                 encoding="utf-8")


def test_the_lock_holds_pid_and_start_time_and_is_removed_after(tmp_path):
    with run_lock.run_lock(str(tmp_path)):
        data = json.loads((tmp_path / ".dockersetup.lock").read_text(encoding="utf-8"))
        assert data["pid"] == os.getpid() and data["started"]
    assert not (tmp_path / ".dockersetup.lock").exists()


def test_the_lock_is_removed_when_the_run_raises(tmp_path):
    with pytest.raises(RuntimeError):
        with run_lock.run_lock(str(tmp_path)):
            raise RuntimeError("boom")
    assert not (tmp_path / ".dockersetup.lock").exists()


def test_a_live_lock_refuses_a_second_run_and_is_left_alone(tmp_path, other_run):
    live, _gone = other_run
    _write_lock(tmp_path, live)
    with pytest.raises(run_lock.RunLockedError) as err:
        run_lock.acquire_run_lock(str(tmp_path))
    assert str(live) in str(err.value) and ".dockersetup.lock" in str(err.value)
    run_lock.release_run_lock(str(tmp_path))  # not ours: stays
    assert json.loads((tmp_path / ".dockersetup.lock").read_text(encoding="utf-8"))["pid"] == live


def test_a_stale_lock_is_taken_over(tmp_path, other_run):
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    run_lock.acquire_run_lock(str(tmp_path))
    assert json.loads((tmp_path / ".dockersetup.lock").read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_an_unreadable_lock_counts_as_stale_only_after_a_grace_period(tmp_path):
    path = tmp_path / ".dockersetup.lock"
    path.write_text("{half written", encoding="utf-8")
    with pytest.raises(run_lock.RunLockedError):
        run_lock.acquire_run_lock(str(tmp_path))  # a run may be writing it right now
    old = path.stat().st_mtime - 3600
    os.utime(path, (old, old))
    run_lock.acquire_run_lock(str(tmp_path))
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_a_run_over_a_live_lock_does_not_apply_anything(tmp_path, monkeypatch, other_run, capsys):
    from src.modules.answer_file import AnswerFile
    live, _gone = other_run
    _write_lock(tmp_path, live)
    applied = []
    monkeypatch.setattr("src.modules.answer_file.apply_answer_file", lambda *a, **k: applied.append(1) or str(tmp_path))
    answer = AnswerFile(deploy_dir=str(tmp_path), selected_services=["sonarr"])
    assert dockersetup._run_answer(answer) == 1
    assert applied == []
    assert (tmp_path / ".dockersetup.lock").exists()  # the other run's lock is untouched


def test_a_run_takes_the_lock_while_it_applies_and_frees_it_after(tmp_path, monkeypatch):
    from src.modules.answer_file import AnswerFile
    seen = []

    def apply(answer, keep_saved_choices=False):
        seen.append((tmp_path / ".dockersetup.lock").exists())
        raise ValueError("stop here")  # the run ends with exit code 1 right after the lock was seen

    monkeypatch.setattr("src.modules.answer_file.apply_answer_file", apply)
    answer = AnswerFile(deploy_dir=str(tmp_path), selected_services=["sonarr"])
    assert dockersetup._run_answer(answer) == 1
    assert seen == [True]
    assert not (tmp_path / ".dockersetup.lock").exists()


def test_the_menu_stops_when_another_run_holds_the_lock(menu, monkeypatch, other_run, docker):  # noqa: F811
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    live, _gone = other_run
    _write_lock(menu["deploy"], live)
    menu["answer"] = True
    _main()
    assert menu["preflight"] == 0
    assert json.loads((menu["deploy"] / ".dockersetup.lock").read_text(encoding="utf-8"))["pid"] == live


def test_the_menu_frees_the_lock_when_the_run_ends(menu, monkeypatch, docker):  # noqa: F811
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    menu["answer"] = True
    _main()
    assert menu["preflight"] == 1  # it got as far as the deploy preflight
    assert not (menu["deploy"] / ".dockersetup.lock").exists()


def _full_reset_menu(menu, monkeypatch):
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    import questionary
    texts = iter(["1", "3", "q"])  # menu: install; existing deployment: Full Reset; menu: quit
    monkeypatch.setattr(questionary, "text", lambda *a, **k: type("A", (), {"ask": lambda self: next(texts)})())
    menu["answer"] = True  # the reset confirmation


def test_a_menu_full_reset_stops_when_another_run_holds_the_lock(menu, monkeypatch, other_run, docker):  # noqa: F811
    live, _gone = other_run
    _write_lock(menu["deploy"], live)
    (menu["deploy"] / "appdata").mkdir(exist_ok=True)
    (menu["deploy"] / "appdata" / "keep.txt").write_text("data", encoding="utf-8")
    _full_reset_menu(menu, monkeypatch)
    _main()
    assert (menu["deploy"] / ".metadata.json").exists() and (menu["deploy"] / "appdata" / "keep.txt").exists()
    assert not (menu["deploy"] / ".metadata.json.bak").exists()
    assert docker.calls == [] or all(c.argv[1:2] != ["compose"] for c in docker.calls)
    assert menu["preflight"] == 0
    assert json.loads((menu["deploy"] / ".dockersetup.lock").read_text(encoding="utf-8"))["pid"] == live


def test_a_menu_full_reset_holds_the_lock_while_it_wipes_and_frees_it_after(menu, monkeypatch, docker):  # noqa: F811
    _full_reset_menu(menu, monkeypatch)
    seen = []
    import src.utils.stack_ops as stack_ops
    real = stack_ops.delete_stack_directories

    def spy(d_dir, *a, **k):
        seen.append(json.loads((menu["deploy"] / ".dockersetup.lock").read_text(encoding="utf-8"))["pid"])
        return real(d_dir, *a, **k)

    monkeypatch.setattr(stack_ops, "delete_stack_directories", spy)
    _main()
    assert seen == [os.getpid()]
    assert (menu["deploy"] / ".metadata.json.bak").exists()  # the reset happened
    assert not (menu["deploy"] / ".dockersetup.lock").exists()


def test_the_menu_frees_the_lock_when_the_log_setup_raises(menu, monkeypatch, docker):  # noqa: F811
    """set_log_path runs right after the lock is taken; if it raises, the next run must not be locked out."""
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    menu["answer"] = True

    def boom(_d_dir):
        raise OSError("log folder is not writable")

    monkeypatch.setattr(dockersetup, "set_log_path", boom)
    _main()
    assert menu["preflight"] == 0  # the run never got going
    assert not (menu["deploy"] / ".dockersetup.lock").exists()
    run_lock.acquire_run_lock(str(menu["deploy"]))  # a second run can take the lock
    run_lock.release_run_lock(str(menu["deploy"]))


def test_a_run_that_takes_over_between_the_stale_check_and_the_removal_keeps_its_lock(tmp_path, other_run, monkeypatch):
    """Two runs see the same stale lock. The first one takes it over after the second one judged it
    stale; the second must look again before removing and refuse, not delete the live lock."""
    live, gone = other_run
    _write_lock(tmp_path, gone)
    path = tmp_path / run_lock.LOCK_NAME
    real_is_stale = run_lock._is_stale

    def first_run_wins_after_the_check(lock, holder):
        verdict = real_is_stale(lock, holder)
        if verdict:  # the other run takes over now, before this one removes anything
            monkeypatch.setattr(run_lock, "_is_stale", real_is_stale)
            os.remove(lock)
            path.write_text(json.dumps({"pid": live, "started": "first"}), encoding="utf-8")
        return verdict

    monkeypatch.setattr(run_lock, "_is_stale", first_run_wins_after_the_check)
    with pytest.raises(run_lock.RunLockedError) as err:
        run_lock.acquire_run_lock(str(tmp_path))
    assert str(live) in str(err.value)
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == live  # the first run's lock survives
    assert not (tmp_path / (run_lock.LOCK_NAME + ".takeover")).exists()


def test_a_takeover_leaves_no_guard_file_behind(tmp_path, other_run):
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    run_lock.acquire_run_lock(str(tmp_path))
    assert sorted(p.name for p in tmp_path.iterdir()) == [run_lock.LOCK_NAME]


def test_a_guard_left_by_a_crashed_takeover_does_not_block_forever(tmp_path, other_run):
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    guard = tmp_path / (run_lock.LOCK_NAME + ".takeover")
    guard.write_text("", encoding="utf-8")
    old = guard.stat().st_mtime - 3600
    os.utime(guard, (old, old))
    run_lock.acquire_run_lock(str(tmp_path))
    assert json.loads((tmp_path / run_lock.LOCK_NAME).read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_many_runs_over_one_stale_lock_give_exactly_one_winner(tmp_path, other_run):
    import threading
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    results, barrier = [], threading.Barrier(8)

    def attempt():
        barrier.wait()
        try:
            run_lock.acquire_run_lock(str(tmp_path))
            results.append("won")
        except run_lock.RunLockedError:
            results.append("refused")

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("won") == 1 and len(results) == 8


def test_a_fresh_takeover_guard_keeps_a_second_taker_out_of_a_stale_lock(tmp_path, other_run, monkeypatch):
    """The guard is exclusive: while another run holds it (fresh, under 30 s), a taker that sees the
    same stale lock neither removes the lock nor acquires it; it retries out with RunLockedError."""
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    path = tmp_path / run_lock.LOCK_NAME
    guard = tmp_path / (run_lock.LOCK_NAME + ".takeover")
    guard.write_text("", encoding="utf-8")  # another run is mid-takeover right now
    monkeypatch.setattr(run_lock.time, "sleep", lambda _s: None)  # do not wait out the retries
    with pytest.raises(run_lock.RunLockedError):
        run_lock.acquire_run_lock(str(tmp_path))
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == gone  # the stale lock was not removed
    assert guard.exists()  # the other run's guard was not touched


def _deny_open(monkeypatch, suffix, times):
    """Makes os.open of a path ending in `suffix` raise PermissionError `times` times (None: always),
    as Windows does for a file another run just unlinked. Returns the list of denied paths."""
    real_open, denied = os.open, []

    def fake_open(path, *args, **kwargs):
        if str(path).endswith(suffix) and (times is None or len(denied) < times):
            denied.append(str(path))
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(run_lock.time, "sleep", lambda _s: None)
    return denied


def test_a_permission_error_creating_the_lock_is_retried(tmp_path, monkeypatch):
    denied = _deny_open(monkeypatch, run_lock.LOCK_NAME, 1)
    run_lock.acquire_run_lock(str(tmp_path))
    assert len(denied) == 1
    assert json.loads((tmp_path / run_lock.LOCK_NAME).read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_a_permission_error_creating_the_takeover_guard_is_retried(tmp_path, other_run, monkeypatch):
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    denied = _deny_open(monkeypatch, run_lock.LOCK_NAME + ".takeover", 1)
    run_lock.acquire_run_lock(str(tmp_path))
    assert len(denied) == 1
    assert json.loads((tmp_path / run_lock.LOCK_NAME).read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert sorted(p.name for p in tmp_path.iterdir()) == [run_lock.LOCK_NAME]


def test_a_live_lock_still_refuses_after_a_permission_error_on_the_guard(tmp_path, other_run, monkeypatch):
    """The race: the stale lock is taken over by the other run while this one is denied the guard; on
    the retry the lock is live and the loser gets RunLockedError, not a PermissionError."""
    live, gone = other_run
    _write_lock(tmp_path, gone)
    real_open, denied = os.open, []

    def fake_open(path, *args, **kwargs):
        if str(path).endswith(".takeover") and not denied:
            denied.append(str(path))
            _write_lock(tmp_path, live)  # the winner got in first
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(run_lock.time, "sleep", lambda _s: None)
    with pytest.raises(run_lock.RunLockedError):
        run_lock.acquire_run_lock(str(tmp_path))
    assert json.loads((tmp_path / run_lock.LOCK_NAME).read_text(encoding="utf-8"))["pid"] == live


def test_a_lock_folder_that_stays_unwritable_gives_a_clear_error_within_the_bound(tmp_path, monkeypatch):
    denied = _deny_open(monkeypatch, run_lock.LOCK_NAME, None)
    with pytest.raises(run_lock.RunLockUnavailableError, match="access to it was denied") as info:
        run_lock.acquire_run_lock(str(tmp_path))
    assert not isinstance(info.value, run_lock.RunLockedError)
    assert len(denied) == 40
    assert str(tmp_path) in str(info.value)


def test_a_takeover_guard_that_stays_unwritable_gives_a_clear_error_within_the_bound(tmp_path, other_run, monkeypatch):
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    denied = _deny_open(monkeypatch, run_lock.LOCK_NAME + ".takeover", None)
    with pytest.raises(run_lock.RunLockUnavailableError) as info:
        run_lock.acquire_run_lock(str(tmp_path))
    assert not isinstance(info.value, run_lock.RunLockedError)
    assert len(denied) == 40
    assert json.loads((tmp_path / run_lock.LOCK_NAME).read_text(encoding="utf-8"))["pid"] == gone


def test_a_lock_created_after_the_takeover_saw_it_gone_is_not_removed(tmp_path, other_run, monkeypatch):
    """Creating a lock does not take the guard. When the taker finds the stale lock already gone, a run
    may create its fresh lock right then; the taker must not go on to remove "the stale lock" by name."""
    live, gone = other_run
    _write_lock(tmp_path, gone)
    path = tmp_path / run_lock.LOCK_NAME
    real_lexists, calls = os.path.lexists, []

    def lexists_then_a_run_creates_its_lock(p):
        if str(p) == str(path) and not calls:
            calls.append(p)
            path.unlink()  # another taker removed the stale lock ...
            result = real_lexists(p)  # ... so the check sees it gone ...
            _write_lock(tmp_path, live)  # ... and a run creates its lock right after the check
            return result
        return real_lexists(p)

    monkeypatch.setattr(run_lock.os.path, "lexists", lexists_then_a_run_creates_its_lock)
    run_lock._remove_stale(str(path), str(tmp_path))
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == live
    assert sorted(p.name for p in tmp_path.iterdir()) == [run_lock.LOCK_NAME]


def _remove_denied(monkeypatch, times):
    """os.remove of the lock file raises PermissionError `times` times (None: always), as Windows does
    while another run has the file open to read it. Returns the list of denied calls."""
    real_remove, denied = os.remove, []

    def fake_remove(path, *args, **kwargs):
        if str(path).endswith(run_lock.LOCK_NAME) and (times is None or len(denied) < times):
            denied.append(str(path))
            raise PermissionError(13, "Permission denied", str(path))
        return real_remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "remove", fake_remove)
    monkeypatch.setattr(run_lock.time, "sleep", lambda _s: None)
    return denied


def test_release_retries_while_a_reader_has_the_lock_open(tmp_path, monkeypatch):
    run_lock.acquire_run_lock(str(tmp_path))
    denied = _remove_denied(monkeypatch, 5)
    run_lock.release_run_lock(str(tmp_path))
    assert len(denied) == 5
    assert not (tmp_path / run_lock.LOCK_NAME).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="deleting an open file only fails on Windows")
def test_release_deletes_the_lock_once_a_real_reader_lets_go(tmp_path):
    import threading
    path = run_lock.acquire_run_lock(str(tmp_path))
    reader = open(path, "r", encoding="utf-8")  # what _read_lock in another run holds for a moment
    threading.Timer(0.2, reader.close).start()
    run_lock.release_run_lock(str(tmp_path))
    reader.close()
    assert not os.path.exists(path)


def test_a_release_that_cannot_delete_marks_the_lock_released_and_warns(tmp_path, monkeypatch):
    logged = []
    monkeypatch.setattr("src.utils.logger.write_log", lambda message, level="INFO", **k: logged.append((level, message)))
    path = run_lock.acquire_run_lock(str(tmp_path))
    _remove_denied(monkeypatch, None)
    run_lock.release_run_lock(str(tmp_path))  # never raises
    assert json.loads((tmp_path / run_lock.LOCK_NAME).read_text(encoding="utf-8"))["pid"] == 0
    assert len(logged) == 1 and logged[0][0] == "WARNING" and path in logged[0][1]
    monkeypatch.undo()
    run_lock.acquire_run_lock(str(tmp_path))  # the same process is not refused by its own leftover
    assert json.loads((tmp_path / run_lock.LOCK_NAME).read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_a_stale_lock_is_removed_after_a_reader_lets_go(tmp_path, other_run, monkeypatch):
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    denied = _remove_denied(monkeypatch, 5)
    run_lock.acquire_run_lock(str(tmp_path))
    assert len(denied) == 5
    assert json.loads((tmp_path / run_lock.LOCK_NAME).read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_a_stale_lock_that_stays_undeletable_is_reported_not_taken(tmp_path, other_run, monkeypatch):
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    _remove_denied(monkeypatch, None)
    with pytest.raises(run_lock.RunLockedError, match="could not be removed"):
        run_lock.acquire_run_lock(str(tmp_path))
    assert not (tmp_path / (run_lock.LOCK_NAME + ".takeover")).exists()  # the guard is released


def test_a_guard_left_by_an_interrupted_takeover_is_named_in_the_message(tmp_path, other_run, monkeypatch):
    _live, gone = other_run
    _write_lock(tmp_path, gone)
    (tmp_path / (run_lock.LOCK_NAME + ".takeover")).write_text("", encoding="utf-8")
    monkeypatch.setattr(run_lock.time, "sleep", lambda _s: None)
    with pytest.raises(run_lock.RunLockedError, match="previous takeover") as info:
        run_lock.acquire_run_lock(str(tmp_path))
    assert "keeps being recreated" not in str(info.value) and "30 seconds" in str(info.value)


def test_a_run_whose_lock_folder_stays_unwritable_stops_with_a_message_and_applies_nothing(
        tmp_path, monkeypatch, capsys):
    from src.modules.answer_file import AnswerFile
    _deny_open(monkeypatch, run_lock.LOCK_NAME, None)
    applied = []
    monkeypatch.setattr("src.modules.answer_file.apply_answer_file", lambda *a, **k: applied.append(1) or str(tmp_path))
    answer = AnswerFile(deploy_dir=str(tmp_path), selected_services=["sonarr"])
    assert dockersetup._run_answer(answer) == 1
    assert applied == []
    out = " ".join(capsys.readouterr().out.split())
    assert "access to it was denied" in out and "Traceback" not in out
