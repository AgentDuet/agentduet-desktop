"""Starting, stopping and inspecting the daemon — from anywhere, including when it is dead.

WHY THIS IS SEPARATE FROM tools.py

`tools.py` is the SECRETARY registry: what the agent knows and may do. This is about the
process that runs it. Different power, and worth keeping visibly apart — starting a process
and making it persistent is not the same authority as reading the owner's knowledge and
replying as them.

WHY IT MATTERS MORE THAN IT LOOKS

On 2026-08-03 the daemon stopped and nobody noticed for twelve minutes. The log ends cleanly on
`inbound is live`; the window had been closed. It was found by accident while checking something
unrelated. With no owner interface, an assistant asking these questions is the ONLY way anyone
learns the secretary is off the air — and "stopped" is indistinguishable from "nobody called".

WHY THE DAEMON MUST OUTLIVE ITS CALLER

`service_start` is invoked from an MCP server that the host spawned and will kill when the
session ends. A child of that would die with it. So the daemon is started fully detached, in
its own session, with its output going to a file — not inherited pipes, which would also tie it
to the parent.
"""

import logging
import os
import pathlib
import shlex
import signal
import subprocess
import sys
import time
from datetime import datetime

from . import paths

logger = logging.getLogger("dduet.service")

PIDFILE = paths.RUN / "secretary.pid"
LOGFILE = paths.RUN / "daemon.log"

#: SIGKILL does not exist on Windows — `signal.SIGKILL` raises AttributeError there, so the old
#: stop path crashed rather than escalating. On Windows os.kill() with any non-CTRL signal calls
#: TerminateProcess, which is already the forceful option, so SIGTERM is the right fallback.
FORCE = getattr(signal, "SIGKILL", signal.SIGTERM)

#: How long to wait for a graceful exit before forcing. SIGTERM is caught somewhere in the async
#: stack and does not always exit, so this is a real wait, not a formality.
GRACE_SECONDS = 10


def _windows_executable(pid: int) -> pathlib.Path | None:
    """Query the process image without signalling it. On Windows even kill(pid, 0) terminates."""
    import ctypes
    from ctypes import wintypes

    if pid <= 0:
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return pathlib.Path(buf.value)
        return None
    finally:
        kernel.CloseHandle(handle)


def _alive(pid: int) -> bool:
    """Running, and not a corpse waiting to be reaped.

    `os.kill(pid, 0)` succeeds on a ZOMBIE, which is how `service_stop` came to report "it
    ignored both signals" about a process it had just killed — SIGKILL cannot be ignored. The
    daemon is spawned by the mcp server and stays its child, so between exiting and the parent
    reaping it there is a window where the pid still answers.
    """
    if sys.platform == "win32":
        return _windows_executable(pid) is not None
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return False
    # Linux: state is the third field of /proc/<pid>/stat, after a comm that may contain spaces.
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
        return stat[stat.rindex(")") + 2] != "Z"
    except (OSError, ValueError, IndexError):
        pass
    # No procfs (macOS): ask ps. If that is unavailable too, fall back to "it answered".
    try:
        out = subprocess.run(["ps", "-o", "state=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5)
        return not out.stdout.strip().startswith("Z")
    except (OSError, subprocess.SubprocessError):
        return True


def _is_ours(pid: int) -> bool:
    """Is this pid our daemon, or a REUSED number now owned by something else?

    Found on 2026-08-04: the pid file held 11802, that pid had been recycled by the OS to a
    Claude Code process, and `status` reported "RUNNING — pid 11802" while nothing was serving and
    nobody outside could reach the secretary. Worse than the twelve-minute outage this module was
    written for, because it reported healthy.

    Worse still, `service_stop` would have sent SIGTERM — then SIGKILL — to an unrelated program.
    A stale pid file is ordinary; killing someone else's process because of one is not.

    Matched on ARGV, not on a substring of the whole command line. "dduet" anywhere in the line is
    far too loose: a shell, an editor or a grep run inside the source directory has the project
    path in its arguments, and the first version of this check duly identified a bash process as
    the daemon. Same self-match that makes `pkill -f` dangerous.

    So: the executable is named agentduet-desktop (frozen), or argv names our module (from source).
    """
    def _matches(argv: list[str]) -> bool:
        if not argv:
            return False
        if os.path.basename(argv[0]).lower().startswith("agentduet-desktop"):
            return True
        return any(
            a == "agentduet_desktop.cli"
            or a.replace("\\", "/").endswith("/agentduet_desktop/cli.py")
            for a in argv
        )

    if sys.platform == "win32":
        exe = _windows_executable(pid)
        if exe is None or exe != pathlib.Path(sys.executable):
            return False
        if getattr(sys, "frozen", False):
            return True
        try:
            out = subprocess.run(
                [
                    "powershell.exe", "-NoProfile", "-Command",
                    f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine",
                ],
                capture_output=True, text=True, timeout=5,
            )
            cmdline = out.stdout.strip()
            return _matches(shlex.split(cmdline, posix=False)) if cmdline else False
        except (OSError, ValueError, subprocess.SubprocessError):
            return False

    try:
        raw = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
        return _matches([a for a in raw.split("\0") if a])
    except OSError:
        pass
    # No procfs (macOS): ask ps. Unavailable too — do not claim it is ours.
    try:
        # `comm=` FIRST, and never whitespace-split it. The shipping macOS path is the bundle,
        # and its name contains a space — "AgentDuet Desktop.app/Contents/MacOS/agentduet-desktop"
        # — so `command=` split on whitespace yields a bogus argv whose first element basenames
        # to "AgentDuet". Nothing matched, so _is_ours said False for the ONE launch shape a Mac
        # owner actually uses: `status` reported "stopped" while the daemon was answering the
        # phone, `stop` refused to stop it, and the single-instance guard let a second launch
        # race the first for port 8899 and the connector. Linux never saw it — procfs is
        # NUL-separated, so there was nothing to split wrongly.
        exe = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        if exe and os.path.basename(exe).startswith("agentduet-desktop"):
            return True
        # Still split for the from-source case, where the executable is python and only the
        # arguments name our module.
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5)
        return _matches(out.stdout.split())
    except (OSError, subprocess.SubprocessError):
        return False


def running_pid() -> int | None:
    try:
        pid = int(PIDFILE.read_text().strip())
    except (OSError, ValueError):
        return None
    if pid == os.getpid():
        # A pid file naming THIS process is stale by definition: `cmd_run` asks before writing
        # ours, and no other caller here is the daemon.
        #
        # THE REBOOT MAKES THIS ROUTINE, NOT A COINCIDENCE. The pid file survives a restart, and
        # login starts the same processes in nearly the same order every time, so the daemon that
        # `SMAppService` auto-launches is handed a pid very close to the one the previous boot's
        # daemon left behind — sooner or later, the same one. It then reads the file, recognises a
        # live `agentduet-desktop` (itself), and exits as a second instance.
        #
        # Observed 2026-09-20: booted 21:23:55, the app auto-launched at 21:24:22, the pid file
        # still held 816 from that morning, and the new daemon WAS 816. It printed "already
        # running (pid 816)" to a stdout the Swift shell sent to /dev/null and exited 0 without
        # opening daemon.log — so the shell showed "The AgentDuet service did not start" over a
        # tail of the PREVIOUS session's healthy traffic.
        logger.warning("pid file holds %d, which is this very process — a stale file from before "
                       "a restart. Treating it as stopped.", pid)
        return None
    if not _alive(pid):
        return None
    if not _is_ours(pid):
        # Do not report it, and do not offer it to the stop path.
        logger.warning("pid file holds %d, which is alive but is not this daemon — treating it as "
                       "stopped. A recycled pid, from a daemon that died without cleaning up.", pid)
        return None
    return pid


def _last_lines(n: int = 3) -> list[str]:
    """The tail of the daemon log — what it was doing when it stopped.

    This is the difference between "it is not running" and "it stopped cleanly at 10:21 having
    just connected", which is the sentence that would have saved twelve minutes.
    """
    try:
        lines = [l for l in LOGFILE.read_text(errors="replace").splitlines() if l.strip()]
    except OSError:
        return []
    # Access-log noise drowns the events worth reading.
    noise = ('"GET /', '"POST /', "HTTP Request:")
    events = [l for l in lines if not any(n in l for n in noise)]
    return events[-n:]


def service_status() -> str:
    """Is the secretary running, and if not, what was it doing when it stopped?"""
    from . import connector, edition

    pid = running_pid()
    out = []
    if pid:
        try:
            started = datetime.fromtimestamp(pathlib.Path(f"/proc/{pid}").stat().st_ctime)
            since = f", up since {started:%H:%M}"
        except (OSError, ValueError):
            since = ""
        out.append(f"  RUNNING — pid {pid}{since}")
    else:
        out.append("  STOPPED — nobody outside can reach this secretary right now.")

    # configured(), not verify(): verify calls the model, and a status check must not spend a
    # token every time an assistant is curious.
    if edition.ai():
        from . import llm
        out.append(f"  model      {'attached' if llm.configured() else 'NOT ATTACHED'}")
    out.append(f"  connector  {'configured' if connector.configured() else 'NOT SET'}")

    # THE REACHABLE ADDRESS, because "try it yourself" is the only convincing first step and
    # nothing else reported it. An owner who has just installed this wants to ring their own
    # secretary and hear it answer; until then they have configured software and seen nothing.
    #
    # Deliberately does NOT include the owner-site url: that carries the site token, and a token
    # echoed into an assistant's context is stored in that conversation's history. Same rule as
    # the credentials.
    from . import status
    try:
        number = status.NUMBER_FILE.read_text().strip()
    except OSError:
        number = ""
    out.append(f"  reachable  {number + ' — call or message this to try it' if number else
                              'no number reported by the channel yet'}")

    tail = _last_lines()
    if tail:
        out.append("  last from the log:")
        out += [f"    {l[:150]}" for l in tail]
    if not pid:
        out.append("\n  Start it with service_start, or `agentduet-desktop run` in a terminal.")
    return "\n".join(out)


def service_start() -> str:
    """Start the daemon, detached, so it survives whatever started it."""
    if pid := running_pid():
        return f"Already running (pid {pid})."

    from . import connector, edition
    ok, why = True, ""
    if edition.ai():
        from . import llm
        ok, why = llm.verify()      # a real call here IS worth it: starting without one is worse
    if not ok:
        # Starting it would produce a daemon that connects and then cannot answer anyone.
        return (f"Not started: no working model ({why}). Secrets must be set at a terminal — "
                f"run `agentduet-desktop init`.")
    if not connector.configured():
        # Not fatal — everything local works — but say it, because a running daemon that never
        # hears from anyone looks identical to one nobody has contacted.
        pass

    paths.RUN.mkdir(parents=True, exist_ok=True)
    log = open(LOGFILE, "a", buffering=1)
    kwargs = {}
    if hasattr(os, "setsid"):
        kwargs["start_new_session"] = True          # POSIX: escape the caller's process group
    elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    # Reap anything a previous start left behind, so the pid file cannot point at a corpse.
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    except (ChildProcessError, OSError, AttributeError):
        pass

    subprocess.Popen(
        [sys.executable, "-m", "agentduet_desktop.cli", "run", "--headless"],
        stdout=log, stderr=log, stdin=subprocess.DEVNULL, close_fds=True, **kwargs)

    for _ in range(20):
        time.sleep(0.5)
        if pid := running_pid():
            note = "" if connector.configured() else \
                   " No connector, so nothing will arrive until one is set."
            return f"Started (pid {pid}).{note}"
    return ("Started, but it has not written a pid within 10s. Check the log:\n" +
            "\n".join(f"  {l[:150]}" for l in _last_lines(5)))


def handover() -> str:
    """Start the INSTALLED daemon detached, then let this process exit.

    WHY THIS EXISTS

    The process an owner launches IS the daemon — shell.py joins the worker thread and stays in
    the foreground. So after the installer copies the binary to ~/.local/bin, the secretary still
    running is the file they downloaded. Tidy up the Downloads folder and it keeps working until
    the next restart, then vanishes with nothing to explain why.

    WHY THE CHILD WAITS

    Both processes want port 8899 and, worse, the same connector — and one client per connector
    is a hard constraint. So the replacement waits for THIS pid to disappear before starting,
    rather than racing it. Passing our pid is deterministic; a sleep is a guess.
    """
    from . import install
    target = install.installed_path()
    if not (target.is_symlink() and target.resolve().is_file()):
        return "Not installed yet, so there is nothing to hand over to."

    paths.RUN.mkdir(parents=True, exist_ok=True)
    log = open(LOGFILE, "a", buffering=1)
    kwargs = {"start_new_session": True} if hasattr(os, "setsid") else {}
    try:
        subprocess.Popen([str(target), "run", "--headless", "--after-pid", str(os.getpid())],
                         stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                         close_fds=True, **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"Could not start the installed copy: {exc}"
    return (f"Handing over to {target}. This page will stop responding in a moment — that is "
            f"the secretary moving into the background.")


def wait_for_exit(pid: int, timeout: float = 30.0) -> None:
    """Block until `pid` is gone. Used by the replacement daemon during a hand-over."""
    deadline = time.time() + timeout
    while time.time() < deadline and _alive(pid):
        time.sleep(0.25)


def _clear_pidfile(stopped: int) -> None:
    """Remove the pid file, but ONLY while it still names the process we just stopped.

    Nothing removed it before: the daemon writes it at start and its shutdown does not get
    there — SIGTERM is caught somewhere in the async stack, which is why `service_stop` verifies
    and escalates rather than trusting the signal. So a stopped instance left a file naming a
    dead pid.

    That was survivable, because `running_pid` checks `_alive` and `_is_ours`, and a recycled pid
    is already handled there. It was still a lie on disk, and it made `status` and a hand
    inspection disagree about whether anything was running.

    THE GUARD IS THE POINT. Between the kill and here, someone may have started a new daemon —
    `dev.sh` in another terminal, an assistant calling `service_start`. Deleting the file then
    would orphan a LIVE daemon: nothing could find it to stop it, and the next start would bind
    a port already held and fight it for one connector. So the file goes only if it still says
    what we expect.
    """
    try:
        if int(PIDFILE.read_text().strip()) == stopped:
            PIDFILE.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass                      # already gone, or replaced by something unreadable


def service_stop() -> str:
    """Stop the daemon. Verified, not assumed.

    A stop that lies leaves two daemons sharing one connector, and the survivor may be running
    older code — so this checks, and escalates rather than reporting success on a signal it
    merely sent.
    """
    pid = running_pid()
    if pid is None:
        return "Not running."
    os.kill(pid, signal.SIGTERM)
    for _ in range(GRACE_SECONDS * 2):
        time.sleep(0.5)
        if not _alive(pid):
            _clear_pidfile(pid)
            return f"Stopped (pid {pid}). Nobody outside can reach this secretary now."
    os.kill(pid, FORCE)
    time.sleep(1)
    if _alive(pid):
        # LEAVE THE FILE. It still names something real that nobody managed to kill, and the
        # next start needs to see that rather than a clean slate.
        return f"Could NOT stop pid {pid} — it ignored both signals. Kill it by hand."
    _clear_pidfile(pid)
    return f"Stopped (pid {pid}) — it ignored SIGTERM and had to be forced."
