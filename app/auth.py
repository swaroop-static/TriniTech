import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request
from fastapi.responses import RedirectResponse

from . import db

# scrypt, not a bare salted SHA-256: borrowed from claude_duet's build (src/auth.js
# uses scrypt too), since password hashing should cost real CPU/memory per guess,
# not just be unguessable without the salt.
_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"), salt=salt.encode("utf-8"),
        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_DKLEN,
    )
    return derived.hex(), salt


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    digest, _ = hash_password(password, salt)
    return secrets.compare_digest(digest, expected_hash)


# A fixed, valid hash/salt pair to compare against when the username doesn't
# exist, so a login attempt costs the same CPU time either way. Without this, an
# attacker can tell which usernames are real just by how fast "wrong password"
# comes back (the idea, and the risk, is the same one claude_duet's build names
# explicitly with its own DUMMY_HASH).
DUMMY_HASH, DUMMY_SALT = hash_password(secrets.token_hex(32))


class RateLimiter:
    """SQLite-backed rate limiting, shared across every worker process.

    An earlier version of this kept failures in an in-memory dict, which reset
    on every restart and couldn't be shared if the app ever ran with more than
    one uvicorn worker. Backed by the `rate_limit_events` table instead, so a
    lockout survives a restart and is consistent across processes.
    """

    def __init__(self, max_events: int, window_seconds: int):
        self.max_events = max_events
        self.window_seconds = window_seconds

    def _cutoff(self) -> str:
        return (datetime.now(timezone.utc) - timedelta(seconds=self.window_seconds)).isoformat()

    def blocked(self, key: str) -> bool:
        """Read-only check: is `key` *currently* over the cap. Safe to use as
        a cheap early-exit before doing real work (e.g. skip a password hash
        for an already-locked-out account), but never as the sole gate before
        an action that should itself count -- see try_proceed()."""
        conn = db.get_conn()
        count = conn.execute(
            "SELECT COUNT(*) FROM rate_limit_events WHERE rl_key = ? AND at > ?",
            (key, self._cutoff()),
        ).fetchone()[0]
        conn.close()
        return count >= self.max_events

    def try_proceed(self, key: str) -> bool:
        """Atomically checks the cap and records one event for `key` in a
        single statement, returning whether it was allowed. Use this (not
        blocked() followed by a separate record()) whenever "allowed" and
        "counts as an event" are the same action.

        blocked()-then-record() as two separate round trips raced under real
        concurrent load: SQLite serializes individual writes, but nothing
        stopped many callers from all passing the blocked() check before any
        of their record() calls landed. Measured against a real 4-worker
        uvicorn process (not just threads in one process): with a cap of 20,
        60 concurrent requests let 42 through before blocking caught up --
        over double the configured limit. A single INSERT ... SELECT ...
        WHERE statement closes that gap, because SQLite's writer lock holds
        for the statement's whole duration, so the count it reads can never
        be stale relative to another writer's concurrent insert.
        """
        conn = db.get_conn()
        cutoff = self._cutoff()
        cur = conn.execute(
            """INSERT INTO rate_limit_events (rl_key, at)
               SELECT ?, ? WHERE (SELECT COUNT(*) FROM rate_limit_events WHERE rl_key = ? AND at > ?) < ?""",
            (key, datetime.now(timezone.utc).isoformat(), key, cutoff, self.max_events),
        )
        allowed = cur.rowcount == 1
        if allowed:
            # Opportunistic cleanup so this table doesn't grow unbounded: drop
            # this key's events once they're older than the window, every
            # time it's hit. Only on the allowed path -- a blocked attempt
            # changes nothing, so there's nothing new to clean up for.
            conn.execute("DELETE FROM rate_limit_events WHERE rl_key = ? AND at <= ?", (key, cutoff))
        conn.commit()
        conn.close()
        return allowed

    def record(self, key: str) -> None:
        """Unconditionally records one event for `key` -- used where the
        decision to count an attempt depends on work that must happen first
        (e.g. a password check), so it can't be folded into one atomic
        statement the way try_proceed() is. A single INSERT is itself atomic;
        the residual race here is narrower than the one try_proceed() fixes:
        a burst of concurrent wrong-password guesses can still each pass the
        blocked() pre-check before enough failures are recorded to trip the
        lock, so a determined concurrent attacker may get a handful of extra
        guesses right at the threshold. It still locks out reliably once
        failures accumulate -- this isn't an unbounded bypass -- but closing
        it fully would mean serializing password verification itself behind
        the same write lock, which costs every legitimate login too."""
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO rate_limit_events (rl_key, at) VALUES (?, ?)",
            (key, datetime.now(timezone.utc).isoformat()),
        )
        conn.execute(
            "DELETE FROM rate_limit_events WHERE rl_key = ? AND at <= ?",
            (key, self._cutoff()),
        )
        conn.commit()
        conn.close()

    def reset(self, key: str) -> None:
        conn = db.get_conn()
        conn.execute("DELETE FROM rate_limit_events WHERE rl_key = ?", (key,))
        conn.commit()
        conn.close()


def current_clinician_id(request: Request) -> str | None:
    return request.session.get("clinician_id")


def current_student_id(request: Request) -> str | None:
    return request.session.get("student_id")


def current_clinician_role(request: Request) -> str | None:
    return request.session.get("clinician_role")


def require_clinician(request: Request):
    """Returns a RedirectResponse if not logged in as a clinician, else None."""
    if not current_clinician_id(request):
        return RedirectResponse("/clinician/login", status_code=303)
    return None


def require_supervisor(request: Request):
    """Returns a RedirectResponse unless logged in as a clinician with the
    supervisor role. A supervisor sees which students are flagged and who's
    assigned to them, not raw journal entries -- see /supervisor/flags."""
    if not current_clinician_id(request):
        return RedirectResponse("/clinician/login", status_code=303)
    if current_clinician_role(request) != "supervisor":
        return RedirectResponse("/clinician/students", status_code=303)
    return None


def require_student(request: Request):
    """Returns a RedirectResponse if not logged in as a student, else None."""
    if not current_student_id(request):
        return RedirectResponse("/student/login", status_code=303)
    return None
