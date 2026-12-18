"""Sign in, and hold the tokens that come back.

Replaces the one thing a human still had to issue by hand. First sign-in provisions a connector
server-side, so `connector_uuid` becomes an OUTPUT of logging in rather than a prerequisite
somebody must be given.

WHAT THIS MODULE IS RESPONSIBLE FOR, AND WHAT IT IS NOT

The SDK owns the reconnect loop, so it is the only thing that knows when a connect is about to
happen. It calls `token_provider()` before each attempt and sends the result as a Bearer
credential. It knows nothing about OAuth — string in, header out — and **the refresh token never
enters it**. So our side is a token store and a refresh clock, not a protocol implementation.

THE ENDPOINT DEFAULTS TO PUBLIC PRODUCTION (`DEFAULT_ENDPOINT`, `https://auth.agentduet.com`),
read alongside `$AGENTDUET_OAUTH_URL` at use time so packaged builds can sign in out of the box
while still letting `$AGENTDUET_OAUTH_URL` override it (or `""` disable sign-in in tests). Never
put a private development or staging hostname in the source.

CONTRACT NOTES worth not re-deriving (wss-edge#52, as shipped 2026-08-25):

- **PKCE S256 only.** `plain` is rejected. There is no client secret — a desktop binary cannot
  hold one.
- **The redirect is stricter than "any loopback port".** Host must be literally `127.0.0.1` or
  `[::1]`; **`localhost` is rejected**. Path must be exactly `/callback`, with no query and no
  fragment. Any port is fine, which is what lets us use whichever one the site bound.
- **The refresh token rotates on every response.** Persist the new one before doing anything
  else: losing it signs the owner out. A retry with the just-replaced token is forgiven for 30
  seconds — that grace exists for a lost response, not for sloppiness — and older than that
  revokes the whole family.
- **A valid access token is reusable across any number of connects.** The handshake checks
  signature, expiry and scope only, so refresh is housekeeping before expiry rather than work
  before every connect.
- **`invalid_grant` on refresh means signed out.** Not retryable. Clear the store and show the
  sign-in screen.
- **dduet only (2026-10-23).** The owner signs in with their dduet account, which wss-edge
  federates to Nexus; there is no other provider to choose, so there is one button. wss-edge
  keys the account on `(provider, sub)`, not on email, so the token response's `email` is a
  display copy and **may be absent** for a dduet account. Show `account_label()`, never key on
  it. A Google sign-in is a different account upstream, with its own connectors.
  **No user-facing text names dduet**: the login page is being rebranded AgentDuet, so the
  button is plain "Sign in" and an email-less account is "your account".
"""

import json
import logging
import os
import secrets
import time
import urllib.parse

from . import paths

logger = logging.getLogger("dduet.oauth")

#: Our registered public client. One client, no secret.
CLIENT_ID = "agentduet-desktop"

#: The one provider, sent on every authorize. See the module docstring.
PROVIDER = "nexus"

#: What to call an account whose sign-in carried no email, which a dduet one may not.
UNNAMED_ACCOUNT = "your account"

#: Fixed by the server's redirect validation — not a preference.
REDIRECT_HOST = "127.0.0.1"
REDIRECT_PATH = "/callback"

#: Refresh when the access token has less than this left. The SDK may connect at any moment, and
#: handing it a credential that expires mid-handshake is the failure this margin exists to avoid.
REFRESH_MARGIN_SECONDS = 60

#: Long enough for a slow network, short enough that a connect attempt is not left hanging.
HTTP_TIMEOUT = 20

#: Where the tokens live. NOT `.env`: that is configuration a person edits, and this rotates on
#: every refresh. A file the owner might have open in an editor is the wrong home for something
#: rewritten several times an hour.
STORE = paths.RUN / "oauth.json"


class SignedOut(RuntimeError):
    """No usable credential, and refreshing cannot fix it.

    Raised from `token_provider`, which the SDK treats as "stop the reconnect loop" rather than
    "retry" — correct, because every cause is terminal until a human signs in again.
    """


#: The public production OAuth server. Used whenever AGENTDUET_OAUTH_URL is unset so packaged
#: builds can sign in out of the box; set AGENTDUET_OAUTH_URL to override, or to "" to disable
#: sign-in (e.g. in tests).
DEFAULT_ENDPOINT = "https://auth.agentduet.com"


def endpoint() -> str:
    """The authorization server, or "" when explicitly disabled."""
    raw = os.environ.get("AGENTDUET_OAUTH_URL")
    url = DEFAULT_ENDPOINT if raw is None else raw
    return url.strip().rstrip("/")


def available() -> bool:
    """Whether signing in is possible at all on this install."""
    return bool(endpoint())


# ---- the store ---------------------------------------------------------------------------

def _read() -> dict:
    try:
        return json.loads(STORE.read_text())
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    """Persist atomically, then tighten the mode.

    ATOMIC BECAUSE A TORN WRITE IS A SIGN-OUT. The refresh token rotates, so the copy on disk is
    the only way back; a half-written file loses it as surely as deleting it. Written to a
    neighbour and renamed, which is atomic on the same filesystem.
    """
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2))
    try:
        tmp.chmod(0o600)          # no-op on Windows — see the checklist
    except OSError:
        pass
    tmp.replace(STORE)


def signed_in() -> bool:
    return bool(_read().get("refresh_token"))


def email() -> str:
    return _read().get("email", "")


def account_label() -> str:
    """Who is signed in, for a sentence. The email when the sign-in carried one."""
    return email() or UNNAMED_ACCOUNT


def connector_uuid() -> str:
    """The connector this account owns. Re-echoed on every refresh, so never cached separately."""
    return _read().get("connector_uuid", "")


def sign_out() -> None:
    """Forget everything. Used on `invalid_grant`, and by the owner."""
    STORE.unlink(missing_ok=True)
    logger.info("signed out — token store cleared")


def _save(payload: dict) -> None:
    """Store a token response. Both grants return the same shape."""
    _write({
        "access_token": payload.get("access_token", ""),
        "refresh_token": payload.get("refresh_token", ""),
        "connector_uuid": payload.get("connector_uuid", ""),
        "email": payload.get("email", ""),
        # Absolute, not a duration: a duration is meaningless after a restart.
        "expires_at": time.time() + float(payload.get("expires_in") or 0),
    })


# ---- signing in --------------------------------------------------------------------------

def begin(port: int) -> tuple[str, str, str]:
    """Start a sign-in. Returns (authorize_url, state, code_verifier).

    The caller keeps `state` and `verifier` until the callback arrives — `state` to prove the
    redirect belongs to this attempt, `verifier` to prove we are the client that began it.
    """
    import base64
    import hashlib

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(24)
    query = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": redirect_uri(port),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "provider": PROVIDER,
    })
    return f"{endpoint()}/oauth/authorize?{query}", state, verifier


def redirect_uri(port: int) -> str:
    """Exactly what the server will accept. `localhost` here is rejected upstream."""
    return f"http://{REDIRECT_HOST}:{port}{REDIRECT_PATH}"


def _post_token(form: dict) -> dict:
    """POST the token endpoint and return the parsed body, or raise."""
    import httpx

    url = f"{endpoint()}/oauth/token"
    try:
        r = httpx.post(url, data=form, timeout=HTTP_TIMEOUT)
    except httpx.HTTPError as exc:
        # A NETWORK FAULT IS NOT A SIGN-OUT. Leave the store alone so a later attempt can
        # succeed; only the server saying `invalid_grant` is terminal.
        raise RuntimeError(f"could not reach the sign-in service: {exc}") from None

    if r.status_code == 429:
        raise RuntimeError("the sign-in service is rate-limiting us; try again shortly")
    try:
        body = r.json()
    except ValueError:
        raise RuntimeError(f"unreadable response from the sign-in service ({r.status_code})") from None
    if r.status_code >= 400:
        err = body.get("error", "")
        if err == "invalid_grant":
            raise SignedOut(body.get("error_description") or "the sign-in has expired")
        raise RuntimeError(body.get("error_description") or err or f"sign-in failed ({r.status_code})")
    return body


def complete(code: str, verifier: str, port: int) -> str:
    """Exchange the authorization code. Returns who signed in, for a sentence."""
    body = _post_token({
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "client_id": CLIENT_ID,
        "redirect_uri": redirect_uri(port),
    })
    _save(body)
    logger.info("signed in as %s; connector %s", body.get("email"), body.get("connector_uuid"))
    return body.get("email") or UNNAMED_ACCOUNT


def refresh() -> str:
    """Swap the refresh token for a new access token. Returns the access token."""
    stored = _read()
    token = stored.get("refresh_token")
    if not token:
        raise SignedOut("not signed in")
    body = _post_token({
        "grant_type": "refresh_token",
        "refresh_token": token,
        "client_id": CLIENT_ID,
    })
    # SAVE BEFORE RETURNING. The server has already rotated; if we hand the caller a token and
    # then fail to persist, the refresh token on disk is the spent one.
    _save(body)
    return body.get("access_token", "")


# ---- what the SDK calls ------------------------------------------------------------------

def token_provider() -> str:
    """Return a Bearer credential, refreshing first if the cached one is nearly spent.

    The SDK calls this before EVERY connect attempt, so it must be cheap in the common case —
    which it is: a valid token is reusable across any number of connects, so this usually reads a
    file and returns.
    """
    stored = _read()
    if not stored.get("refresh_token"):
        raise SignedOut("not signed in")
    access = stored.get("access_token", "")
    if access and stored.get("expires_at", 0) - time.time() > REFRESH_MARGIN_SECONDS:
        return access
    return refresh()


# ---- signing in from a terminal ----------------------------------------------------------

def open_consent(url: str) -> bool:
    """Show the consent screen in the SYSTEM browser. True if something opened.

    WHY NOT IN THE APP'S OWN WINDOW, which is what the button used to do. Two reasons, and the
    second is not a preference:

    1. The embedded webview has its OWN cookie jar. The owner is already signed in to Google in
       the browser they use, and the window knows nothing about it — so a one-click sign-in
       became a full login, plus any second factor, typed into something that is not a browser.
    2. **Google blocks OAuth in embedded webviews** (`disallowed_useragent`), and RFC 8252 —
       OAuth for native apps — says to use the system browser and not an embedded view, for
       exactly this flow. We were getting away with it because pywebview's user-agent is
       ambiguous, which is a dependency on Google not tightening a check they have announced.

    Nothing else has to change to support it: the redirect is already a LOOPBACK url served by
    this daemon (`/callback`), and the daemon does not care which browser completes it. That is
    the whole reason loopback redirect exists for native apps.

    Reported by Stanley on 2026-09-10 — "why doesn't the app open an external browser? I've
    already logged in on the main browser."
    """
    import webbrowser
    try:
        return bool(webbrowser.open(url, new=2))
    except Exception as exc:                     # no handler, or a broken desktop session
        logger.warning("could not open a browser for sign-in: %s", exc)
        return False


def browser_available() -> bool:
    """Whether this machine can show a consent screen at all.

    HEADLESS IS A HARD NO, DELIBERATELY. The alternatives for a box with no browser — pasting a
    code back from a page that failed to load, or an ssh tunnel — are either confusing or assume
    the reader is comfortable forwarding ports. Neither is worth building while a connector key
    still works: an owner on a headless machine has a route, it is just not this one.

    The pleasant answer for headless is the device authorization grant (RFC 8628): show a code,
    approve it on a phone, poll until it is granted. That needs server support we do not have.
    """
    import shutil
    import sys
    import webbrowser

    if sys.platform in ("darwin", "win32"):
        return True
    # On Linux a browser without a display opens nothing and reports success, so the display is
    # the real test — `webbrowser` alone will happily hand back a console browser or lie.
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        webbrowser.get()
        return True
    except webbrowser.Error:
        return bool(shutil.which("xdg-open"))


def sign_in_interactive(timeout: int = 180) -> str:
    """Run the whole flow from a terminal. Returns who signed in, or raises.

    Serves ONE request on an ephemeral port and stops. `init` may run with no daemon, so it
    cannot borrow the site's `/callback` — and a listener that outlives the sign-in would be a
    second, unauthenticated surface for no reason.
    """
    import http.server
    import threading
    import webbrowser

    got: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                     # noqa: N802 - stdlib's spelling
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            body = (b"<meta charset='utf-8'><body style='font-family:system-ui;padding:3rem'>"
                    b"<h2>You can close this tab.</h2><p>Go back to the terminal.</p>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):                            # keep the terminal clean
            pass

    # Port 0: the OS picks a free one. The server accepts any loopback port, so there is nothing
    # to reserve and nothing to collide with a running daemon.
    httpd = http.server.HTTPServer((REDIRECT_HOST, 0), Handler)
    port = httpd.server_address[1]
    url, state, verifier = begin(port)

    threading.Thread(target=httpd.handle_request, daemon=True).start()
    print("\n  Opening your browser to sign in.")
    print(f"  If nothing opens, paste this into a browser ON THIS MACHINE:\n\n    {url}\n")
    try:
        webbrowser.open(url, new=2)
    except Exception:
        pass

    deadline = time.time() + timeout
    while not got and time.time() < deadline:
        time.sleep(0.3)
    httpd.server_close()

    if not got:
        raise RuntimeError("timed out waiting for the browser")
    if got.get("error"):
        raise RuntimeError(got.get("error_description") or got["error"])
    if not secrets.compare_digest(got.get("state", ""), state):
        raise RuntimeError("the sign-in did not match the request that started it")
    return complete(got.get("code", ""), verifier, port)
