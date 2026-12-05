"""Run scripts/gui_smoke.py on a private, invisible Win32 desktop.

    <venv>/Scripts/python.exe scripts/gui_smoke_hidden.py [gui_smoke.py args]

Creates the desktop "dockersetup-smoke" (CreateDesktopW; it is never switched
to, so it is not shown anywhere), starts gui_smoke.py on it via
CreateProcessW with STARTUPINFO.lpDesktop set, waits (with a timeout), then
closes the desktop. Windows only, ctypes only. If any step fails it exits
non-zero; it never falls back to the user's desktop.

The child runs inside a Job Object with KILL_ON_JOB_CLOSE, so a timeout or
the launcher exiting (even abnormally) kills the whole process tree
(cmd.exe and the python processes under it), not just cmd.exe.

Options (consumed here, not forwarded): --timeout SECONDS (default 300).

Output: C:/dev/scratch/gui-smoke/<timestamp>/ (PNG per page, summary.txt,
run.log). Exit code is gui_smoke.py's.
"""

import ctypes
import os
import sys
from ctypes import wintypes
from datetime import datetime

DESKTOP_NAME = "dockersetup-smoke"
OUT_ROOT = r"C:\dev\scratch\gui-smoke"
TIMEOUT_S = 300
GENERIC_ALL = 0x10000000
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
WAIT_TIMEOUT = 0x102
INFINITE_FAIL = 99


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def fail(msg, code=2):
    print(f"gui_smoke_hidden: {msg}", file=sys.stderr)
    sys.exit(code)


def main(argv):
    if sys.platform != "win32":
        fail("Windows only (hidden Win32 desktop); refusing to run on a visible display")

    # the child's log tail can hold non-cp1252 characters; never die printing it
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    args = list(argv)
    timeout_s = TIMEOUT_S
    if "--timeout" in args:
        i = args.index("--timeout")
        timeout_s = float(args[i + 1])
        del args[i:i + 2]
    if "--out" in args:
        run_dir = os.path.abspath(args[args.index("--out") + 1])
    else:
        run_dir = os.path.join(OUT_ROOT, datetime.now().strftime("%Y%m%d-%H%M%S"))
        args += ["--out", run_dir]
    os.makedirs(run_dir, exist_ok=True)

    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    u32.CreateDesktopW.restype = wintypes.HANDLE
    u32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    u32.CloseDesktop.argtypes = [wintypes.HANDLE]
    k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                   wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                   ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.ResumeThread.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    # Job Object: closing its last handle (launcher exit/crash) or terminating it
    # (timeout) kills cmd.exe AND every python process it started.
    job = k32.CreateJobObjectW(None, None)
    if not job:
        fail(f"CreateJobObjectW failed (error {k32.GetLastError()})", 6)
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info),
                                       ctypes.sizeof(info)):
        fail(f"SetInformationJobObject failed (error {k32.GetLastError()})", 6)

    desktop = u32.CreateDesktopW(DESKTOP_NAME, None, None, 0, GENERIC_ALL, None)
    if not desktop:
        fail(f"CreateDesktopW failed (error {ctypes.get_last_error() or k32.GetLastError()})", 3)

    env = dict(os.environ, GUI_SMOKE_HIDDEN="1", PYTHONIOENCODING="utf-8")
    env_block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in env.items()) + "\0")

    log_path = os.path.join(run_dir, "run.log")
    quoted = " ".join('"' + a + '"' for a in [sys.executable, os.path.join(repo, "scripts", "gui_smoke.py"), *args])
    # cmd /c so the child's output lands in run.log; no console window is created
    cmdline = ctypes.create_unicode_buffer(f'cmd.exe /c "{quoted} > "{log_path}" 2>&1"')

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    si.lpDesktop = f"WinSta0\\{DESKTOP_NAME}"
    pi = PROCESS_INFORMATION()
    code = INFINITE_FAIL
    try:
        # suspended, so the job owns the process before it can spawn children
        ok = k32.CreateProcessW(None, cmdline, None, None, False,
                                CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED,
                                env_block, repo, ctypes.byref(si), ctypes.byref(pi))
        if not ok:
            fail(f"CreateProcessW failed (error {k32.GetLastError()})", 4)
        if not k32.AssignProcessToJobObject(job, pi.hProcess):
            k32.TerminateProcess(pi.hProcess, 1)
            fail(f"AssignProcessToJobObject failed (error {k32.GetLastError()})", 6)
        k32.ResumeThread(pi.hThread)
        if k32.WaitForSingleObject(pi.hProcess, int(timeout_s * 1000)) == WAIT_TIMEOUT:
            k32.TerminateJobObject(job, 124)  # whole tree, not just cmd.exe
            k32.WaitForSingleObject(pi.hProcess, 10000)
            print(f"gui_smoke_hidden: timed out after {timeout_s:g}s, process tree terminated", file=sys.stderr)
        exit_code = wintypes.DWORD()
        k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(exit_code))
        code = exit_code.value
        k32.CloseHandle(pi.hProcess)
        k32.CloseHandle(pi.hThread)
    finally:
        k32.CloseHandle(job)  # KILL_ON_JOB_CLOSE: nothing may outlive the launcher
        if not u32.CloseDesktop(desktop):
            print("gui_smoke_hidden: CloseDesktop failed (windows still open on it?)", file=sys.stderr)
            code = code or 5

    print(f"gui_smoke_hidden: exit {code}; output in {run_dir}")
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            tail = f.read().splitlines()[-8:]
        print("\n".join(tail))
    except OSError:
        pass
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
