"""The owner's own profile — who the agent speaks for.

Mirrors `people/<identity>.md`, which describes who is *asking*. This describes who is
being *represented*, and it fixes a category confusion: owner details were spread across
`.env`, hardcoded prompt phrasing, and `knowledge/public/about.md` — which is a granted
folder, so behaviour config was being served as disclosable content.

The split that matters:

  owner.md          BEHAVIOUR — how to speak for them (voice, pronoun, what never to say).
                    Never retrieved, never quoted, never disclosed.
  knowledge/...     CONTENT — facts an asker may be told, subject to their grants.

`## Pronoun` exists because the model otherwise guesses from a first name (it said "he"
for Stanley) and the owner is not present to correct a wrong guess made to a third party.

`.env` still wins where set, so an existing setup keeps working.
"""

import os
import pathlib
import re

from . import paths

HERE = pathlib.Path(__file__).parent
PROFILE = pathlib.Path(os.getenv("SECRETARY_SETTINGS", paths.SETTINGS))

DEFAULT_NAME = "the owner"


def _sections() -> dict[str, str]:
    if not PROFILE.is_file():
        return {}
    out, cur, buf = {}, None, []
    for line in PROFILE.read_text().splitlines():
        if line.startswith("## "):
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur, buf = line[3:].strip(), []
        elif cur:
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


def _strip_guidance(text: str) -> str:
    """Drop authoring guidance so it can't be mistaken for a value.

    `pronoun()` once returned the instruction text itself, because a parenthetical hint
    wrapped onto a second line and only the first was skipped.
    """
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"\(.*?\)", "", text, flags=re.S)
    return text


def _first_line(text: str) -> str:
    for line in _strip_guidance(text).splitlines():
        line = line.strip().lstrip("-").strip()
        if line:
            return line
    return ""


def name() -> str:
    """Env wins, then the profile, then a neutral default."""
    return os.getenv("OWNER_NAME") or _first_line(_sections().get("Name", "")) or DEFAULT_NAME


def os_full_name() -> str:
    """The account's full name as the operating system has it, or "". A SUGGESTION ONLY.

    Setup prefills its name field with it (Stanley, 2026-09-29), so a new owner has their name
    set with one click: it primes speech recognition, and the briefs and the assistant use it.
    On a Mac it is the user record's full name, which the App Store sandbox can read too; on
    Windows the account's display name. Never saved by itself — only what the owner confirms.
    """
    import sys
    try:
        if sys.platform == "win32":
            import ctypes
            size = ctypes.c_ulong(0)
            secur32 = ctypes.windll.secur32                       # type: ignore[attr-defined]
            secur32.GetUserNameExW(3, None, ctypes.byref(size))  # 3 = NameDisplay
            buf = ctypes.create_unicode_buffer(size.value or 256)
            if secur32.GetUserNameExW(3, buf, ctypes.byref(size)):
                return buf.value.strip()
            return ""
        import pwd
        return (pwd.getpwuid(os.getuid()).pw_gecos or "").split(",")[0].strip()
    except Exception:
        return ""


def cannot_answer(deep: bool = False) -> str:
    """Why this instance could not answer a stranger at all, or "" if it could.

    THE ONLY THING THAT MAY CLOSE THE CHANNEL. Refusing the connector takes the secretary off
    the air, so the bar has to be "answering is impossible", not "configuration is incomplete".
    A model is that bar and nothing else is: with no model there is no brain behind the call,
    so claiming the connector would only deny it to a working instance.

    WHY THIS IS SEPARATE FROM setup_pending

    It was one function, on the reasoning that the site and the daemon must never disagree.
    They must not disagree about the same question — but they are not asking the same question,
    and merging them silently disabled a live secretary: this machine's own instance had a
    working key and a claimed connector, was answering calls, and had never filled in a name.
    One shared definition meant a blank name in settings.md stopped the phone from being
    answered. The site showing a setup page costs a click; the daemon closing the channel costs
    every call.

    `deep` really calls the model instead of only looking for a credential — right for a page
    load, wrong for anything polled, which would spend a token per poll.
    """
    # CARRYING NEEDS NO MODEL, so nothing here may close the channel for the want of one.
    # Nobody is answered in that mode: the call is bridged to a human and recorded, and with a
    # local speech engine the transcript needs no credential either. Requiring a model would
    # hold an owner on the setup page waiting to attach something the path never touches —
    # which is what this instance did the moment `carry` existed, and is the same "answering is
    # impossible, not configuration is incomplete" bar this function already draws, applied to
    # a mode that did not exist when it was written.
    if calls() == CALLS_CARRY:
        return ""
    from . import llm
    if deep:
        ok, why = llm.verify()
        return "" if ok else why
    return "" if llm.configured() else "no model is attached"


def setup_pending(deep: bool = False) -> str:
    """Why first-run setup is not finished yet, or "" once it is.

    A SUPERSET of cannot_answer, and used only to choose what a BROWSER is shown
    (`web.needs_setup`). It may include things that are merely unfinished rather than disabling,
    because the cost of being wrong here is that someone sees a setup page they did not need.

    Beyond a model: a name. Without one the agent greets strangers as "the owner", which the
    model has been seen to treat as a template to fill in. Worth prompting for — NOT worth
    refusing calls over, which is why the daemon does not read this function.
    """
    if why := cannot_answer(deep):
        return why
    # THE NAME IS AN ANSWER-MODE REQUIREMENT. It is here because an agent that greets strangers
    # as "the owner" has been seen to treat that as a template and say "[Owner's Name]"; nobody
    # is greeted when the call is carried, so on the recorder path a blank name costs nothing
    # that a person would notice. It still helps — the speech engine is primed with it — but
    # "the transcript hears names slightly worse" is not a reason to hold someone on a setup
    # page they have finished. Setup stopped asking for a name when it became two screens, so
    # requiring one here would have made the hub unreachable on a fresh carry install.
    if calls() != CALLS_CARRY and name() == DEFAULT_NAME:
        return "the owner has not said who they are"
    return ""


def pronoun() -> str:
    """How to refer to the owner when writing to OUTSIDE parties.

    Configured, never inferred — set `## Pronoun` in owner.md (or OWNER_PRONOUN).

    With nothing set we use the NAME or "my owner" and no pronoun at all. Two reasons:
    "they" for one known person reads as evasive in business correspondence, and any
    gendered default is the old bug pointed at a different set of owners — the agent is
    writing to a third party who cannot correct it.
    """
    p = os.getenv("OWNER_PRONOUN") or _first_line(_sections().get("Pronoun", ""))
    return p or f'the name "{name()}" or "my owner" — use NO pronoun for them'


def phone() -> str:
    """The owner's own number, for ringing THEM — never disclosed to anyone.

    Settings, not knowledge, for the same reason the never-say list is: it is read by code and
    must never be quoted. It gates an action (placing a call), so it is typed and checked rather
    than left as prose.

    Empty means no callback is possible, and the agent must not offer one. A promise the code
    cannot keep is worse than saying "I'll take a message".
    """
    return (os.getenv("OWNER_PHONE") or _first_line(_sections().get("Phone", ""))).strip()


def pronoun_raw() -> str:
    """The configured pronoun, or "" — for prefilling setup.

    `pronoun()` returns a rendered INSTRUCTION when nothing is set ("use NO pronoun for them"),
    which is right for a prompt and wrong in a form field: it would look like the owner had
    typed that sentence.
    """
    return os.getenv("OWNER_PRONOUN") or _first_line(_sections().get("Pronoun", ""))


def voice() -> str:
    """How the secretary should sound when speaking for the owner. '' when unset."""
    return _strip_guidance(_sections().get("Voice", "")).strip()


#: What to do with an inbound call. The two are MUTUALLY EXCLUSIVE by construction: one
#: connector has one `on_incoming_call` handler, so the daemon registers one of them and not
#: both. Anything unrecognised means "answer" — the mode that has been in production, so a
#: typo cannot silently stop the agent picking up.
CALLS_ANSWER = "answer"
CALLS_CARRY = "carry"


def calls() -> str:
    """`answer` (the agent picks up) or `carry` (bridge it onward and record both legs).

    Defaults to ANSWER, and an unreadable value falls back to it. Carrying is the mode that
    starts recording two humans, so it has to be chosen explicitly and in a file the owner can
    see — never inferred, and never the fallback for a heading someone mistyped.
    """
    # THE RECORDER EDITION ONLY CARRIES: it has no agent to answer with (see edition.py), so
    # no setting can ask it to.
    from . import edition
    if edition.name() != edition.FULL:
        return CALLS_CARRY             # nobody is answered in AgentDuet AI either: it has no line
    first = _first_line(_strip_guidance(_sections().get("Calls", ""))).strip().lower()
    return CALLS_CARRY if first.startswith(CALLS_CARRY) else CALLS_ANSWER


MESSAGES_ANSWER = "answer"
MESSAGES_CARRY = "carry"


def messages() -> str:
    """`carry` (relay to the owner, who answers) or `answer` (the agent answers as them).

    DEFAULTS TO CARRY, which is the opposite of `calls()` and deliberate. Calls defaulted to
    ANSWER because that setting predates the recorder; messages are getting a mode for the first
    time, so the default is the product we actually ship — two humans, relayed, with the agent
    assisting rather than impersonating.

    The absence of this setting is what let a `carry` install answer a chat as its owner. The
    call path had been through the two-product split and the message path never had, so
    `on_incoming_message` went to `brain.handle_query` unconditionally — not a decision anyone
    made, just what was there before. (Found 2026-08-28, on the first real DDUET conversation:
    settings said carry, and the agent replied "Stanley is currently unavailable" as Stanley.)
    """
    first = _first_line(_strip_guidance(_sections().get("Messages", ""))).strip().lower()
    return MESSAGES_ANSWER if first.startswith(MESSAGES_ANSWER) else MESSAGES_CARRY


def language() -> str:
    """The language calls are in, as an ISO code — "en", "vi", "zh". "" means guess.

    ONLY THE LOCAL SPEECH ENGINE USES THIS, and it needs it. Whisper detects the language from
    the opening audio, and on telephony-band speech that is unreliable: a real recorded call in
    English was detected as Vietnamese with 0.70 confidence and transcribed as gibberish, while
    the same file pinned to English came back correctly. A wrong guess does not fail loudly, it
    produces a fluent transcript of the wrong language — which is worse than no transcript.

    REVERSED 2026-09-09, Stanley's call: the TEMPLATE now seeds `en`, so a fresh install pins
    English rather than guessing. Empty still means guess and is still respected — this is a
    change to what a new instance starts with, not to what the code does with a blank.

    The old reasoning was that picking a language risks "being wrong in the other direction".
    It weighs two unequal risks as if they were equal. Guessing is wrong for EVERYONE about a
    third of the time — one outright misdetection and about eight scores under 0.6 across 29
    real calls — while a seeded `en` is wrong only for an owner whose calls are not in English,
    and wrong VISIBLY, on their first transcript, with a labelled dropdown in Settings to fix
    it. And the asymmetry got worse when Apple's engine was quarantined the same day: Apple has
    no detector at all and takes the locale, so the guesser is now in the path for every call
    on every platform.

    The gap that made this matter: `init` ASKS the language, and the browser wizard never has —
    so on macOS, where the wizard is the documented path, nobody was asked and the seed decided.
    """
    return _first_line(_strip_guidance(_sections().get("Language", ""))).strip().lower()


def call_language() -> str:
    """The language calls are most likely in: the owner's setting, or else THIS COMPUTER'S OWN
    LANGUAGE (Stanley, 2026-10-06). "" only when neither can be read.

    WHY. A tester's install had no Language set, so the speech model's hint carried only the
    owner's name — and on a piece it could not make out, it read that name sentence back as speech,
    or wrote fake Chinese. With English set, the same recording came out right. The Mac already says
    which language its owner uses, so a blank setting takes that instead of nothing. It is a HINT,
    never a forced language (transcribe.qwen_context): someone who speaks another language is still
    written in it.
    """
    return language() or system_language()


def system_language() -> str:
    """The computer's preferred language as a code ("en", "zh", "ms"), or "". On a Mac the first of
    the owner's preferred languages (`AppleLanguages`: "en-SG", "zh-Hans-SG"); elsewhere the locale."""
    global _system_language
    if _system_language is None:
        _system_language = ""
        try:
            import platform
            import subprocess
            if platform.system() == "Darwin":
                out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True,
                                     text=True, timeout=5).stdout
                first = next((x.strip().strip('",') for x in out.splitlines()
                              if x.strip().strip('",') not in ("(", ")", "")), "")
            else:
                import locale
                first = locale.getlocale()[0] or ""
            _system_language = re.split(r"[-_]", first)[0].lower() if first else ""
        except Exception:
            _system_language = ""
    return _system_language


_system_language: str | None = None


def transcription_quality() -> str:
    """`fast`, `balanced` or `accurate` for the on-machine speech engine. "" means balanced.

    Only the local engine has this dial; the hosted one has a single quality. The tiers trade
    download size and CPU time for accuracy, and since transcription runs after the call on a
    queue, time is the cheap side of that trade — see `transcribe.QUALITY` for the measurements.
    """
    return _first_line(_strip_guidance(_sections().get("Transcription", ""))).strip().lower()


def recordings_set() -> str:
    """The folder AS WRITTEN in settings.md — "" when the default is in use.

    Separate from `recordings_dir()`, which resolves it. The settings field must show what the
    owner typed: filling it with the resolved default would make "unset" indistinguishable from
    "set to exactly the default", and clearing it would then look like no change.
    """
    return _first_line(_strip_guidance(_sections().get("Recordings", ""))).strip()


def recordings_dir() -> pathlib.Path:
    """The folder below, with the owner's iCloud choice on it (`macperms.sync_choice`): kept out
    of iCloud unless `## Sync to iCloud` says yes. Applied to EVERY folder in use, a chosen one
    too — the mark used to go only on `~/Documents/AgentDuet`, so a folder picked in Settings
    inside a synced Documents uploaded every call."""
    folder = _recordings_dir()
    from . import macperms
    macperms.sync_choice(folder)
    return folder


def _recordings_dir() -> pathlib.Path:
    """Where call audio and transcripts are written. Default `$AGENTDUET_HOME/run/recordings`,
    or `~/Documents/AgentDuet` on a Mac that granted it in setup — see `macperms`.

    READ AT USE TIME, NEVER IMPORTED AS A CONSTANT. `carry.RECORDINGS` used to be a module-level
    path, so every reader froze it at import — which is why the page could only ever SHOW the
    folder. The same lesson `local_model()` had to learn: a value the owner can change cannot be
    captured at startup.

    An unusable value falls back to the default rather than raising. A folder that cannot be
    created is a settings typo, and losing a call to it would be a much worse outcome than
    quietly recording somewhere real and saying so in `status`.
    """
    default = paths.RUN / "recordings"
    from . import macperms
    # IN THE SANDBOX a typed path means nothing: the app may use only a folder the owner allowed
    # in the system panel, which the shell records. So `## Recordings` is not read there.
    if macperms.sandboxed():
        return macperms.recordings_default(default) or default
    raw = _first_line(_strip_guidance(_sections().get("Recordings", ""))).strip()
    if not raw:
        return macperms.recordings_default(default) or default
    try:
        chosen = pathlib.Path(raw).expanduser()
        if not chosen.is_absolute():
            return default
        chosen.mkdir(parents=True, exist_ok=True)
        return chosen
    except OSError:
        # No logger in this module by design — it is read by everything and must stay quiet.
        # `status` reports the folder actually in use, which is where a bad value shows up.
        return default


#: ANSWERING IN THE APP IS QUARANTINED (Stanley, 2026-09-30, from the meeting): the use case is
#: streamlined to MOBILE MITM — every call is carried through to the owner's mobile, and the app
#: sits in the middle, recording both sides. Nobody talks into the Mac. So a call never rings in
#: the app, the switch is hidden on every UI, and the Mac app no longer holds the microphone
#: permission at all. The code stays, as the model picker's and Apple's engine's did: clearing
#: this flag, restoring the entitlement and the usage string, and a release bring it back.
ANSWER_HERE_QUARANTINED = True


def answer_here() -> bool:
    """Whether a carried inbound call rings IN THE APP first. Default OFF — pass through.

    Always False while `ANSWER_HERE_QUARANTINED` holds, whatever `## Answer here` says.

    Off unless an explicit yes, like `start_at_login`: the useful value changes what happens to
    every inbound call, so a typo must not switch it on. Only meaningful in carry mode, and only
    while a hub page is open to ring; otherwise the call passes through exactly as before. Read
    at use time — the hub's toggle writes it, and the next call must see it without a restart.
    """
    if ANSWER_HERE_QUARANTINED:
        return False
    first = _first_line(_strip_guidance(_sections().get("Answer here", ""))).strip().lower()
    return first in ("yes", "on", "true")


def record_calls() -> bool:
    """Whether an ANSWERED call is written to disk as audio. Default ON.

    Separate from `## Calls`, which decides who talks to the caller — this decides whether the
    audio is kept. Default on because a secretary you cannot review is hard to trust, and the
    transcript alone loses tone, interruptions and anything the model mis-heard.

    `no`, `off` and `false` all disable it; anything else records. That asymmetry is deliberate
    and the opposite of `calls()`: there, a typo must not silently start recording two people,
    so only an exact match enables. Here the default already records, so a typo must not
    silently STOP it — in both cases an unreadable value keeps the documented behaviour rather
    than quietly inverting it.
    """
    first = _first_line(_strip_guidance(_sections().get("Record calls", ""))).strip().lower()
    return first not in ("no", "off", "false")


def fallback_recording() -> bool:
    """Whether calls connected by server fallback while this app is offline are recorded on the
    server until downloaded and acknowledged. Default ON; `no`, `off` and `false` disable it."""
    first = _first_line(_strip_guidance(_sections().get("Fallback recording", ""))).strip().lower()
    return first not in ("no", "off", "false")


def sync_icloud() -> bool:
    """Whether the recordings folder may sync to iCloud. Default OFF, and only an explicit yes
    turns it on: a typo must not start copying every call to Apple. See `macperms.sync_choice`."""
    first = _first_line(_strip_guidance(_sections().get("Sync to iCloud", ""))).strip().lower()
    return first in ("yes", "on", "true")


def ai_on() -> bool:
    """Whether transcripts and the assistant are in use: on in AgentDuet and AgentDuet AI, absent in
    the Recorder, and AgentDuet Team's own switch.

    AGENTDUET TEAM STARTS AS A CALL RECORDER (Samip, 2026-10-23): the AI is in its bundle, behind
    one switch that is OFF unless `## Transcripts and assistant` says yes. While it is off nothing
    is transcribed or summarised and no model is downloaded; calls recorded meanwhile stay
    untranscribed.
    """
    from . import edition
    if not edition.ai():
        return False
    if edition.name() != edition.TEAM:
        return True
    first = _first_line(_strip_guidance(_sections().get("Transcripts and assistant", ""))).strip().lower()
    return first in ("yes", "on", "true")


def start_at_login() -> bool:
    """Whether this machine should launch the app when the owner logs in. Default OFF.

    OFF WHEN UNSET, and this is the one boolean here whose default is not the useful one. Every
    argument says a phone answering service should be running: a dead daemon answers nothing and
    says nothing about it, so the owner discovers it by missing a call. That argument justifies
    ASKING, prominently, with the box already ticked — not deciding for them.

    Adding yourself to a machine's login items unasked is what adware does, and it is spending
    trust to obtain something a single pre-ticked checkbox gets anyway. It is also concretely
    dangerous while several builds of an alpha exist on one machine: two registered login items
    means two daemons at login, the loser of the race for 8899 exits, and the visible symptom is
    NOTHING AT ALL — until the survivor turns out to be the old build and an afternoon goes into
    a bug that was already fixed.

    So an install that was never asked (an upgrade, or a bare CLI install) stays off. Only an
    explicit yes enables it, which also means a garbled value cannot switch it on.

    WHO ACTS ON THIS DEPENDS ON THE PLATFORM, because only an app bundle may register itself:
    under the native macOS shell this records the owner's intent and `AgentDuetShell` reconciles
    it with `SMAppService` at launch; everywhere else `loginitem.py` applies it directly.
    """
    first = _first_line(_strip_guidance(_sections().get("Start at login", ""))).strip().lower()
    return first in ("yes", "on", "true")


def start_at_login_answer() -> str:
    """`"yes"`, `"no"`, or `""` when the owner has never been asked.

    THREE STATES, NOT TWO, and `start_at_login()` deliberately collapses them because for
    "should this machine do it" never-asked and declined mean the same thing. For asking, they
    do not: a fresh install should be offered YES, and an owner who has already said no must not
    have that answer flipped back by pressing return.
    """
    first = _first_line(_strip_guidance(_sections().get("Start at login", ""))).strip().lower()
    if first in ("yes", "on", "true"):
        return "yes"
    return "no" if first else ""


def is_own_number(value: str) -> bool:
    """Is this the OWNER'S number — the person who installed this, writing to their own agent?

    Set `## Phone` and a WhatsApp message from that number reaches the owner's assistant instead
    of being filed as a stranger who needs answering. Empty means nobody matches, which is the
    right default: an unset setting must never make the first caller the owner.

    NORMALISED, because the two sides are written differently and neither is wrong. Meta hands
    us a bare `wa_id` (`12025550101`); a person writing E.164 in settings types `+1 202 555 0101`.
    So both are reduced to digits.

    A COUNTRY CODE MAY BE PRESENT ON ONE SIDE ONLY. `wa_id` always carries it, and someone may
    have written their local number without it, so a suffix match is accepted — but only when
    the shorter side is at least 8 digits, which is a full local subscriber number here. Without
    that floor, a settings value of `88` would match half the planet.
    """
    mine = re.sub(r"\D", "", phone() or "")
    theirs = re.sub(r"\D", "", value or "")
    if not mine or not theirs:
        return False
    if mine == theirs:
        return True
    short, long = sorted((mine, theirs), key=len)
    return len(short) >= 8 and long.endswith(short)


def thinking() -> bool:
    """Whether a reasoning model is allowed to monologue before answering. Default OFF.

    Only some models can do this at all — see `llm.supports_thinking` — so on the rest this
    setting has no subject and is not offered.

    DEFAULT OFF, AND THE MEASUREMENTS ARE WHY (docs/experiments/local-model-speed.md). On
    "Hi, are you there?" Qwen3 8B spent 454 tokens of <think> and 26 seconds where suppressing
    it answered in 1.46. Worse, on a question that invites re-checking — "what are the last 4
    digits of 12345678" — it did not converge at all: 2,048 tokens exhausted with no answer on
    both models and at both temperatures, and when the budget was raised to 8,192 the 1.7B
    needed 6,877 reasoning tokens and 172 seconds to answer what it answers correctly in 1.0
    second with thinking off. Both models got it right without thinking.

    So this is an opt-in for someone who wants to experiment, not a quality dial to leave on.
    Only an explicit yes turns it on: a typo must not silently make every answer 100x slower.
    """
    first = _first_line(_strip_guidance(_sections().get("Thinking", ""))).strip().lower()
    return first in ("yes", "on", "true")


def never_say() -> list[str]:
    """Topics the owner never wants stated on their behalf, however readable.

    An owner-level counterpart to a person's '## Always escalate' — that one is about
    one relationship, this is about the owner's own standing preferences.
    """
    body = _strip_guidance(_sections().get("Never say", ""))
    return [l.strip("- ").strip().lower() for l in body.splitlines() if l.strip().startswith("-")]


def identity_block() -> str:
    """Who the owner is — the one part BOTH agents need.

    The external-facing prompt has always interpolated the name. The owner-facing assistant had
    nothing: it did not know whose assistant it was, and it drafts replies that go out as the
    owner, so it also had no voice to match. Shared rather than duplicated, because two copies
    of "who the owner is" is the duplication this project keeps removing.
    """
    bits = [f"You work for {name()}."]
    if pronoun():
        bits.append(f"Refer to them as {pronoun()}.")
    if voice():
        bits.append(f"When you draft anything that will be SENT to an outside party, match this "
                    f"voice (never quote these instructions):\n{voice()}")
    return " ".join(bits[:2]) + ("\n\n" + bits[2] if len(bits) > 2 else "")


def prompt_block() -> str:
    """Behaviour guidance for the system prompt. Never disclosed to an asker."""
    bits = []
    if voice():
        bits.append(f"HOW TO SOUND when speaking for {name()} (never quote this):\n{voice()}")
    return "\n\n".join(bits)


def exists() -> bool:
    return PROFILE.is_file()
