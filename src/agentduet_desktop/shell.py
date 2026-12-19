"""The owner's window — the existing local site, in a native frame.

WHY A WEBVIEW AND NOT WIDGETS

The owner's view is already HTML: a three-column layout with live websocket push and an embedded
canvas. Rebuilding that in Tk or Qt would be a rewrite for no functional gain, and Qt would add
50-100 MB to every platform binary. `pywebview` renders the same page in the OS's own webview
(WebKit on macOS, WebView2 on Windows, GTK/WebKit on Linux) for a few MB.

It also removes the token from view: the site is loopback-only with a per-machine token in the
query string, which is fine but looks like a debug artifact when a person is asked to paste it.

THREADING, WHICH IS NOT OPTIONAL

A GUI event loop must own the main thread — on macOS it is a hard platform requirement, not a
convention. The daemon is asyncio, so the daemon runs on a worker thread and the window on the
main thread. Getting this backwards works on Linux and fails on macOS, which is exactly the kind
of bug that only appears on the reviewer's laptop.

DEGRADING

No pywebview, no system webview, or a headless machine: fall back to the default browser, and if
that fails, print the URL. The site is the primary owner surface now, so it has to come up by
some route on every platform rather than depending on one library being importable.
"""

import logging
from pathlib import Path
import subprocess
import threading
import time
import sys
import webbrowser

from . import edition, paths

logger = logging.getLogger("dduet.shell")

TITLE = "AgentDuet Recorder" if edition.windows_recorder() else "AgentDuet Desktop"


#: The caption bar colours, as Windows wants them. See `_match_caption_to_app`.
#:
#: COLORREF IS 0x00BBGGRR, NOT RGB — the bytes run backwards. `--sidebar` #121215 is 0x00151212
#: and `--ink` #f1f5f9 is 0x00f9f5f1. Getting this wrong is silent: it sets a real colour, just
#: not the one you asked for, which is a slow thing to notice on two near-greys.
_CAPTION_BG = 0x00151212
_CAPTION_FG = 0x00F9F5F1


def _window_handle(window) -> int:
    """The app window's HWND, by whichever route this pywebview build allows.

    `window.native` IS the top-level form — `winforms.py` sets `pywebview_window.native = self`
    inside `BrowserForm(WinForms.Form)` — so its `Handle` is the right window. Getting an int
    OUT of it is the part that is not portable: it is a .NET `IntPtr`, and pywebview's own code
    reaches for `.ToInt32()` rather than `int()`, which is a strong hint that `int()` does not
    work on every pythonnet. All three conversions are tried because the failure is invisible —
    a raised `TypeError` here just means no theming, and the window looks the same as a machine
    that does not support the attributes at all.

    The fallback asks the OS instead: our own process's visible top-level window whose title is
    ours. That is what `Process.MainWindowHandle` does, and it is the route that was proven by
    hand on the VM before any of this was written. It depends on nothing inside pywebview, so it
    survives a backend change.
    """
    import ctypes
    handle = getattr(getattr(window, "native", None), "Handle", None)
    if handle is not None:
        for convert in (lambda h: h.ToInt64(), lambda h: h.ToInt32(), int):
            try:
                hwnd = int(convert(handle))
            except Exception:
                continue
            if hwnd:
                return hwnd
    return _own_top_level_window()


def _own_top_level_window() -> int:
    """This process's visible top-level window called TITLE, or 0.

    Matched on the title as well as the process, because a one-file build can own more than one
    top-level window and picking the first would be a coin toss.
    """
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    mine = ctypes.windll.kernel32.GetCurrentProcessId()
    hits: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == mine and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == TITLE:
                hits.append(int(hwnd))
        return True

    user32.EnumWindows(visit, 0)
    return hits[0] if hits else 0


def _match_caption_to_app(window) -> None:
    """Paint the Windows caption bar to match the app. A no-op on every other platform.

    THE FRAME IS THE SYSTEM'S, NOT THE PAGE'S. pywebview gives us a standard Win32 window, so
    Windows paints the caption in the SYSTEM theme while the page paints everything below it in
    ours. On a light-themed machine that is pure white directly above `--sidebar` #121215, and
    no amount of CSS can reach it — the document stops at the client area. Measured rather than
    eyeballed: the caption really was #ffffff and the strip under it #121215.

    Three DWM attributes, each allowed to fail on its own because they arrived in different
    Windows releases and an older machine must degrade rather than raise:

        20  DWMWA_USE_IMMERSIVE_DARK_MODE  light glyphs and a dark frame   (Win10 2004+)
        35  DWMWA_CAPTION_COLOR            the exact caption fill          (Win11 22000+)
        36  DWMWA_TEXT_COLOR               the exact caption text          (Win11 22000+)

    20 alone gets the standard dark caption, which is what Terminal and Edge show and is already
    a large improvement. 35 and 36 are what make it seamless rather than merely dark, and they
    are the two that quietly do nothing on Windows 10 — hence separate calls and a return code
    checked per attribute, not one all-or-nothing block.

    `DwmSetWindowAttribute` reports failure by HRESULT and does not raise, so an unsupported
    attribute returns a non-zero value and is simply skipped.

    THE ONLY FAILURE THAT MATTERS IS "NO HANDLE", AND IT IS LOGGED AT INFO. The first version of
    this logged everything at debug, the app logs at INFO, and so a build where the handle could
    not be read was indistinguishable from one where the theming had worked — the caption was
    white either way and nothing said why. A cosmetic miss does not deserve a warning, but it
    does deserve to be visible to whoever is looking for it.
    """
    if not sys.platform.startswith("win"):
        return
    try:
        hwnd = _window_handle(window)
    except Exception as exc:
        logger.info("caption theming skipped: no window handle (%s)", exc)
        return
    if not hwnd:
        logger.info("caption theming skipped: no window handle found for %r", TITLE)
        return
    import ctypes
    for attr, value in ((20, 1), (35, _CAPTION_BG), (36, _CAPTION_FG)):
        try:
            hr = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(ctypes.c_int(value)), ctypes.sizeof(ctypes.c_int))
            if hr:
                logger.debug("caption attribute %d unsupported here (hr=0x%08x)",
                             attr, hr & 0xFFFFFFFF)
        except Exception as exc:
            logger.debug("caption attribute %d failed (%s)", attr, exc)


def site_url(timeout: float = 20.0) -> str | None:
    """Wait for the daemon to write its token, then build the owner URL.

    Polls the token file rather than importing `web`: the daemon owns that module, and reading a
    file it has already written is the one signal available from another thread without
    reaching into its state.
    """
    import os

    from . import edition
    port = os.getenv("SECRETARY_WEB_PORT") or str(edition.port())
    recorded = paths.RUN / "site-url"
    tok = paths.RUN / "web-token"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # What the daemon actually bound wins over what this process would guess.
        if recorded.is_file():
            u = recorded.read_text().strip()
            if u:
                return u
        # A GUESS FROM THE PORT only where the port is fixed: with 0 (any free one) only the
        # recorded address can say where the daemon is.
        if tok.is_file() and port != "0" and not edition.windows_recorder():
            t = tok.read_text().strip()
            if t:
                return f"http://127.0.0.1:{port}/?t={t}"
        time.sleep(0.25)
    return None


def open_in_browser(url: str) -> bool:
    try:
        # new=2 asks for a TAB rather than a window; browsers that are closed entirely will
        # start up instead. Either way the person who lost their tab gets it back.
        return webbrowser.open(url, new=2)
    except Exception as exc:                     # a headless box has no browser to open
        logger.warning("could not open a browser (%s)", exc)
        return False


def window_support() -> tuple[bool, str]:
    """Can this build open a native window, and if not why not.

    IMPORTING IS NOT ENOUGH TO ANSWER THIS, and that is the whole reason the function exists.
    `webview` imports cleanly with no GUI backend behind it and only raises from `start()` — so
    the failure lands after the daemon is already up, is caught by design, and reads as a
    browser preference rather than a missing dependency. On macOS the backend is pyobjc, which
    pip installs and PyInstaller collects, so a frozen binary CAN have a real window; on Linux
    the bindings are system libraries that do not bundle, which is why a onefile build there
    falls back for ever with nothing to fix in the app.

    So probe the backend the platform actually uses, and report it on `status` next to the
    providers and the speech engine — the build says what it can do rather than letting the
    owner infer it from what happens.
    """
    if edition.windows_recorder():
        if _recorder_window().is_file():
            return True, ""
        return False, "Reinstall AgentDuet Recorder to restore its native window"
    try:
        import webview                                            # noqa: F401
    except ImportError:
        return False, "pywebview is not in this build — the owner view opens in your browser"
    if sys.platform == "darwin":
        try:
            import objc, WebKit                                   # noqa: F401
        except ImportError as exc:
            return False, f"pywebview is here but its macOS backend is not ({exc})"
        return True, ""
    if sys.platform.startswith("win"):
        import winreg
        key = r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root, key, access=winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as handle:
                    version, _ = winreg.QueryValueEx(handle, "pv")
                    if version and version != "0.0.0.0":
                        return True, ""
            except OSError:
                continue
        return False, "Install Microsoft Edge WebView2 Runtime"
    # Linux: GTK/Qt python bindings are system libraries, absent from a onefile build.
    try:
        import gi                                                 # noqa: F401
        return True, ""
    except ImportError:
        return False, "no GUI backend on this machine — the owner view opens in your browser"


def _recorder_window() -> Path:
    return Path(sys.executable).parent / "window" / "Recorder.exe"


def open_window(url: str) -> None:
    if edition.windows_recorder():
        # The loopback credential never goes on the process command line.
        executable = _recorder_window()
        try:
            errors = (paths.RUN / "window.log").open("a", encoding="utf-8")
        except OSError:
            errors = None
        try:
            res = subprocess.run([str(executable)], input=url + "\n", encoding="utf-8", cwd=executable.parent,
                                 stdout=subprocess.DEVNULL, stderr=errors or subprocess.DEVNULL, check=False)
            if res.returncode:
                logger.warning("Recorder window exited with status %s", res.returncode)
        finally:
            if errors is not None:
                errors.close()
        return
    import webview
    win = webview.create_window(TITLE, url, width=1360, height=900,
                                min_size=(900, 600), text_select=True)
    # ON `shown`, NOT BEFORE `start()`: the handle does not exist until the window is
    # realised, so theming it any earlier silently themes nothing. Subscribing is itself
    # guarded — an older pywebview without this event must not cost us the window.
    try:
        win.events.shown += lambda: _match_caption_to_app(win)
    except Exception as exc:
        logger.debug("cannot hook window shown event (%s)", exc)
    webview.start()


def run_with_window(start_daemon, want_window: bool = True,
                    no_browser: bool = False) -> int:
    """Run the daemon on a worker thread and show the owner's view.

    `start_daemon` is a callable that blocks — the daemon's own entry point.
    """
    stop = threading.Event()

    def _daemon():
        try:
            start_daemon()
        finally:
            stop.set()                            # the window should not outlive the daemon

    if want_window and edition.windows_recorder():
        # Ask this startup for its own bound endpoint, even after an unclean shutdown.
        (paths.RUN / "site-url").unlink(missing_ok=True)
    worker = threading.Thread(target=_daemon, name="dduet-daemon", daemon=True)
    worker.start()

    url = site_url()
    if url is None:
        # daemon.log, not secretary.log: the latter has never been written by anything.
        print("  the owner site did not come up — see the log in", paths.RUN / "daemon.log")
        worker.join()
        return 1

    if want_window and edition.windows_recorder():
        open_window(url)
        # Closing the library must not interrupt an active recording. The Start menu
        # reopens the window against this same daemon via cmd_run's existing-PID path.
        worker.join()
        return 0

    webview = None
    if want_window:
        try:
            import webview                        # noqa: F811  (optional dependency)
        except ImportError:
            logger.info("pywebview not installed — using the default browser")

    if webview is not None:
        # Closing the window ends the run, which is what a person expects of an app window.
        # Background operation is `run --no-window`; a tray icon is the better answer and is
        # not built yet, so the honest behaviour is the predictable one.
        try:
            print(f"  owner view: {url}")
            # `text_select=True` BECAUSE PYWEBVIEW DEFAULTS IT TO FALSE, and that default
            # disables selection at the WEBVIEW level — above the CSS, so `app.css` inverting
            # `user-select` for content bought nothing here. The browser selected fine and the
            # native window did not, which is why it read as a styling bug and was not one.
            #
            # This app's content is text people need OUT of it: a call transcript, a number
            # read out on the phone, an address, the assistant's answer. None of it could be
            # copied, and there is no other route to it. app.css already draws the line in the
            # right place — chrome that is furniture stays unselectable, so dragging across the
            # sidebar still does not highlight the navigation. Reported by Stanley 2026-09-09.
            open_window(url)
            return 0
        except Exception as exc:
            # The window is OPTIONAL and the site is the primary surface, so a windowing
            # failure must never end the run. Catching only ImportError was not enough: the
            # import succeeds and `start()` raises when no GUI backend is present — which is
            # the normal case for a one-file binary, since GTK/Qt Python bindings are system
            # libraries that do not bundle. Observed as a double-clicked binary that created
            # its instance, bound the site, and then vanished.
            logger.warning("native window unavailable (%s) — falling back to the browser", exc)
            print(f"  (no native window on this machine — opening your browser instead)")

    # OPEN THE BROWSER ON FIRST RUN ONLY. It used to open on every start, from when the page was
    # the only way to configure anything. `init` covers that now, and a daemon that seizes a
    # browser tab every time it restarts is noise — during development it is a tab per restart.
    #
    # Not removed outright, because on macOS and Windows the page IS the documented setup
    # surface: a brand new install that opened nothing would leave the owner with a running
    # process and no way to find it. `setup-done` is the same marker the site uses to decide
    # between the wizard and the hub, so the two agree by construction.
    #
    # The url is printed either way — that is what makes it findable without being taken over.
    # An instance that predates the marker must not be treated as brand new — it would open a
    # tab on every restart forever. A configured connector says setup happened, whenever it was,
    # which is the same fallback the site's needs_setup() uses so the two cannot disagree.
    from . import connector
    first_run = not (paths.RUN / "setup-done").exists() and not connector.configured()
    # AND NOT WHEN A BROWSER WAS DECLINED. `--no-window` suppressed the native window and left
    # this alone, which is not what anyone asking for no window means: every throwaway instance
    # started to check the wizard is a "first run" by definition, so a development session opens
    # a tab per instance on somebody's screen. Seen doing exactly that, several times, before
    # anyone worked out which of the two browser paths was firing.
    #
    # The url is still printed, so nothing becomes unfindable — that is what made the first-run
    # open safe to make conditional in the first place.
    if first_run and not no_browser and open_in_browser(url):
        print(f"  owner view opened: {url}")
    else:
        print(f"  owner view: {url}")
    worker.join()
    return 0
