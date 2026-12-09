import os
import sys
import shutil
import platform
import subprocess
import ctypes
import shlex
import threading
from src.utils.logger import write_log, console, write_step, safe_confirm
from src.utils.paths import get_clean_env

def is_admin() -> bool:
    if platform.system() == "Windows":
        try:
            return ctypes.windll.shell32.IsUserAnAdmin() != 0
        except Exception:
            return False
    else:
        return os.geteuid() == 0

def _is_headless() -> bool:
    return os.getenv("DS_HEADLESS") == "true"

def _should_auto_install() -> bool:
    """Answer-file mode's `auto_install: true` flag: allows headless runs to
    proceed through Docker/WSL2 install prompts instead of failing fast."""
    return os.getenv("AUTO_INSTALL") == "true"

RUNONCE_KEY = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
RUNONCE_VALUE_NAME = "DockerSetupResume"
RUNONCE_MAX_COMMAND = 260  # characters in a Run/RunOnce command line (Microsoft Learn: Run and RunOnce Registry Keys)

# Marker args added to a re-launched copy of this setup. They are plain sys.argv
# checks, like the other flags in dockersetup.py.
RESUMED_FLAG = "--resumed"      # started by a resume entry (RunOnce / systemd): never register another one
ELEVATED_FLAG = "--elevated"    # started by the UAC re-launch: never ask for elevation again
SG_REEXEC_ENV = "DS_SG_REEXEC"  # set in the `sg docker` child: never re-exec again

LINUX_RESUME_UNIT = "dockersetup-resume.service"


def _is_resumed() -> bool:
    return RESUMED_FLAG in sys.argv


def _self_argv() -> list:
    """Interpreter/exe plus script (when not a frozen exe) plus the current args."""
    argv = [sys.executable]
    if not getattr(sys, "frozen", False):
        argv.append(os.path.abspath(sys.argv[0]))
    return argv + sys.argv[1:]


def _resume_argv() -> list:
    """Command line for a resume entry: this setup with the same --config, as an
    absolute path (a RunOnce/systemd job does not start in the current directory),
    and the same --defaults, plus the --resumed marker."""
    argv = [sys.executable]
    if not getattr(sys, "frozen", False):
        argv.append(os.path.abspath(sys.argv[0]))
    if "--config" in sys.argv:
        idx = sys.argv.index("--config")
        if idx + 1 < len(sys.argv):
            argv += ["--config", os.path.abspath(sys.argv[idx + 1])]
    if "--defaults" in sys.argv:
        argv.append("--defaults")
    argv.append(RESUMED_FLAG)
    return argv


def _build_relaunch_command() -> str:
    """Builds the command line to relaunch this setup (frozen exe or python
    script) with the same --config argument, if one was passed."""
    return " ".join(f'"{a}"' if not a.startswith("--") else a for a in _resume_argv())

def register_runonce_resume() -> bool:
    """Registers a Windows RunOnce entry to relaunch this setup after the
    next logon, for use when a WSL2 install requires a reboot mid-setup."""
    if platform.system() != "Windows":
        return False
    try:
        import winreg
        cmd = _build_relaunch_command()
        if len(cmd) > RUNONCE_MAX_COMMAND:
            # Microsoft: a Run/RunOnce value is a command line no longer than 260 characters.
            write_log(
                f"Not registering a RunOnce resume entry: the command is {len(cmd)} characters and "
                f"RunOnce allows at most {RUNONCE_MAX_COMMAND}. After the reboot, re-run it by hand: {cmd}",
                level="WARN"
            )
            return False
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUNONCE_KEY, 0, winreg.KEY_WRITE)
        winreg.SetValueEx(key, RUNONCE_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        winreg.CloseKey(key)
        write_log(f"Registered RunOnce resume entry: {cmd}", level="INFO")
        return True
    except Exception as e:
        write_log(f"Failed to register RunOnce resume entry: {e}", level="WARN")
        return False

def clear_runonce_resume() -> None:
    """Removes the RunOnce resume entry, if present. Called on every
    successful preflight so a stale relaunch doesn't linger after setup
    completes normally."""
    if platform.system() != "Windows":
        return
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUNONCE_KEY, 0, winreg.KEY_WRITE)
        try:
            winreg.DeleteValue(key, RUNONCE_VALUE_NAME)
        except FileNotFoundError:
            pass
        winreg.CloseKey(key)
    except Exception as e:
        write_log(f"Failed to clear RunOnce resume entry: {e}", level="DEBUG")


def _systemd_quote(arg: str) -> str:
    """Quotes one ExecStart word (systemd.syntax: double quotes, C-style escapes;
    `%` and `$` are expanded by systemd unless doubled)."""
    arg = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{arg}"'


def _linux_resume_scope() -> tuple:
    """(unit path, systemctl base command, WantedBy target): a system unit when
    running as root, otherwise a per-user unit that starts with the user's manager."""
    if os.geteuid() == 0:
        return (os.path.join("/etc/systemd/system", LINUX_RESUME_UNIT), ["systemctl"], "multi-user.target")
    return (os.path.join(os.path.expanduser("~"), ".config", "systemd", "user", LINUX_RESUME_UNIT),
            ["systemctl", "--user"], "default.target")


def _linux_resume_unit_text(argv: list, unit_path: str, systemctl: list, wanted_by: str) -> str:
    exec_start = " ".join(_systemd_quote(a) for a in argv)
    disable = " ".join(systemctl + ["disable", LINUX_RESUME_UNIT])
    return (
        "[Unit]\n"
        "Description=DockerSetup resume after reboot (runs once, then removes itself)\n"
        "After=network-online.target docker.service\n"
        "Wants=network-online.target\n"
        "\n"
        "[Service]\n"
        # exec, not oneshot: a oneshot unit is "started" only when its process exits, and
        # multi-user.target is ordered After= the units it Wants=, so a long setup run would
        # hold back boot (systemd.service Type=, systemd.target Implicit Dependencies).
        "Type=exec\n"
        # Not a quoted word like the Exec lines: systemd takes the rest of the line as the
        # path and only expands specifiers in it, so just `%` needs doubling.
        f"WorkingDirectory={os.getcwd().replace('%', '%%')}\n"
        f"ExecStart={exec_start}\n"
        "# Runs whether or not the setup succeeded, so the unit never fires twice.\n"
        f"ExecStopPost=-/usr/bin/env {disable}\n"
        f"ExecStopPost=-/bin/rm -f {_systemd_quote(unit_path)}\n"
        "\n"
        "[Install]\n"
        f"WantedBy={wanted_by}\n"
    )


def register_linux_resume() -> bool:
    """Linux counterpart of register_runonce_resume: a run-once systemd unit that
    re-runs this setup with the same answer file once, then removes itself.
    Only for answer-file runs (a prompt-driven run cannot resume unattended)."""
    if platform.system() != "Linux":
        return False
    if "--config" not in sys.argv:
        write_log("Not registering a systemd resume unit: this run has no --config answer file.", level="DEBUG")
        return False
    try:
        unit_path, systemctl, wanted_by = _linux_resume_scope()
        os.makedirs(os.path.dirname(unit_path), exist_ok=True)
        with open(unit_path, "w", encoding="utf-8") as f:
            f.write(_linux_resume_unit_text(_resume_argv(), unit_path, systemctl, wanted_by))
        for cmd in (systemctl + ["daemon-reload"], systemctl + ["enable", LINUX_RESUME_UNIT]):
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if "--user" in systemctl:
            # A user manager only exists while the user is logged in (unless lingering is
            # enabled, which this setup deliberately leaves alone), so this is not a boot-time resume.
            when = ("It is a per-user unit: the resume runs at your next login, not at boot. "
                    "If nobody logs in after the reboot, re-run this setup by hand.")
        else:
            when = "It runs once at the next boot."
        write_log(f"Registered systemd resume unit: {unit_path}. {when}", level="INFO")
        return True
    except Exception as e:
        write_log(f"Failed to register systemd resume unit: {e}", level="WARN")
        return False


def clear_linux_resume() -> None:
    """Removes the systemd resume unit if it is present (normal completion)."""
    if platform.system() != "Linux":
        return
    try:
        unit_path, systemctl, _ = _linux_resume_scope()
        if not os.path.exists(unit_path):
            return
        subprocess.run(systemctl + ["disable", LINUX_RESUME_UNIT],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.remove(unit_path)
        subprocess.run(systemctl + ["daemon-reload"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        write_log(f"Failed to clear systemd resume unit: {e}", level="DEBUG")


def register_resume() -> bool:
    """Registers whichever resume mechanism this OS has (RunOnce / systemd).
    Refuses inside a run that was itself started by a resume entry, so a setup
    that keeps needing a reboot cannot loop."""
    if _is_resumed():
        write_log("This run was started by a resume entry; not registering another one.", level="WARN")
        return False
    if platform.system() == "Windows":
        return register_runonce_resume()
    return register_linux_resume()


def clear_resume() -> None:
    clear_runonce_resume()
    clear_linux_resume()


def _shell_execute_info_type():
    """SHELLEXECUTEINFOW (shellapi.h; field order per Microsoft Learn)."""
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),  # the DUMMYUNIONNAME (hIcon / hMonitor)
            ("hProcess", wintypes.HANDLE),
        ]

    return SHELLEXECUTEINFOW


SEE_MASK_NOCLOSEPROCESS = 0x00000040  # hProcess receives the process handle (caller closes it)
SEE_MASK_NOASYNC = 0x00000100         # finish before returning: this thread has no message loop
SW_SHOWNORMAL = 1
INFINITE = 0xFFFFFFFF


def relaunch_elevated():
    """Windows: re-launches this setup with the same arguments through the UAC
    consent prompt (ShellExecuteExW "runas" with SEE_MASK_NOCLOSEPROCESS), waits
    for the elevated copy to end and returns its exit code. None when the copy was
    not started (UAC declined/unavailable, or not Windows). The elevated copy gets
    its own console window: UAC cannot attach it to this one."""
    if platform.system() != "Windows":
        return None
    try:
        from ctypes import wintypes
        args = _self_argv()
        exe, params = args[0], args[1:]
        if ELEVATED_FLAG not in params:
            params.append(ELEVATED_FLAG)
        info_type = _shell_execute_info_type()
        info = info_type()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
        info.lpVerb = "runas"
        info.lpFile = exe
        info.lpParameters = subprocess.list2cmdline(params)
        info.lpDirectory = os.getcwd()
        info.nShow = SW_SHOWNORMAL
        shell32, kernel32 = ctypes.windll.shell32, ctypes.windll.kernel32
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(info_type)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            return None  # FALSE: a declined prompt (or any other failure to start)
        handle = info.hProcess
        if not handle:
            # Microsoft Learn: hProcess can be NULL although the call succeeded.
            write_log("The elevated copy was started but cannot be waited for.", level="WARN")
            return 0
        try:
            kernel32.WaitForSingleObject(handle, INFINITE)
            code = wintypes.DWORD(0)
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        finally:
            kernel32.CloseHandle(handle)
        return int(code.value)
    except Exception as e:
        write_log(f"UAC elevation failed: {e}", level="WARN")
        return None


def ensure_elevated() -> None:
    """Windows entry-point helper: when not Administrator, ask UAC to start an
    elevated copy, wait for it and end this process with its exit code. If the
    prompt is declined (or this is already the elevated copy) it returns, and
    run_system_preflight raises the usual "Administrative privileges required" error."""
    if platform.system() != "Windows" or is_admin() or ELEVATED_FLAG in sys.argv:
        return
    write_log("Not running as Administrator: requesting elevation (UAC prompt)...", level="INFO")
    code = relaunch_elevated()
    if code is not None:
        write_log(f"The elevated copy has finished (exit code {code}).", level="INFO")
        # It has its own window and its own "Press Enter" prompt; none from this one
        # (the env var is read by dockersetup.main()), which also cannot fail without a stdin.
        os.environ["DS_HEADLESS"] = "true"
        # Windows exit codes are unsigned 32-bit (e.g. 0xC0000005); sys.exit wants an int.
        sys.exit(code - 0x100000000 if code > 0x7FFFFFFF else code)
    write_log("Elevation was declined or is unavailable.", level="WARN")


def _parse_wsl_status(raw_bytes: bytes) -> str:
    """
    `wsl --status`/`wsl -l -v` emit UTF-16LE (with BOM) on most systems, but
    occasionally UTF-8. Decode defensively rather than assuming either.
    """
    for encoding in ("utf-16", "utf-8", "utf-8-sig", "cp1252"):
        try:
            text = raw_bytes.decode(encoding)
            if text.strip():
                return text
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw_bytes.decode("utf-8", errors="ignore")

def _check_wsl2_status() -> bool:
    """
    Returns True if WSL is installed and its default version is 2 (or no
    distros are registered but the WSL platform itself is present/capable).
    """
    wsl_cmd = shutil.which("wsl") or shutil.which("wsl.exe")
    if not wsl_cmd:
        return False
    try:
        proc = subprocess.run(
            ["wsl", "--status"],
            capture_output=True,
            env=get_clean_env()
        )
        if proc.returncode != 0:
            return False
        output = _parse_wsl_status(proc.stdout)
        if "Default Version: 2" in output or "Default Version: 2".replace(" ", "") in output.replace(" ", ""):
            return True
        # Some builds phrase it without the colon spacing or use localized text;
        # fall back to a loose check for a "2" following "Version"
        if "Version" in output and "2" in output:
            return True
        return False
    except Exception as e:
        write_log(f"Failed to query WSL status: {e}", level="DEBUG")
        return False

def _ensure_wsl2_ready() -> None:
    """
    Windows-only: Docker Desktop's default backend depends on WSL2. Verify it
    before touching Docker at all, since installing/starting Docker Desktop
    without WSL2 present just produces a confusing downstream failure.
    """
    if platform.system() != "Windows":
        return

    write_log("Checking WSL2 availability...", level="DEBUG")
    if _check_wsl2_status():
        write_log("WSL2 is available", level="DEBUG")
        return

    if _is_headless() and not _should_auto_install():
        raise RuntimeError(
            "WSL2 is not installed or not the default version. Docker Desktop requires it. "
            "Run 'wsl --install --no-distribution' and reboot, then re-run this setup. "
            "(Your answer file has 'auto_install: false'; remove that line to let the setup install it automatically.)"
        )

    write_log("WSL2 was not detected. Docker Desktop requires it to run on Windows.", level="WARN")
    if _is_headless():
        install = True  # auto_install mode: proceed without prompting
    else:
        install = safe_confirm("Install WSL2 now (wsl --install --no-distribution)?", default=True)
    if not install:
        raise RuntimeError(
            "WSL2 is required for Docker Desktop on Windows. Please install it manually "
            "('wsl --install --no-distribution') and re-run this setup."
        )

    try:
        ret = subprocess.run(
            ["wsl", "--install", "--no-distribution"],
            env=get_clean_env()
        )
    except FileNotFoundError:
        raise RuntimeError(
            "The 'wsl' command was not found. Please enable the Windows Subsystem for Linux "
            "feature manually via 'Turn Windows features on or off', reboot, and re-run this setup."
        )

    if ret.returncode != 0:
        raise RuntimeError(
            "WSL2 installation command failed. Please run 'wsl --install --no-distribution' "
            "manually as Administrator, reboot, and re-run this setup."
        )

    write_log(
        "WSL2 installation was triggered. Your computer must be REBOOTED before continuing. "
        "Please reboot now, then re-run this setup.",
        level="WARN"
    )

    do_resume = False
    if _is_resumed():
        write_log("This run was started by a resume entry and still needs a reboot; "
                  "not registering another one.", level="WARN")
    elif _is_headless():
        do_resume = _should_auto_install()
    else:
        do_resume = safe_confirm(
            "Register this setup to automatically resume after your next reboot/login?",
            default=True
        )
    if do_resume:
        if register_runonce_resume():
            write_log(
                "Resume entry registered under HKCU RunOnce. Setup will automatically "
                "relaunch after your next login.",
                level="INFO"
            )

    raise RuntimeError("A reboot is required to finish installing WSL2. Please reboot and re-run this setup.")

def _offer_docker_install_windows() -> bool:
    """
    Offers to install Docker Desktop via winget, mirroring the winget
    invocation pattern used for Git in src/utils/updater.py. Returns True if
    Docker was newly installed (caller should re-check availability).
    """
    if _is_headless() and not _should_auto_install():
        return False

    if not shutil.which("winget"):
        write_log(
            "winget was not found, so Docker Desktop cannot be auto-installed. "
            "Please install winget (App Installer) from the Microsoft Store, "
            "or download Docker Desktop manually from https://www.docker.com/products/docker-desktop/",
            level="WARN"
        )
        return False

    if _is_headless():
        install = True
    else:
        install = safe_confirm("Docker was not found. Install Docker Desktop now via winget?", default=True)
    if not install:
        return False

    console.print("Installing Docker Desktop via winget...", style="grey50")
    ret = subprocess.run(
        [
            "winget", "install",
            "-e", "--id", "Docker.DockerDesktop",
            "--accept-source-agreements",
            "--accept-package-agreements"
        ],
        env=get_clean_env()
    )
    if ret.returncode != 0:
        write_log(
            "Winget install of Docker Desktop failed. Please install it manually from "
            "https://www.docker.com/products/docker-desktop/",
            level="ERROR"
        )
        return False

    write_log(
        "Docker Desktop was installed. It requires a first-run/logout-login before its daemon "
        "is available: please log out and back in (or reboot), start Docker Desktop once to "
        "complete its setup, then re-run this setup.",
        level="WARN"
    )
    return True

def _detect_linux_distro() -> str:
    try:
        with open("/etc/os-release", "r", encoding="utf-8") as f:
            content = f.read()
        info = {}
        for line in content.splitlines():
            if "=" in line:
                k, _, v = line.partition("=")
                info[k.strip()] = v.strip().strip('"')
        return info.get("ID", "").lower()
    except Exception:
        return ""

# Set once `usermod -aG docker` succeeded in this run; the session's own groups
# do not include it yet, see _continue_with_docker_group.
_DOCKER_GROUP_ADDED = False


def _continue_with_docker_group() -> None:
    """Linux: after `usermod -aG docker <user>` this process cannot use the
    docker socket until a new login. Instead of asking for a re-login, re-run
    this same command under the new group with `sg docker -c ...`, wait for it
    and exit with its status. Does nothing when the group was not just added,
    when running as root, or inside the re-run itself. When `sg` is missing (or
    on a non-main thread, e.g. the GUI worker) it stops with the old advice,
    and registers a resume entry first for an unattended run."""
    if not _DOCKER_GROUP_ADDED or os.geteuid() == 0 or os.getenv(SG_REEXEC_ENV) == "1":
        return
    sg = shutil.which("sg")
    if sg and threading.current_thread() is threading.main_thread():
        write_log("Continuing this run under the new 'docker' group (sg docker)...", level="INFO")
        env = dict(os.environ)
        env[SG_REEXEC_ENV] = "1"
        rc = subprocess.run([sg, "docker", "-c", shlex.join(_self_argv())], env=env).returncode
        # The re-run already showed its own "Press Enter to close this window" prompt, so end
        # this (parent) process without a second one; the env var is read by dockersetup.main().
        os.environ["DS_HEADLESS"] = "true"
        # subprocess reports death by signal N as -N; exit like a shell does (128 + N).
        raise SystemExit(128 - rc if rc < 0 else rc)
    if _is_headless() and _should_auto_install():
        register_resume()
    raise RuntimeError(
        "The current user was added to the 'docker' group, but this session cannot use it yet "
        "and 'sg' is not available here. Please log out and back in (or reboot), then re-run this setup."
    )


def _offer_docker_install_linux() -> bool:
    if _is_headless() and not _should_auto_install():
        return False

    distro = _detect_linux_distro()
    downloader = None
    if shutil.which("curl"):
        downloader = "curl"
    elif shutil.which("wget"):
        downloader = "wget"

    if not downloader:
        write_log(
            "Neither curl nor wget is available to fetch the Docker install script. "
            "Please install Docker manually: see https://docs.docker.com/engine/install/"
            + (f" ({distro})" if distro else ""),
            level="WARN"
        )
        return False

    if _is_headless():
        install = True
    else:
        install = safe_confirm(
            "Docker was not found. Install it now via the official get.docker.com script?",
            default=True
        )
    if not install:
        return False

    import tempfile
    # Private 0700 directory: a fixed world-writable /tmp path could be pre-created or swapped
    # by another local user before the script is run as root.
    script_dir = tempfile.mkdtemp(prefix="dockersetup-")
    script_path = os.path.join(script_dir, "get-docker.sh")

    try:
        console.print("Downloading Docker install script...", style="grey50")
        if downloader == "curl":
            subprocess.run(["curl", "-fsSL", "https://get.docker.com", "-o", script_path], check=True, env=get_clean_env())
        else:
            subprocess.run(["wget", "-qO", script_path, "https://get.docker.com"], check=True, env=get_clean_env())

        console.print("Running Docker install script...", style="grey50")
        sh_cmd = ["sh", script_path]
        if os.geteuid() != 0:
            sh_cmd = ["sudo"] + sh_cmd
        ret = subprocess.run(sh_cmd, env=get_clean_env())
        if ret.returncode != 0:
            write_log("Docker install script failed. Please install Docker manually.", level="ERROR")
            return False

        user = os.getenv("SUDO_USER") or os.getenv("USER")
        if user:
            usermod_cmd = ["usermod", "-aG", "docker", user]
            if os.geteuid() != 0:
                usermod_cmd = ["sudo"] + usermod_cmd
            ret = subprocess.run(usermod_cmd, env=get_clean_env())
            if ret.returncode == 0:
                global _DOCKER_GROUP_ADDED
                _DOCKER_GROUP_ADDED = True
                write_log(
                    f"Added '{user}' to the docker group. This run continues under that group "
                    "(sg docker); a new login is only needed for other terminals.",
                    level="INFO"
                )
            else:
                write_log(
                    f"Could not add '{user}' to the docker group (usermod exit {ret.returncode}). "
                    "Add the user manually and log out and back in, then re-run this setup.",
                    level="WARN"
                )
        return True
    except Exception as e:
        write_log(f"Docker install script failed: {e}", level="ERROR")
        return False
    finally:
        shutil.rmtree(script_dir, ignore_errors=True)

def _offer_compose_plugin_install_linux() -> bool:
    if _is_headless() and not _should_auto_install():
        return False

    if _is_headless():
        install = True
    else:
        install = safe_confirm(
            "Docker Compose V2 plugin was not found. Install it now via your package manager?",
            default=True
        )
    if not install:
        return False

    pkg_cmd = None
    if shutil.which("apt-get") or shutil.which("apt"):
        apt_bin = shutil.which("apt-get") or "apt-get"
        pkg_cmd = [["apt-get", "update"], [apt_bin, "install", "-y", "docker-compose-plugin"]]
    elif shutil.which("dnf"):
        pkg_cmd = [["dnf", "install", "-y", "docker-compose-plugin"]]
    elif shutil.which("pacman"):
        pkg_cmd = [["pacman", "-Sy", "--noconfirm", "docker-compose-plugin"]]

    if not pkg_cmd:
        write_log(
            "No supported package manager (apt/dnf/pacman) was detected. Please install the "
            "Docker Compose plugin manually: see https://docs.docker.com/compose/install/linux/",
            level="WARN"
        )
        return False

    try:
        for cmd in pkg_cmd:
            full_cmd = cmd if os.geteuid() == 0 else ["sudo"] + cmd
            ret = subprocess.run(full_cmd, env=get_clean_env())
            if ret.returncode != 0:
                write_log("Package manager install of docker-compose-plugin failed.", level="ERROR")
                return False
        write_log("Docker Compose plugin installed.", level="DEBUG")
        return True
    except Exception as e:
        write_log(f"Failed to install Docker Compose plugin: {e}", level="ERROR")
        return False

def run_system_preflight() -> bool:
    write_step("Running system preflight checks")

    if os.getenv("TEST_MODE") == "true":
        write_log("[TEST] Bypassing System Preflight Checks", level="WARN")
        return True

    # 1. Python Version Check
    py_major, py_minor = sys.version_info.major, sys.version_info.minor
    if py_major < 3 or (py_major == 3 and py_minor < 10):
        raise RuntimeError(f"Python 3.10 or higher is required. You are running version {sys.version}.")
    write_log(f"Python version compatible ({sys.version.split()[0]})", level="DEBUG")

    # 2. Administrative Privileges
    if platform.system() == "Windows":
        if not is_admin():
            raise PermissionError(
                "Administrative privileges required. Please restart this script as Administrator "
                "(the UAC prompt was declined or could not be shown)."
            )
        write_log("Running as Administrator", level="DEBUG")
    else:
        write_log("Privilege checks passed", level="DEBUG")

    # 3. WSL2 Availability (Windows only, must precede Docker checks)
    _ensure_wsl2_ready()

    # 4. Docker Availability (Stage 1: Installed)
    docker_cmd = shutil.which("docker")
    if not docker_cmd:
        installed = False
        if platform.system() == "Windows":
            installed = _offer_docker_install_windows()
        else:
            installed = _offer_docker_install_linux()

        if not installed:
            raise FileNotFoundError("Docker not found. Please install Docker and ensure it is in your system PATH.")

        docker_cmd = shutil.which("docker")
        if not docker_cmd:
            # Unattended: pick the run up again after the next login/reboot instead of
            # leaving the user to remember to start it.
            if _is_headless() and _should_auto_install():
                register_resume()
            raise FileNotFoundError(
                "Docker was installed but is not yet available on PATH. Please log out and back in "
                "(or reboot), then re-run this setup."
            )
        if platform.system() != "Windows":
            _continue_with_docker_group()

    try:
        docker_version = subprocess.check_output(
            ["docker", "--version"],
            text=True,
            stderr=subprocess.DEVNULL,
            env=get_clean_env()
        ).strip()
        write_log(f"{docker_version} detected", level="DEBUG")
    except Exception:
        raise RuntimeError("Docker binary exists but '--version' failed. Your Docker installation may be corrupted.")

    # 4. Docker Daemon Status (Stage 2: Running)
    daemon_running = False
    try:
        # docker info requires the daemon to be responsive
        subprocess.run(
            ["docker", "info"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=get_clean_env()
        )
        daemon_running = True
        write_log("Docker daemon is running", level="DEBUG")
    except subprocess.CalledProcessError:
        daemon_running = False

    # Auto-start logic if installed but not running
    if not daemon_running:
        if os.getenv("TEST_MODE") == "true" or (_is_headless() and not _should_auto_install()):
            raise RuntimeError("Docker daemon is offline. (Auto-start disabled in test/headless mode).")

        write_log("Docker daemon is offline. Attempting to start it...", level="WARN")
        
        start_attempted = False
        if platform.system() == "Windows":
            import winreg
            try:
                # Query registry for Docker Desktop path
                key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Docker Inc.\Docker\1.0")
                app_path, _ = winreg.QueryValueEx(key, "AppPath")
                winreg.CloseKey(key)
                
                if os.path.exists(app_path):
                    # Launch in background
                    subprocess.Popen([app_path], creationflags=subprocess.CREATE_NO_WINDOW)
                    start_attempted = True
            except Exception as e:
                write_log(f"Could not find Docker Desktop in registry: {e}", level="DEBUG")
        else:
            # Linux fallbacks
            try:
                if "/snap/bin/docker" in docker_cmd:
                    subprocess.run(["snap", "start", "docker"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    # Try systemd first, then service
                    try:
                        subprocess.run(["systemctl", "start", "docker"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except subprocess.CalledProcessError:
                        subprocess.run(["service", "docker", "start"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                start_attempted = True
            except Exception as e:
                write_log(f"Failed to auto-start Linux Docker daemon: {e}", level="DEBUG")

        if not start_attempted:
            raise RuntimeError("Docker is not running and could not be started automatically. Please start Docker manually.")

        # Polling loop (max 60 seconds)
        import time
        console.print("Waiting for Docker daemon to initialize... ", end="", style="white")
        sys.stdout.flush()
        
        timeout = 60
        start_time = time.time()
        while (time.time() - start_time) < timeout:
            try:
                subprocess.run(
                    ["docker", "info"],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=get_clean_env()
                )
                console.print("[OK]", style="green")
                daemon_running = True
                break
            except subprocess.CalledProcessError:
                console.print(".", end="")
                sys.stdout.flush()
                time.sleep(3)

        if not daemon_running:
            console.print("[TIMEOUT]", style="bold red")
            raise RuntimeError("Docker daemon took too long to start. Please check Docker for errors.")

    # 5. Docker Compose V2 Checks
    try:
        compose_proc = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
            text=True,
            env=get_clean_env()
        )
        compose_ok = compose_proc.returncode == 0
    except Exception:
        compose_ok = False

    if not compose_ok:
        if platform.system() != "Windows" and _offer_compose_plugin_install_linux():
            try:
                compose_proc = subprocess.run(
                    ["docker", "compose", "version"],
                    capture_output=True,
                    text=True,
                    env=get_clean_env()
                )
                compose_ok = compose_proc.returncode == 0
            except Exception:
                compose_ok = False

        if not compose_ok:
            raise RuntimeError("Docker Compose V2 check failed. Make sure 'docker compose' is installed.")

    write_log("Docker Compose V2 active", level="DEBUG")

    # 5. Security Utilities check
    if platform.system() == "Windows":
        if not shutil.which("icacls.exe"):
            write_log("icacls.exe not found. .env file permissions cannot be hardened.", level="WARN")
    
    # 6. Long Path Support (Windows Registry)
    if platform.system() == "Windows":
        write_log("Checking Long Path support...", level="DEBUG")
        import winreg
        registry_path = r"System\CurrentControlSet\Control\FileSystem"
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, registry_path, 0, winreg.KEY_READ | winreg.KEY_WRITE)
            value, _ = winreg.QueryValueEx(key, "LongPathsEnabled")
            if value != 1:
                try:
                    winreg.SetValueEx(key, "LongPathsEnabled", 0, winreg.REG_DWORD, 1)
                    write_log("Long Path support enabled in registry", level="DEBUG")
                except Exception:
                    write_log("Failed to enable Long Paths in Registry. Please enable manually if needed.", level="WARN")
            else:
                write_log("Long Path support active", level="DEBUG")
            winreg.CloseKey(key)
        except Exception as e:
            write_log(f"Failed to query/write Long Paths Registry settings: {str(e)}", level="WARN")

    clear_resume()
    console.print("[✓] System preflight checks completed", style="green")
    return True
