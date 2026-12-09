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
    def __init__(self, existing=None, subnets=None, fail_create_on=(), host=None):
        self.host = host or {}                # "ip route" / "ip addr" / "powershell" / "route" -> stdout
        self.existing = set(existing or [])
        self.subnets = subnets or {}          # network name -> subnet in use
        self.fail_create_on = set(fail_create_on)
        self.created = []
        self.create_attempts = []                 # every `network create`, failed ones too

    def run(self, argv, *a, **k):
        if argv[0] != "docker":                   # host probes: unlisted commands fail like a missing tool
            key = argv[0] + (" " + argv[2] if argv[0] == "ip" else "")
            if key not in self.host:
                raise subprocess.CalledProcessError(1, argv, "", "not available")
            return subprocess.CompletedProcess(argv, 0, self.host[key], "")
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
            self.create_attempts.append((args[2], subnet))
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


# ------------------------------------------------- host routes and existing networks

import json


def _linux(monkeypatch):
    monkeypatch.setattr(network.platform, "system", lambda: "Linux")


def test_linux_host_routes_and_interface_subnets_are_avoided(netdocker, monkeypatch):
    _linux(monkeypatch)
    routes = json.dumps([{"dst": "default", "gateway": "10.0.0.1"}, {"dst": "192.168.89.0/24", "dev": "eth0"},
                         {"dst": "192.168.90.7", "dev": "tun0"}])
    addrs = json.dumps([{"ifname": "eth0", "addr_info": [{"family": "inet", "local": "192.168.91.4", "prefixlen": 24},
                                                          {"family": "inet6", "local": "fe80::1", "prefixlen": 64}]}])
    d, store = netdocker(host={"ip route": routes, "ip addr": addrs})
    assert network.setup_networks() is True
    assert dict(d.created) == {"npm_proxy": "192.168.92.0/24", "media-internal": "192.168.93.0/24"}


def test_broad_host_routes_do_not_block_every_subnet(netdocker, monkeypatch):
    """A VPN's split default (0.0.0.0/1 + 128.0.0.0/1) or a 192.168.0.0/16 route steers traffic but
    leaves the preferred /24s usable; only the connected interface subnet counts."""
    _linux(monkeypatch)
    routes = json.dumps([{"dst": "default", "gateway": "192.168.1.1"}, {"dst": "0.0.0.0/1", "dev": "tun0"},
                         {"dst": "128.0.0.0/1", "dev": "tun0"}, {"dst": "192.168.0.0/16", "dev": "tun0"},
                         {"dst": "192.168.1.0/24", "dev": "eth0"}])
    addrs = json.dumps([{"ifname": "eth0", "addr_info": [{"family": "inet", "local": "192.168.1.5", "prefixlen": 24}]}])
    d, store = netdocker(host={"ip route": routes, "ip addr": addrs})
    assert network.setup_networks() is True
    assert dict(d.created) == {"npm_proxy": "192.168.89.0/24", "media-internal": "192.168.90.0/24"}


def test_a_connected_interface_subnet_counts_even_when_wider_than_a_24(netdocker, monkeypatch):
    _linux(monkeypatch)
    addrs = json.dumps([{"ifname": "eth0", "addr_info": [{"family": "inet", "local": "192.168.89.5", "prefixlen": 22}]}])
    d, store = netdocker(host={"ip route": "[]", "ip addr": addrs})
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.92.0/24", "media-internal": "192.168.93.0/24"}   # 192.168.88.0/22 skipped


def test_windows_broad_route_prefixes_are_ignored(netdocker, monkeypatch):
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    d, store = netdocker(host={"powershell": json.dumps(["0.0.0.0/1", "128.0.0.0/1", "192.168.0.0/16"])})
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.89.0/24", "media-internal": "192.168.90.0/24"}


def test_nothing_free_falls_back_to_the_configured_subnet_and_docker_decides(netdocker):
    d, store = netdocker(subnets={"big": "192.168.0.0/16"})   # every /24 near the preferred one looks taken
    assert network.setup_networks() is True
    assert dict(d.created) == {"npm_proxy": "192.168.89.0/24", "media-internal": "192.168.90.0/24"}


def test_nothing_free_and_docker_refuses_reports_the_docker_error(netdocker):
    d, store = netdocker(subnets={"big": "192.168.0.0/16"}, fail_create_on={"192.168.89.0/24"})
    with pytest.raises(RuntimeError, match="npm_proxy"):
        network.setup_networks()
    assert d.created == []
    # nothing looked free, so docker is asked once and its answer is final: no retry loop
    assert d.create_attempts == [("npm_proxy", "192.168.89.0/24")]


def test_a_failed_network_create_reports_dockers_stderr_in_the_error_and_the_log(netdocker, monkeypatch):
    logged = []
    monkeypatch.setattr(network, "write_log", lambda msg, level="INFO": logged.append((level, msg)))
    d, store = netdocker(subnets={"big": "192.168.0.0/16"}, fail_create_on={"192.168.89.0/24"})
    with pytest.raises(RuntimeError) as exc:
        network.setup_networks()
    assert "Pool overlaps with other one on this address space" in str(exc.value)
    assert any(level == "ERROR" and "Pool overlaps" in msg and "npm_proxy" in msg for level, msg in logged)


def test_a_non_clash_create_failure_is_not_retried(netdocker, monkeypatch):
    d, store = netdocker()
    orig = d.run
    def run(argv, *a, **k):
        if argv[1:3] == ["network", "create"]:
            d.create_attempts.append((argv[3], argv[4]))
            raise subprocess.CalledProcessError(1, argv, "", "Cannot connect to the Docker daemon")
        return orig(argv, *a, **k)
    monkeypatch.setattr(network.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="Cannot connect to the Docker daemon"):
        network.setup_networks()
    assert len(d.create_attempts) == 1


def test_windows_get_netroute_prefixes_are_avoided(netdocker, monkeypatch):
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    d, store = netdocker(host={"powershell": json.dumps(["0.0.0.0/0", "192.168.89.0/24", "127.0.0.0/8"])})
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.90.0/24", "media-internal": "192.168.91.0/24"}


def test_windows_route_print_is_the_fallback(netdocker, monkeypatch):
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    table = chr(10).join([
        "IPv4 Route Table",
        "  Network Destination        Netmask          Gateway       Interface  Metric",
        "          0.0.0.0          0.0.0.0      192.168.1.1   192.168.1.50     25",
        "     192.168.89.0    255.255.255.0         On-link    192.168.89.2    281",
    ])
    d, store = netdocker(host={"route": table})
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.90.0/24", "media-internal": "192.168.91.0/24"}


def test_unreadable_host_routes_keep_the_preferred_subnets(netdocker, monkeypatch):
    _linux(monkeypatch)
    d, store = netdocker(host={"ip route": "not json"})
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.89.0/24", "media-internal": "192.168.90.0/24"}


def test_existing_network_subnet_feeds_the_npm_static_ip(netdocker, monkeypatch):
    d, store = netdocker(existing=["npm_proxy", "media-internal"],
                         subnets={"npm_proxy": "192.168.91.0/24", "media-internal": "192.168.92.0/24"})
    monkeypatch.setattr(network, "set_metadata", lambda m: store.update(m))
    network.setup_networks()
    assert d.created == []
    assert store["network_subnets"] == {"npm_proxy": "192.168.91.0/24", "media-internal": "192.168.92.0/24"}
    assert network.network_ip("npm_proxy", 254) == "192.168.91.254"
    from src.apps.loader import load_apps
    tpl = load_apps()["npm plus (+goaccess)"].get_compose_template()
    assert "ipv4_address: 192.168.91.254" in tpl


# ---------------------------------------------- GUI-safe call and existing NVIDIA deployments

@pytest.fixture
def deploy_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    return tmp_path


def _existing_nvidia(deploy_dir, where="compose"):
    """where: "compose" = plex with `runtime: nvidia` (what this tool writes for NVIDIA);
    "legacy" = a pre-GPU-detection deployment: NVIDIA_VISIBLE_DEVICES=all everywhere, no runtime."""
    stack = deploy_dir / "stacks" / "media"
    stack.mkdir(parents=True)
    if where == "legacy":
        (deploy_dir / ".env").write_text("TZ=UTC\nNVIDIA_VISIBLE_DEVICES=all\n", encoding="utf-8")
        (stack / "docker-compose.yml").write_text(
            "services:\n  plex:\n    image: x\n    environment:\n      - NVIDIA_VISIBLE_DEVICES=all\n"
            "  other:\n    runtime: nvidia\n", encoding="utf-8")
    else:
        (stack / "docker-compose.yml").write_text(
            "services:\n  plex:\n    runtime: nvidia\n    environment:\n      - NVIDIA_VISIBLE_DEVICES=all\n",
            encoding="utf-8")


def test_interactive_false_never_prompts_even_when_ds_headless_is_unset(monkeypatch, md, deploy_dir):
    _gpu(monkeypatch, nvidia=True, dri=True)
    monkeypatch.setenv("DS_HEADLESS", "false")
    monkeypatch.delenv("DS_GUI_MODE", raising=False)
    monkeypatch.setattr(gpu, "safe_confirm", lambda *a, **k: pytest.fail("prompted"))
    assert gpu.configure_hw_transcoding(["plex"], interactive=False) == "dri"   # /dev/dri auto, NVIDIA off
    md.clear()
    _gpu(monkeypatch, nvidia=True)
    assert gpu.configure_hw_transcoding(["plex"], interactive=False) == ""


def test_existing_nvidia_plex_deployment_keeps_nvidia_headless(monkeypatch, md, deploy_dir):
    _existing_nvidia(deploy_dir)
    _gpu(monkeypatch, nvidia=True)
    monkeypatch.setenv("DS_HEADLESS", "true")
    assert gpu.configure_hw_transcoding(["plex"]) == "nvidia"


def test_nvidia_visible_devices_alone_is_not_proof_of_nvidia(monkeypatch, md, deploy_dir):
    """Old deployments always had NVIDIA_VISIBLE_DEVICES=all; only `runtime: nvidia` on plex/jellyfin counts
    (a runtime on some other service does not)."""
    _existing_nvidia(deploy_dir, "legacy")
    _gpu(monkeypatch, nvidia=True)
    monkeypatch.setenv("DS_HEADLESS", "true")
    assert gpu.had_nvidia_transcoding(str(deploy_dir)) is False
    assert gpu.configure_hw_transcoding(["plex"]) == ""


def test_metadata_hw_transcode_nvidia_counts_as_existing_nvidia(monkeypatch, md, deploy_dir):
    _gpu(monkeypatch, nvidia=True)
    md["hw_transcode"] = "nvidia"
    assert gpu.had_nvidia_transcoding(str(deploy_dir)) is True


def test_existing_nvidia_is_not_kept_without_nvidia_smi_or_a_fresh_folder(monkeypatch, md, deploy_dir):
    monkeypatch.setenv("DS_HEADLESS", "true")
    _gpu(monkeypatch, nvidia=True)
    assert gpu.configure_hw_transcoding(["plex"]) == ""              # nothing on disk
    _existing_nvidia(deploy_dir)
    md.clear()
    _gpu(monkeypatch, nvidia=False, dri=True)
    assert gpu.configure_hw_transcoding(["plex"]) == "dri"           # nvidia-smi gone: no NVIDIA


def test_existing_nvidia_becomes_the_interactive_default(monkeypatch, md, deploy_dir):
    _existing_nvidia(deploy_dir)
    _gpu(monkeypatch, nvidia=True)
    monkeypatch.setenv("DS_HEADLESS", "false")
    asked = []
    monkeypatch.setattr(gpu, "safe_confirm", lambda msg, default=True: asked.append(default) or True)
    assert gpu.configure_hw_transcoding(["plex"]) == "nvidia"
    assert asked == [True]


@pytest.mark.parametrize("text", ["services:\n  - plex\n", "services: plex\n", "services: 42\n", "services:\n"])
def test_malformed_compose_services_do_not_raise_and_later_files_still_count(monkeypatch, md, deploy_dir, text):
    """QC r3: `services:` as a list or a scalar raised AttributeError out of the preflight."""
    bad = deploy_dir / "stacks" / "a"
    bad.mkdir(parents=True)
    (bad / "docker-compose.yml").write_text(text, encoding="utf-8")
    assert gpu.had_nvidia_transcoding(str(deploy_dir)) is False
    good = deploy_dir / "stacks" / "b"
    good.mkdir(parents=True)
    (good / "docker-compose.yml").write_text("services:\n  plex:\n    runtime: nvidia\n", encoding="utf-8")
    assert gpu.had_nvidia_transcoding(str(deploy_dir)) is True


# ---------------------------------------- Windows: connected subnets count at any size (QC r3)

def _win_host(routes=(), addrs=()):
    """Get-NetRoute / Get-NetIPAddress output as the PowerShell command emits it."""
    return json.dumps({"routes": [{"p": p, "nh": nh} for p, nh in routes], "addrs": list(addrs)})


def test_windows_connected_interface_subnet_counts_even_when_wider_than_a_24(netdocker, monkeypatch):
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    host = _win_host(routes=[("0.0.0.0/0", "192.168.88.1"), ("192.168.88.0/22", "0.0.0.0"), ("192.168.88.10/32", "0.0.0.0")],
                     addrs=["192.168.88.10/22"])
    d, store = netdocker(host={"powershell": host})
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.92.0/24", "media-internal": "192.168.93.0/24"}   # 192.168.88.0/22 skipped, as on Linux


def test_windows_on_link_route_counts_without_an_address_entry(netdocker, monkeypatch):
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    d, store = netdocker(host={"powershell": _win_host(routes=[("192.168.88.0/22", "0.0.0.0")])})
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.92.0/24", "media-internal": "192.168.93.0/24"}


def test_windows_remote_routes_keep_the_24_cut_off(netdocker, monkeypatch):
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    host = _win_host(routes=[("0.0.0.0/1", "10.8.0.1"), ("128.0.0.0/1", "10.8.0.1"), ("192.168.0.0/16", "10.8.0.1"),
                             ("192.168.89.0/24", "10.8.0.1")], addrs=["192.168.1.5/24"])
    d, store = netdocker(host={"powershell": host})
    network.setup_networks()
    # the /16 via a gateway is ignored, the specific remote /24 is avoided
    assert dict(d.created) == {"npm_proxy": "192.168.90.0/24", "media-internal": "192.168.91.0/24"}


def test_windows_route_print_on_link_row_counts_at_any_size(netdocker, monkeypatch):
    monkeypatch.setattr(network.platform, "system", lambda: "Windows")
    table = chr(10).join([
        "IPv4 Route Table",
        "          0.0.0.0          0.0.0.0      192.168.1.1   192.168.1.50     25",
        "      192.168.0.0      255.255.0.0       10.8.0.1       10.8.0.6     35",
        "     192.168.88.0    255.255.252.0         On-link    192.168.88.2    281",
    ])
    d, store = netdocker(host={"route": table})
    network.setup_networks()
    assert dict(d.created) == {"npm_proxy": "192.168.92.0/24", "media-internal": "192.168.93.0/24"}
