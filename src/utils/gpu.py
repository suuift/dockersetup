"""GPU detection and the hardware-transcoding choice for Plex and Jellyfin.

Detection is recorded in the deployment metadata (`gpu`); hardware transcoding
is only offered, and only written into the compose files, when a GPU was found
(`hw_transcode`: "dri", "nvidia" or ""). The compose settings are the
linuxserver.io convention (Intel/AMD: `/dev/dri` device; NVIDIA: `runtime:
nvidia` with `NVIDIA_VISIBLE_DEVICES=all`, which needs the NVIDIA Container
Toolkit on the host). Not checked against the official docs in this session.
"""
import glob
import os
import shutil

from ruamel.yaml import YAML

from src.utils.logger import write_log, console, safe_confirm
from src.utils.paths import get_deploy_dir
from src.utils.state import get_metadata, set_metadata

HW_TRANSCODE_APPS = {"plex", "jellyfin"}


def detect_gpu() -> dict:
    """{"nvidia": nvidia-smi is on PATH, "dri": /dev/dri exists (Linux)}."""
    return {
        "nvidia": bool(shutil.which("nvidia-smi")),
        "dri": os.name != "nt" and os.path.isdir("/dev/dri"),
    }


def had_nvidia_transcoding(deploy_dir: str = None) -> bool:
    """True when an earlier run of this tool set Plex/Jellyfin up with NVIDIA:
    the metadata says `hw_transcode` is "nvidia", or a compose file in the
    deployment gives the plex/jellyfin service `runtime: nvidia`.
    `NVIDIA_VISIBLE_DEVICES` is NOT proof: older versions wrote it into every
    Plex/Jellyfin deployment, with or without a GPU."""
    if get_metadata().get("hw_transcode") == "nvidia":
        return True
    deploy_dir = deploy_dir or get_deploy_dir()
    for path in glob.glob(os.path.join(deploy_dir, "stacks", "*", "docker-compose.y*ml")):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                doc = YAML(typ="safe").load(f)
        except Exception:
            continue
        services = doc.get("services") if isinstance(doc, dict) else None
        if not isinstance(services, dict):
            continue  # malformed compose (services a list or a string): nothing to read here
        for name, service in services.items():
            if (str(name).lower() in HW_TRANSCODE_APPS and isinstance(service, dict)
                    and str(service.get("runtime", "")).lower() == "nvidia"):
                return True
    return False


def configure_hw_transcoding(selected_services, interactive: bool = None) -> str:
    """Record the detected GPU and decide hardware transcoding for Plex/Jellyfin.

    Only asks (interactive CLI) when Plex or Jellyfin is selected and a GPU was
    found. Without a prompt (headless, answer file, and the GUI deploy, which
    calls this itself with interactive=False before building the compose files)
    an Intel/AMD `/dev/dri` device is enabled, since mapping a device that
    exists is harmless; NVIDIA is left off because the container fails to start
    if the NVIDIA Container Toolkit is missing, except for an existing
    deployment whose compose file already has `runtime: nvidia` for plex/jellyfin
    (or whose metadata says nvidia) while nvidia-smi is present (it already ran with NVIDIA; dropping it would be a
    regression). `interactive` defaults to "not DS_HEADLESS and not DS_GUI_MODE".
    Returns "dri", "nvidia" or "" and stores it in the metadata as `hw_transcode`."""
    metadata = get_metadata()
    gpu = detect_gpu()
    metadata["gpu"] = gpu
    choice = ""
    if set(selected_services or []) & HW_TRANSCODE_APPS and (gpu["dri"] or gpu["nvidia"]):
        previous = metadata.get("hw_transcode")
        if previous in ("dri", "nvidia") and gpu[previous]:
            choice = previous  # decided on an earlier run and still valid
        else:
            prompt = interactive if interactive is not None else (
                os.getenv("DS_HEADLESS") != "true" and os.getenv("DS_GUI_MODE") != "true")
            keep_nvidia = gpu["nvidia"] and had_nvidia_transcoding()
            if keep_nvidia and not prompt:
                choice = "nvidia"
                write_log("Existing deployment already uses NVIDIA for Plex/Jellyfin and nvidia-smi is present: "
                          "keeping NVIDIA hardware transcoding.", level="INFO")
            elif gpu["dri"]:
                found = "an Intel/AMD GPU (/dev/dri)"
                if not prompt or safe_confirm(f"{found} was detected. Enable hardware transcoding for Plex/Jellyfin?", default=True):
                    choice = "dri"
            else:
                found = "an NVIDIA GPU (nvidia-smi)"
                if prompt and safe_confirm(
                        f"{found} was detected. Enable hardware transcoding for Plex/Jellyfin? "
                        "This needs the NVIDIA Container Toolkit installed on the host.", default=keep_nvidia):
                    choice = "nvidia"
                elif not prompt:
                    write_log(f"{found} detected; hardware transcoding stays off in unattended mode "
                              "(the NVIDIA Container Toolkit cannot be verified).", level="INFO")
        if choice:
            console.print(f"[i] Hardware transcoding enabled for Plex/Jellyfin ({choice}).", style="green")
    metadata["hw_transcode"] = choice
    set_metadata(metadata)
    return choice


def apply_hw_transcoding(template: str, env_anchor: str, env_line: str) -> str:
    """Add the GPU settings chosen at preflight to a Plex/Jellyfin compose block.
    Without a choice the template is returned unchanged."""
    choice = get_metadata().get("hw_transcode")
    if choice == "dri":
        return template + "    devices:\n      - /dev/dri:/dev/dri\n"
    if choice == "nvidia":
        return template.replace(env_anchor, env_anchor + env_line, 1) + "    runtime: nvidia\n"
    return template
