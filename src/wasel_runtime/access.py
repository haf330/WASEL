"""Sign-in for the hosted service (owner, 2026-11-25, GA1-GA4).

Off unless `service.sign_in` is set: a local run stays "this machine only" with no sign-in
(GA4). When on, every operations page, the playground and the test chat need a signed session.

Two roles. **Staff** may do everything; their accounts come from the environment
(`WASEL_STAFF_ACCOUNTS="name=<hash>;name=<hash>"`), never from the repository. **Grader** is the
course graders' shared test account, whose password is published in the README (GA1): it views
every page and uses the playground, and every control it may not use is left off its pages
rather than shown disabled. Each grader sign-in gets its own invented shop (GA3,
`playground.lease`).

The session is a cookie holding the name, role, shop and expiry, signed with HMAC-SHA256 under
`WASEL_SESSION_SECRET`. Private reviewer accounts (owner, 2026-12-06, for a course reviewer who
asked for an account of their own) come from `WASEL_GRADER_ACCOUNTS` in the same `name=<hash>`
form and have exactly the grader role: own shop, own key, no controls. Passwords are stored as
PBKDF2-SHA256 hashes (`python -m wasel_runtime.access hash`). Wrong passwords are slowed per
client address.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from dataclasses import dataclass

STAFF, GRADER = "staff", "grader"
ITERATIONS = 200_000
COOKIE = "wasel_session"
STAFF_VARIABLE = "WASEL_STAFF_ACCOUNTS"
GRADER_VARIABLE = "WASEL_GRADER_ACCOUNTS"
SECRET_VARIABLE = "WASEL_SESSION_SECRET"
HOSTS_VARIABLE = "WASEL_PUBLIC_HOSTS"
FAILED_LIMIT = 10  # wrong passwords per client address in `FAILED_WINDOW` seconds
FAILED_WINDOW = 600
# Every form that changes something posts; a grader's page keeps none of them (GA1).
_POST_FORM = re.compile(r"<form\b[^>]*method=[\"']post[\"'][^>]*>.*?</form>", re.S | re.I)
# A staff-only part of a page is wrapped in these markers (robust to nested tags).
STAFF_START, STAFF_END = "<!--staff-->", "<!--/staff-->"
_STAFF_PART = re.compile(re.escape(STAFF_START) + ".*?" + re.escape(STAFF_END), re.S)


@dataclass(frozen=True)
class Viewer:
    """Who is looking: a signed-in person, or this machine when sign-in is off."""

    name: str
    role: str
    shop: str | None = None
    since: str | None = None  # when the shop was given to this session (ISO wall time)
    sim_since: str | None = None  # the same moment on the simulator's clock
    model_lease: str | None = None  # identifier only, never the key

    @property
    def staff(self) -> bool:
        return self.role == STAFF


LOCAL = Viewer(name="this machine", role=STAFF)


def hash_password(password: str, *, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, rounds, salt, expected = stored.split("$")
        if kind != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(rounds))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), expected)


def staff_accounts(environ=None, variable: str = STAFF_VARIABLE) -> dict[str, str]:
    """`name=hash` pairs from the environment, separated by `;`."""
    raw = (environ if environ is not None else os.environ).get(variable, "")
    found = {}
    for pair in raw.split(";"):
        name, _, stored = pair.strip().partition("=")
        if name and stored:
            found[name.strip()] = stored.strip()
    return found


class Sessions:
    """Signs in, issues and reads session cookies."""

    def __init__(self, settings, environ=None):
        environ = environ if environ is not None else os.environ
        secret = environ.get(SECRET_VARIABLE, "")
        if len(secret) < 32:
            raise ValueError(f"Sign-in needs {SECRET_VARIABLE} of at least 32 characters.")
        self.secret = secret.encode()
        self.settings = settings
        self.staff = staff_accounts(environ)
        # A private reviewer name never shadows a staff account or the shared grader account.
        self.reviewers = {
            name: stored
            for name, stored in staff_accounts(environ, GRADER_VARIABLE).items()
            if name not in self.staff and name != settings.grader_name
        }
        extra = [h.strip().lower() for h in environ.get(HOSTS_VARIABLE, "").split(",")]
        self.hosts = {h.lower() for h in settings.public_hosts} | {h for h in extra if h}
        self.hosts |= {"localhost", "127.0.0.1", "::1"}  # the container's own checks
        self._failed: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def check(self, name: str, password: str, client: str) -> str | None:
        """The role for a right name and password; None otherwise (slowed when repeated)."""
        with self._lock:
            now = time.monotonic()
            recent = [t for t in self._failed.get(client, []) if now - t < FAILED_WINDOW]
            self._failed[client] = recent
            if len(recent) >= FAILED_LIMIT:
                raise PermissionError("Too many wrong passwords. Try again in a few minutes.")
        role = None
        if name in self.staff and check_password(password, self.staff[name]):
            role = STAFF
        elif name == self.settings.grader_name and check_password(
            password, self.settings.grader_password_hash
        ):
            role = GRADER
        elif name in self.reviewers and check_password(password, self.reviewers[name]):
            role = GRADER
        if role is None:
            with self._lock:
                self._failed.setdefault(client, []).append(time.monotonic())
        return role

    def issue(self, viewer: Viewer) -> str:
        body = {
            "n": viewer.name,
            "r": viewer.role,
            "s": viewer.shop,
            "t": viewer.since,
            "u": viewer.sim_since,
            "k": viewer.model_lease,
            "e": int(time.time()) + 3600 * self.settings.session_hours,
        }
        # No "=" padding, so the cookie value needs no quoting.
        data = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode())
        data = data.rstrip(b"=")
        return data.decode() + "." + self._sign(data)

    def read(self, cookie: str | None) -> Viewer | None:
        if not cookie or "." not in cookie:
            return None
        data, _, signature = cookie.rpartition(".")
        if not hmac.compare_digest(signature, self._sign(data.encode())):
            return None
        try:
            body = json.loads(base64.urlsafe_b64decode(data.encode() + b"=" * (-len(data) % 4)))
        except ValueError:
            return None
        if body.get("e", 0) < time.time() or body.get("r") not in (STAFF, GRADER):
            return None
        if body["r"] == STAFF and body.get("n") not in self.staff:
            return None  # a staff account removed from the environment signs out
        if (
            body["r"] == GRADER
            and body.get("n") != self.settings.grader_name
            and body.get("n") not in self.reviewers
        ):
            return None  # so does a private reviewer account
        return Viewer(
            name=body["n"],
            role=body["r"],
            shop=body.get("s"),
            since=body.get("t"),
            sim_since=body.get("u"),
            model_lease=body.get("k"),
        )

    def _sign(self, data: bytes) -> str:
        return hmac.new(self.secret, data, hashlib.sha256).hexdigest()


def for_viewer(page: str, viewer: Viewer) -> str:
    """A grader's copy of a page: no form that changes something, no staff-only part (GA1)."""
    if viewer.staff:
        return page
    return _STAFF_PART.sub("", _POST_FORM.sub("", page))


TOPBAR = "<header class='topbar'></header>"


# What the operations pages count for this viewer (owner, 2026-12-04; `viewer_scope`).
DATA_WORDS = {
    "grader": "Data: recorded test plays and the cases you play here (they reset when your "
    "session ends)",
    "staff": "Data: real cases only (playground shops and recorded test plays are hidden)",
}


def signed_in_bar(page: str, viewer: Viewer, token: str, data: str | None = None) -> str:
    """Who is signed in, and a way out, in the pages' empty top bar; `data` names what the
    pages count for them (`DATA_WORDS`), when that differs by viewer."""
    from html import escape

    role = "staff" if viewer.staff else "grader: viewing only, plus the playground"
    words = DATA_WORDS.get(data or "")
    bar = (
        "<header class='topbar signed-in'><span>Signed in as "
        f"<strong>{escape(viewer.name)}</strong> ({role})</span>"
        + (f"<span class='data-scope'>{escape(words)}</span>" if words else "")
        + "<form method='post' action='/sign-out'>"
        f"<input type='hidden' name='token' value='{escape(token)}'>"
        "<button type='submit'>Sign out</button></form></header>"
    )
    return page.replace(TOPBAR, bar, 1)


def main(argv=None) -> int:
    """`python -m wasel_runtime.access hash` asks for a password and prints its stored form."""
    import getpass

    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] != ["hash"]:
        print("usage: python -m wasel_runtime.access hash", file=sys.stderr)
        return 2
    password = getpass.getpass("Password: ")
    if len(password) < 10:
        print("Use at least 10 characters.", file=sys.stderr)
        return 1
    print(hash_password(password))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
