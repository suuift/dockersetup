"""QC fix 3: --defaults over an existing deployment keeps the saved seed_opt_in and tier.
No docker, no prompts (pipeline replaced by recorders)."""
import dockersetup
from tests.test_defaults_mode import sandbox, SANDBOX, TEST_PROJECT_ROOT, _pipeline  # noqa: F401


def _seed(services, **extra):
    from src.utils.state import get_metadata, set_metadata
    md = get_metadata()
    md["selected_services"] = services
    md.update(extra)
    set_metadata(md)


def _run(monkeypatch):
    _pipeline(monkeypatch, [])
    monkeypatch.setattr(dockersetup, "get_default_deployment_dir", lambda: SANDBOX)
    from src.apps import stitch_helpers
    monkeypatch.setattr(stitch_helpers, "_seed_opt_in_cache", None)
    assert dockersetup.run_defaults(TEST_PROJECT_ROOT) == 0
    from src.utils.state import clear_metadata_cache, get_metadata
    clear_metadata_cache()
    return get_metadata(), stitch_helpers.get_seed_opt_in()


def test_defaults_keeps_a_saved_seed_opt_out_and_tier(monkeypatch):
    _seed(["sonarr"], seed_opt_in=False, tier="minimal")
    md, runtime = _run(monkeypatch)
    assert md["seed_opt_in"] is False
    assert runtime is False
    assert md["tier"] == "minimal"


def test_defaults_keeps_a_saved_seed_opt_in_true(monkeypatch):
    _seed(["sonarr"], seed_opt_in=True, tier="full")
    md, runtime = _run(monkeypatch)
    assert (md["seed_opt_in"], runtime, md["tier"]) == (True, True, "full")


def test_defaults_on_a_fresh_folder_seeds_and_marks_the_tier_config(monkeypatch):
    md, runtime = _run(monkeypatch)
    assert (md["seed_opt_in"], runtime, md["tier"]) == (True, True, "config")


def test_config_file_runs_still_reset_the_tier(monkeypatch):
    from src.modules.answer_file import AnswerFile, apply_answer_file
    _seed(["sonarr"], seed_opt_in=False, tier="minimal")
    apply_answer_file(AnswerFile(deploy_dir=SANDBOX, selected_services=["sonarr"]))
    from src.utils.state import clear_metadata_cache, get_metadata
    clear_metadata_cache()
    md = get_metadata()
    assert (md["tier"], md["seed_opt_in"]) == ("config", True)
