"""D4 (feat/fewer-questions): disk estimate per service, GPU detection offered to
Plex/Jellyfin only when found, and a free /24 picked in headless mode when the
preferred subnet clashes. No docker, no network: docker is the fake_docker
boundary and the host is faked.
"""
import os
import subprocess

import pytest

from src.modules import deploy_preflight, network
from src.utils import gpu


@pytest.fixture(autouse=True)
def modes(monkeypatch):
    monkeypatch.delenv("DS_GUI_MODE", raising=False)
    monkeypatch.setenv("DS_HEADLESS", "true")


# ---------------------------------------------------------------- disk estimate

def test_estimate_scales_with_the_selected_services():
    small = deploy_preflight.estimate_required_gb(["sonarr", "radarr"])
    big = deploy_preflight.estimate_required_gb(["sonarr", "radarr", "immich", "satisfactory"])
    assert big > small > 0
    assert big - small == pytest.approx(
        deploy_preflight.SERVICE_DISK_GB["immich"] + deploy_preflight.SERVICE_DISK_GB["satisfactory"], abs=0.1)


def test_estimate_falls_back_to_10_gb_without_a_selection():
    assert deploy_preflight.estimate_required_gb([]) == 10.0
    assert deploy_preflight.estimate_required_gb(None) == 10.0


def test_unlisted_services_count_the_default():
    assert deploy_preflight.estimate_required_gb(["not-in-the-table"]) == (
        deploy_preflight.BASE_DISK_GB + deploy_preflight.DEFAULT_SERVICE_GB)


def _run_preflight_with_free_gb(monkeypatch, tmp_path, selected, free_gb, logs):
    monkeypatch.delenv("TEST_MODE", raising=False)
    monkeypatch.setattr(deploy_preflight, "get_deploy_dir", lambda: str(tmp_path))
    monkeypatch.setattr(deploy_preflight, "get_metadata", lambda: {"selected_services": selected})
    monkeypatch.setattr("src.utils.gpu.configure_hw_transcoding", lambda s: "")
    monkeypatch.setattr(deploy_preflight, "_port_in_use", lambda *a, **k: False)  # never probe real ports
    monkeypatch.setattr(deploy_preflight.shutil, "disk_usage",
                        lambda p: (0, 0, int(free_gb * 1024 ** 3)))
    monkeypatch.setattr(deploy_preflight, "write_log", lambda msg, level="INFO", **k: logs.append((level, msg)))
    assert deploy_preflight.run_deploy_preflight() is True


def test_preflight_warns_only_when_free_space_is_below_the_estimate(monkeypatch, tmp_path):
    logs = []
    # 5 GB free: plenty for two small apps (needs about 3 GB), not for Immich + Satisfactory
    _run_preflight_with_free_gb(monkeypatch, tmp_path, ["sonarr", "radarr"], 5, logs)
    assert not [m for lvl, m in logs if "Low disk space" in m]
    _run_preflight_with_free_gb(monkeypatch, tmp_path, ["immich", "satisfactory"], 5, logs)
    assert [m for lvl, m in logs if "Low disk space" in m]


# ------------------------------------------------------------------------- GPU

@pytest.fixture
def md(monkeypatch):
    store = {}
    monkeypatch.setattr(gpu, "get_metadata", lambda: store)
    monkeypatch.setattr(gpu, "set_metadata", lambda m: None)
    return store


def _gpu(monkeypatch, nvidia=False, dri=False):
    monkeypatch.setattr(gpu, "detect_gpu", lambda: {"nvidia": nvidia, "dri": dri})


def test_detect_gpu_reads_nvidia_smi_and_dev_dri(monkeypatch):
    monkeypatch.setattr(gpu.shutil, "which", lambda c: "/usr/bin/nvidia-smi" if c == "nvidia-smi" else None)
    monkeypatch.setattr(gpu.os, "name", "posix")
    monkeypatch.setattr(gpu.os.path, "isdir", lambda p: p == "/dev/dri")
    assert gpu.detect_gpu() == {"nvidia": True, "dri": True}
    monkeypatch.setattr(gpu.shutil, "which", lambda c: None)
    monkeypatch.setattr(gpu.os.path, "isdir", lambda p: False)
    assert gpu.detect_gpu() == {"nvidia": False, "dri": False}


def test_no_gpu_means_no_transcoding_lines_and_the_detection_is_recorded(monkeypatch, md):
    _gpu(monkeypatch)
    assert gpu.configure_hw_transcoding(["plex", "jellyfin"]) == ""
    assert md["gpu"] == {"nvidia": False, "dri": False} and md["hw_transcode"] == ""
    from src.apps.loader import load_apps
    for key in ("plex", "jellyfin"):
        tpl = load_apps()[key].get_compose_template()
        assert "/dev/dri" not in tpl and "nvidia" not in tpl.lower()


def test_dri_is_enabled_headless_for_plex_and_jellyfin_only(monkeypatch, md):
    _gpu(monkeypatch, dri=True)
    assert gpu.configure_hw_transcoding(["sonarr"]) == ""        # neither app selected: nothing offered
    assert gpu.configure_hw_transcoding(["plex"]) == "dri"
    from src.apps.loader import load_apps
    apps = load_apps()
    for key in ("plex", "jellyfin"):
        assert "    devices:\n      - /dev/dri:/dev/dri\n" in apps[key].get_compose_template()
    assert "/dev/dri" not in apps["sonarr"].get_compose_template()


def test_nvidia_is_not_enabled_headless_but_is_offered_interactively(monkeypatch, md):
    _gpu(monkeypatch, nvidia=True)
    assert gpu.configure_hw_transcoding(["jellyfin"]) == ""
    monkeypatch.setenv("DS_HEADLESS", "false")
    asked = []
    monkeypatch.setattr(gpu, "safe_confirm", lambda msg, default=True: asked.append((msg, default)) or True)
    assert gpu.configure_hw_transcoding(["jellyfin"]) == "nvidia"
    assert asked and asked[0][1] is False and "NVIDIA Container Toolkit" in asked[0][0]
    from src.apps.loader import load_apps
    plex, jelly = load_apps()["plex"].get_compose_template(), load_apps()["jellyfin"].get_compose_template()
    for tpl in (plex, jelly):
        assert "    runtime: nvidia\n" in tpl
    assert "      - NVIDIA_VISIBLE_DEVICES=all\n" in plex
    assert "      NVIDIA_VISIBLE_DEVICES: all\n" in jelly


def test_declining_the_offer_keeps_it_off_and_no_offer_without_a_gpu(monkeypatch, md):
    _gpu(monkeypatch, dri=True)
    monkeypatch.setenv("DS_HEADLESS", "false")
    monkeypatch.setattr(gpu, "safe_confirm", lambda msg, default=True: False)
    assert gpu.configure_hw_transcoding(["plex"]) == ""
    _gpu(monkeypatch)
    monkeypatch.setattr(gpu, "safe_confirm", lambda *a, **k: pytest.fail("offered without a GPU"))
    assert gpu.configure_hw_transcoding(["plex"]) == ""


def test_templates_with_gpu_lines_are_valid_yaml(monkeypatch, md):
    from ruamel.yaml import YAML
    for kind in ({"dri": True}, {"nvidia": True}):
        md.clear()
        _gpu(monkeypatch, **kind)
        monkeypatch.setenv("DS_HEADLESS", "false")
        monkeypatch.setattr(gpu, "safe_confirm", lambda *a, **k: True)
        gpu.configure_hw_transcoding(["plex", "jellyfin"])
        from src.apps.loader import load_apps
        for key in ("plex", "jellyfin"):
            body = "x-environment: &default-tz-puid-pgid\n  TZ: a\nx-core: &common-keys-core\n  restart: always\nservices:\n"
            body += load_apps()[key].get_compose_template()
            doc = YAML(typ="safe").load(body)
            assert key in doc["services"]


# ---------------------------------------------------------------------- subnets

def test_next_free_subnet_skips_taken_ones():
    import ipaddress
    taken = [ipaddress.ip_network("192.168.89.0/24"), ipaddress.ip_network("192.168.90.0/24")]
    assert network.next_free_subnet("192.168.89.0/24", taken) == "192.168.91.0/24"
    assert network.next_free_subnet("192.168.89.0/24", []) == "192.168.89.0/24"


class NetDocker:
    """Scripted `docker network` answers on the subprocess boundary."""
    def __init__(self, existing=None, subnets=None, fail_create_on=()):
        self.existing = set(existing or [])
        self.subnets = subnets or {}          # network name -> subnet in use
        self.fail_create_on = set(fail_create_on)
        self.created = []

    def run(self, argv, *a, **k):
        assert argv[0] == "docker", argv
        args = argv[1:]
        rc, out, err = 0, "", ""
        if args[:2] == ["network", "ls"] and "-q" in args:
            out = "\n".join(self.subnets) + "\n"
        elif args[:2] == ["network", "ls"]:
            name = args[args.index("--filter") + 1].split("=^")[1].rstrip("$")
            out = name if name in self.existing else ""
        elif args[:2] == ["network", "inspect"]:
            out = " ".join(self.subnets[n] for n in args[2:] if n in self.subnets) + "\n"
        elif args[:2] == ["network", "create"]:
            subnet = args[3].split("=")[1]
            if subnet in self.fail_create_on:
                rc, err = 1, "Error response from daemon: Pool overlaps with other one on this address space"
            else:
                self.created.append((args[2], subnet))
        res = subprocess.CompletedProcess(argv, rc, out, err)
        if k.get("check") and rc:
            raise subprocess.CalledProcessError(rc, argv, out, err)
        return res


@pytest.fixture
def netdocker(monkeypatch):
    monkeypatch.delenv("TEST_MODE", raising=False)
    store = {}
    monkeypatch.setattr(network, "get_metadata", lambda: store)
    monkeypatch.setattr(network, "set_metadata", lambda m: None)
    def install(**kw):
        d = NetDocker(**kw)
        monkeypatch.setattr(network.subprocess, "run", d.run)
        return d, store
    return install


def test_headless_clash_picks_the_next_free_subnet_for_each_network(netdocker):
    d, store = netdocker(subnets={"lan_net": "192.168.89.0/24"})
    assert network.setup_networks() is True
    assert dict(d.created) == {"npm_proxy": "192.168.90.0/24", "media-internal": "192.168.91.0/24"}
    assert store["network_subnets"] == dict(d.created)
    assert network.network_ip("npm_proxy", 254) == "192.168.90.254"


def test_headless_retries_when_docker_reports_an_overlap_it_could_not_see(netdocker):
    d, store = netdocker(fail_create_on={"192.168.89.0/24"})
    assert network.setup_networks() is True
    assert dict(d.created)["npm_proxy"] == "192.168.90.0/24" or dict(d.created)["npm_proxy"] == "192.168.91.0/24"
    assert len({s for _, s in d.created}) == 2  # the two networks never share a subnet


def test_no_clash_keeps_the_preferred_subnets(netdocker):
    d, store = netdocker()
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.89.0/24", "media-internal": "192.168.90.0/24"}


def test_npm_plus_static_ip_follows_the_chosen_subnet(netdocker, monkeypatch):
    d, store = netdocker(subnets={"lan_net": "192.168.89.0/24"})
    network.setup_networks()
    monkeypatch.setattr("src.modules.network.get_metadata", lambda: store)
    from src.apps.loader import load_apps
    tpl = load_apps()["npm plus (+goaccess)"].get_compose_template()
    assert "ipv4_address: 192.168.90.254" in tpl and "__NPM_IP__" not in tpl


def test_interactive_clash_still_fails_instead_of_moving_on_its_own(netdocker, monkeypatch):
    monkeypatch.setenv("DS_HEADLESS", "false")
    d, store = netdocker(fail_create_on={"192.168.89.0/24"})
    def run(argv, *a, **k):
        if argv[1:3] == ["network", "create"] and argv[3].endswith("192.168.89.0/24"):
            raise subprocess.CalledProcessError(1, argv)
        return d.run(argv, *a, **k)
    monkeypatch.setattr(network.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="npm_proxy"):
        network.setup_networks()
