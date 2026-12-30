"""Notice that a newer build has been released, and say so. That is the whole of it.

STAGE ONE OF THREE, on purpose: detect and tell. Downloading and verifying a DMG is stage two,
and a self-updater is stage three and may never be needed. Each stage is separately useful, and
the first one is the only one that cannot go wrong on the owner's machine — it changes nothing,
so the worst case is a line that is out of date.

WHAT IT MUST NEVER DO, and each of these is a constraint the implementation is shaped by:

- **Never block startup.** This app is supposed to work with no network at all — an owner
  self-hosting on a box with no route out is a supported install, not a broken one. So the
  check runs on the daemon's own worker, after the site is bound, and `state()` reads a cached
  file and never touches the network. An offline machine gets no line and no delay.
- **Never poll often.** The GitHub API allows 60 requests an hour unauthenticated, shared by
  every process on the machine's IP — an office behind one NAT is one bucket. Once every
  `CHECK_EVERY` is far inside that and still catches a release the same day.
- **Never act during a call.** Nothing here acts at all, so this holds trivially today. It is
  written down because stage two breaks it the moment it exists: a download competing with live
  call audio, or a restart prompt over a conversation. There is no in-call flag to consult yet;
  whoever builds stage two adds one.

TWO GITHUB TRAPS, both of which produce a confident wrong answer rather than an error.

1. **`/releases/latest` EXCLUDES PRERELEASES.** Every release of this project is a prerelease,
   so that endpoint answers 404 for this repo — checked 2026-09-09 — and a check built on it
   would report "no releases" forever. `/releases` returns them, newest first.
2. **A REUSED TAG DEFEATS A VERSION COMPARISON.** a13 was overwritten rather than superseded
   (installed `bf4523c`, released `7446b72`), so an install can be behind the release that
   carries its own version number. Comparing tags alone says "up to date" about a binary that
   is not the one shipped. So when the versions match, the build STAMP decides: `__built__` is
   a UTC timestamp baked in by the spec, and a release published after it means this copy is
   older than what is on offer under the same name.
"""

import json
import logging
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import __built__, __version__, edition, paths

logger = logging.getLogger("dduet.update")

#: NOT `/releases/latest` — see trap 1 in the module docstring. Five is more than enough to find
#: the newest: they arrive newest-first, and the only reason to look past the first is a draft.
FEED = "https://api.github.com/repos/AgentDuet/agentduet-desktop/releases?per_page=30"

#: ONE RELEASE PER APP (2026-10-03): `v0.1.0b7` is AgentDuet, `recorder-v0.1.0b7` AgentDuet
#: Recorder, `ai-v0.1.0b7` AgentDuet AI. Each app looks only at its own, so a recorder is never
#: told about — or linked to a page offering — another app. Thirty a page, since three apps'
#: releases now share the list. AgentDuet Team's are `team-v…` (2026-10-23).
PREFIX = {"recorder": "recorder-", "ai": "ai-", "team": "team-"}


def _own(tag: str) -> str | None:
    """The version part of a tag that is THIS app's, or None for another app's tag."""
    from . import edition
    prefix = PREFIX.get(edition.name(), "")
    tag = (tag or "").strip()
    if prefix:
        return tag[len(prefix):] if tag.startswith(prefix) else None
    return None if any(tag.startswith(p) for p in PREFIX.values()) else tag

#: Where the answer lives between checks. `run/` is derived instance state, which is exactly
#: what this is — and a plain file rather than an endpoint so the macOS shell can read it
#: without the site token, and without a second poller of its own.
CACHE = paths.RUN / "update.json"

#: Four times a day, against a 60-per-hour budget shared across the machine's whole IP.
CHECK_EVERY = 6 * 3600

#: Not at startup. The first minutes of a launch are when a call may already be arriving and
#: when the owner is looking at the window; a release that appeared this morning can wait.
FIRST_CHECK_AFTER = 180

#: How often the worker WAKES to ask whether a check is due. Separate from `CHECK_EVERY`, and
#: that separation is the fix for a second bug: `asyncio.sleep` counts the event loop's
#: monotonic clock, which on macOS does not advance while the machine is asleep. A six-hour
#: sleep on a laptop that is shut overnight has hours left to run in the morning, so "every six
#: hours" silently became "every six hours of being awake" — days, on a machine that is closed
#: more than it is open. Waking often and comparing WALL CLOCK costs a file read.
WAKE_SECONDS = 300

#: Short, because nothing waits for this and a hung socket must not hold the worker.
TIMEOUT = 10

#: `v0.1.0a13`, and the shapes a future tag might plausibly take. Anything else is not ordered
#: rather than guessed at: a tag we cannot parse must never be reported as newer.
#:
#: THE NUMBER AFTER THE STAGE IS OPTIONAL, and that is not cosmetic. It was required, so
#: `v1.0.0-beta` did not parse at all — and an unparseable tag is never announced, by design.
#: Cutting a release named that way would therefore have been invisible to every installed app,
#: silently, which is the failure shape this file exists to avoid. PEP 440 treats a bare `1.0b`
#: as `1.0b0`, so defaulting to 0 is also the more correct reading. Asked by Stanley on
#: 2026-09-10, considering a `b1` or a `1.0.0`.
#:
#: STILL UNPARSEABLE, deliberately: `v1.0` (a version needs three components here) and
#: `v0.1.0.post1`. Neither is a shape this project uses, and inventing an order for them is how
#: a wrong answer gets announced confidently.
TAG = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-.]?(a|alpha|b|beta|rc)\.?(\d*))?$", re.I)

#: A prerelease sorts BEFORE the release of the same triple, which is why the final gets 3.
STAGES = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "rc": 2}


def _order(tag: str) -> tuple | None:
    """A version as something comparable, or None when it cannot be read."""
    m = TAG.match((tag or "").strip())
    if not m:
        return None
    major, minor, patch, stage, n = m.groups()
    rank = STAGES.get((stage or "").lower(), 3)
    return (int(major), int(minor), int(patch), rank, int(n or 0))


def _built_at() -> datetime | None:
    """When THIS BINARY was built, from the stamp the spec bakes in — or None.

    None from source, and DELIBERATELY none even when a source tree has a stamp. The spec
    writes `_build.py` into `src/`, so any checkout where somebody has run a local build keeps
    a real timestamp lying around (gitignored, and older than whatever has been edited since).
    A source run is not an install: nothing about it can be replaced by downloading a DMG, and
    how fresh it is, is a git question. So the rebuilt-tag comparison — which is the only thing
    that reads this — applies to a frozen build alone. A genuinely HIGHER release version is
    still reported from source, because that is true and useful either way.
    """
    import sys
    if not getattr(sys, "frozen", False):
        return None
    try:
        return datetime.strptime(__built__, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _published(row: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(str(row.get("published_at", "")).replace("Z", "+00:00"))
    except ValueError:
        return None


def state() -> dict:
    """The last answer, read from disk. NO NETWORK — this is what a page may call.

    A ROW WRITTEN BY A DIFFERENT BUILD IS NOT AN ANSWER ABOUT THIS ONE. The cache lives in
    `$AGENTDUET_HOME`, which SURVIVES AN UPGRADE — that is the whole point of that directory —
    so the row an install writes while running a13 ("Version 0.1.0a14 is available") is still
    sitting there after the owner installs a14. Nothing re-read it against the running version,
    so the app went on advertising the version it had just become, until the next check up to
    six hours later. Reported by a tester on 2026-09-10, on a14.
    """
    try:
        row = json.loads(CACHE.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(row, dict):
        return {}
    # `current` is stamped by `check()` on every successful pass, so its absence means a row
    # from before this field existed — also not to be trusted.
    if edition.windows_recorder() and row.get("platform") != "windows":
        return {}
    if row.get("current") != __version__:
        return {}
    return row


def _save(row: dict) -> dict:
    try:
        paths.RUN.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(row, indent=2))
    except OSError as exc:
        logger.warning("could not cache the update check: %s", exc)
    return row


def _fetch() -> list[dict]:
    # A User-Agent is REQUIRED by the GitHub API — without one it answers 403, which reads as a
    # rate limit and is not one.
    req = urllib.request.Request(FEED, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"agentduet-desktop/{__version__}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as answer:
        rows = json.loads(answer.read().decode())
    return rows if isinstance(rows, list) else []


def check() -> dict:
    """Ask GitHub once, cache the answer, and return it. NEVER RAISES.

    Blocking, so call it on a thread. An offline machine keeps whatever the last successful
    check found rather than losing the notice — a laptop that leaves the office has not stopped
    being out of date.
    """
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    platform = {"platform": "windows"} if edition.windows_recorder() else {}
    previous = state()
    try:
        rows = _fetch()
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
        # OFFLINE IS NORMAL HERE and must not read as a fault. Logged at info for that reason.
        logger.info("could not reach GitHub to check for a release: %s", exc)
        return _save({**previous, **platform, "current": __version__, "checked": now, "reachable": False})

    mine = _order(__version__)
    best, best_order = None, None
    for row in rows:
        if row.get("draft"):
            continue                        # not published; nobody can install it
        if platform and not any(a.get("name") == "agentduet-recorder-windows-x86_64-setup.exe"
                                for a in row.get("assets", [])):
            continue
        own = _own(row.get("tag_name", ""))
        if own is None:
            continue                        # another app's release
        order = _order(own)
        if order and (best_order is None or order > best_order):
            best, best_order = row, order

    answer = {**platform, "checked": now, "reachable": True, "current": __version__,
              "version": "", "url": "", "published": "", "newer": False, "note": ""}
    if best is None or mine is None:
        # Not an error, and not "up to date" either — we simply cannot order these. Saying
        # nothing is the only honest option; a version we cannot parse must never be announced.
        logger.info("no release could be ordered against %s", __version__)
        return _save(answer)

    tag = _own(str(best.get("tag_name", ""))) or ""
    answer.update(version=tag.lstrip("v"), url=str(best.get("html_url", "")),
                  published=str(best.get("published_at", "")))
    built, out = _built_at(), _published(best)
    if best_order > mine:
        answer.update(newer=True, note=f"Version {answer['version']} is available.")
    elif not platform and best_order == mine and built and out and out > built:
        # THE REUSED-TAG CASE — trap 2. The name matches and the build does not, so a version
        # comparison alone would report this copy as current.
        answer.update(newer=True,
                      note=f"Version {answer['version']} was rebuilt after this copy.")
    if answer["newer"]:
        logger.info("a newer release is available: %s (%s)", answer["version"], answer["url"])
    return _save(answer)


def summary() -> str:
    """One line for `status` and the menu bar, or "" when there is nothing to say."""
    row = state()
    return row.get("note", "") if row.get("newer") else ""


def due() -> bool:
    """Whether a check is owed, by the WALL CLOCK rather than by how long we have been awake.

    An upgrade makes one owed immediately: `state()` refuses a row from another build, so it
    reads as never-checked, which is exactly right — the answer on disk was about the version
    the owner just replaced.
    """
    last = state().get("checked", "")
    if not last:
        return True
    try:
        when = datetime.fromisoformat(last)
    except ValueError:
        return True
    return (datetime.now(timezone.utc) - when).total_seconds() >= CHECK_EVERY


async def worker() -> None:
    """Check when one is due, off the event loop, forever.

    On a THREAD every time: the loop this runs on also carries call audio, and `urlopen` blocks
    for as long as a socket wants to. Started after the site binds, never on the import path.

    WAKES OFTEN, ASKS RARELY. The interval is enforced by `due()` against the stored timestamp,
    not by the length of a sleep — see `WAKE_SECONDS` for why a long sleep does not survive a
    laptop lid.
    """
    import asyncio
    from . import macperms
    # THE APP STORE UPDATES AN APP STORE BUILD. A sandboxed build came from the store, which
    # replaces it; pointing its owner at a GitHub download would be wrong, and is against the
    # store's rules. So it never asks.
    if macperms.sandboxed():
        return
    await asyncio.sleep(FIRST_CHECK_AFTER)
    while True:
        try:
            if due():
                await asyncio.to_thread(check)
        except Exception as exc:            # a worker that dies takes the notice with it
            logger.error("the update check hit %s: %s", type(exc).__name__, exc)
        await asyncio.sleep(WAKE_SECONDS)
