import html
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()  # no-op if there's no .env; real env vars always win either way.

from fastapi import BackgroundTasks, FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import ai, auth, crypto, db, notify, sso

APP_DIR = os.path.dirname(__file__)

@asynccontextmanager
async def _lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Sike (pilot build)", lifespan=_lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ.get("SESSION_SECRET", "dev-only-secret"),
    same_site="strict",
    https_only=os.environ.get("SIKE_HTTPS_ONLY") == "1",
    # Starlette re-issues the cookie with a fresh max_age on every response,
    # so in practice this is a sliding/idle timeout, not a fixed login-time
    # deadline. 8h by default: long enough for one sitting, short enough to
    # bound how long a stolen cookie stays valid. No previous version set
    # this at all, which meant Starlette's own default (2 weeks) applied.
    max_age=int(os.environ.get("SIKE_SESSION_MAX_AGE_SECONDS", str(8 * 60 * 60))),
)
app.mount("/static", StaticFiles(directory=os.path.join(APP_DIR, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(APP_DIR, "templates"))

# Borrowed from claude_duet's build (src/server.js sets the same headers): a
# pilot server handling journal text is worth defending even though it's small.
# style-src needs 'unsafe-inline': the templates use inline style="margin-top:
# ..." attributes (static, not user-data-derived) -- tightening that further
# would mean moving every one of those to a CSS class first.
_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' fonts.googleapis.com; "
        "font-src fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    for key, value in _SECURITY_HEADERS.items():
        response.headers[key] = value
    return response


# All rate limits are SQLite-backed (app/auth.py's RateLimiter), so they hold
# across restarts and multiple worker processes, unlike an in-memory dict.
# Thresholds are env-configurable, not because real usage data exists yet to
# tune them against (it doesn't), but so tuning them later is a config change,
# not a code change, once real pilot traffic shows what the right numbers are.
def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, str(default)))


# Two policy settings picked up from claude_duet's build, which turned the
# same two open questions (OPEN_DECISIONS.md items 2 and 3) into settings
# instead of a hardcoded answer. Defaults match this app's existing, already-
# shipped behaviour, so leaving either unset changes nothing.
def _flags_when_not_sharing() -> str:
    """'full_access' (default, current behaviour): a clinician keeps access
    to a student's existing entries/flags even after consent is withdrawn.
    'hidden': the student disappears from the clinician entirely once not
    sharing, flags included. 'flag_only': hidden from the normal list, but a
    separate pseudonym-and-count-only row still shows an existing flag, with
    no entry content and no link into their journal."""
    mode = os.environ.get("SIKE_FLAGS_WHEN_NOT_SHARING", "full_access").strip().lower()
    return mode if mode in ("full_access", "flag_only", "hidden") else "full_access"


def _tell_students_about_summaries() -> bool:
    """Whether the consent screen tells students a clinician summary exists
    at all. Default true, matching the wording this app already shipped with."""
    return os.environ.get("SIKE_TELL_STUDENTS_ABOUT_SUMMARIES", "true").strip().lower() not in ("0", "false", "no", "off")


_login_throttle = auth.RateLimiter(
    max_events=_env_int("SIKE_RATE_LOGIN_MAX", 8), window_seconds=_env_int("SIKE_RATE_LOGIN_WINDOW_SECONDS", 15 * 60)
)
_mock_sso_throttle = auth.RateLimiter(
    max_events=_env_int("SIKE_RATE_MOCK_SSO_MAX", 20), window_seconds=_env_int("SIKE_RATE_MOCK_SSO_WINDOW_SECONDS", 15 * 60)
)
_journal_throttle = auth.RateLimiter(
    max_events=_env_int("SIKE_RATE_JOURNAL_MAX", 30), window_seconds=_env_int("SIKE_RATE_JOURNAL_WINDOW_SECONDS", 10 * 60)
)
_perspective_throttle = auth.RateLimiter(
    max_events=_env_int("SIKE_RATE_PERSPECTIVE_MAX", 15), window_seconds=_env_int("SIKE_RATE_PERSPECTIVE_WINDOW_SECONDS", 10 * 60)
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


# ---------- home ----------

@app.get("/")
def home(request: Request):
    return templates.TemplateResponse(request, "home.html")


@app.get("/health")
def health():
    # Unauthenticated on purpose -- this is what nginx/systemd/a load balancer
    # probes, not a page a logged-in user ever sees. Actually touches the DB
    # (not just "the process is alive") so a corrupt/missing/locked database
    # shows up as unhealthy instead of a false "ok".
    try:
        conn = db.get_conn()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        return {"status": "ok"}
    except Exception as exc:
        return JSONResponse({"status": "error", "detail": type(exc).__name__}, status_code=503)


# ---------- student: SSO / mock login + consent + journal ----------

@app.get("/student/login")
def student_login(request: Request):
    conn = db.get_conn()
    students = conn.execute("SELECT id, display_name, university_ref FROM students ORDER BY display_name").fetchall()
    conn.close()
    return templates.TemplateResponse(request, "student_login.html", {
        "students": students,
        "sso_configured": sso.is_configured(),
    })


@app.get("/student/sso/login")
async def student_sso_login(request: Request):
    if not sso.is_configured():
        return RedirectResponse("/student/login", status_code=303)
    redirect_uri = request.url_for("student_sso_callback")
    return await sso.oauth.university.authorize_redirect(request, redirect_uri)


@app.get("/student/sso/callback")
async def student_sso_callback(request: Request):
    if not sso.is_configured():
        return RedirectResponse("/student/login", status_code=303)

    token = await sso.oauth.university.authorize_access_token(request)
    userinfo = token.get("userinfo")
    if not userinfo or not userinfo.get("sub"):
        return RedirectResponse("/student/login", status_code=303)

    subject = userinfo["sub"]
    display_name = userinfo.get("name") or userinfo.get("email") or "Student"

    conn = db.get_conn()
    student = conn.execute("SELECT id FROM students WHERE sso_subject = ?", (subject,)).fetchone()
    if not student:
        # First login for this university subject id: provision a record.
        # Deliberately NOT auto-assigning a clinician here -- that's a manual
        # pilot-scale step (see seed.py), same as every other student record.
        # A student with no assigned clinician can still journal; they just
        # won't have anyone see a summary until assigned.
        student_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO students (id, university_ref, display_name, sso_subject, consented_at) VALUES (?, ?, ?, ?, NULL)",
            (student_id, subject, display_name, subject),
        )
        conn.commit()
    else:
        student_id = student["id"]
    conn.close()

    request.session.clear()
    request.session["student_id"] = student_id
    return RedirectResponse("/student/journal", status_code=303)


@app.post("/student/login/{student_id}")
def student_login_as(request: Request, student_id: str):
    # Stand-in for real SSO while OIDC_ISSUER/OIDC_CLIENT_ID/OIDC_CLIENT_SECRET
    # aren't set (see app/sso.py) -- an open list to click through, not a real
    # identity check, so it's rate-limited per IP like any other unauthenticated
    # action that grants a session.
    ip_key = f"mock_sso:{_client_ip(request)}"
    # try_proceed(), not blocked()+record(): every attempt counts regardless
    # of outcome, so checking the cap and counting this one must be the same
    # atomic step -- see auth.RateLimiter.try_proceed()'s docstring for why
    # the separate-calls version let real concurrent load overshoot the cap.
    if not _mock_sso_throttle.try_proceed(ip_key):
        return RedirectResponse("/student/login", status_code=303)

    conn = db.get_conn()
    student = conn.execute("SELECT id FROM students WHERE id = ?", (student_id,)).fetchone()
    conn.close()
    if not student:
        return RedirectResponse("/student/login", status_code=303)
    request.session.clear()
    request.session["student_id"] = student_id
    return RedirectResponse("/student/journal", status_code=303)


@app.get("/student/logout")
def student_logout(request: Request):
    request.session.pop("student_id", None)
    return RedirectResponse("/student/login", status_code=303)


@app.get("/student/consent")
def student_consent_get(request: Request):
    redirect = auth.require_student(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(request, "student_consent.html", {
        "tell_about_summaries": _tell_students_about_summaries(),
    })


@app.post("/student/consent")
def student_consent_post(request: Request):
    redirect = auth.require_student(request)
    if redirect:
        return redirect
    student_id = auth.current_student_id(request)
    conn = db.get_conn()
    conn.execute("UPDATE students SET consented_at = ? WHERE id = ?", (now_iso(), student_id))
    conn.execute(
        "INSERT INTO consent_log (id, student_id, action, at) VALUES (?, ?, 'granted', ?)",
        (str(uuid.uuid4()), student_id, now_iso()),
    )
    conn.commit()
    conn.close()
    return RedirectResponse("/student/journal", status_code=303)


@app.post("/student/consent/withdraw")
def student_consent_withdraw(request: Request):
    redirect = auth.require_student(request)
    if redirect:
        return redirect
    student_id = auth.current_student_id(request)
    conn = db.get_conn()
    # Deliberately does not touch existing journal_entries or their
    # crisis_flag: a clinician who already saw a flag keeps seeing it. Only
    # new entries are blocked, via the same `consented_at IS NULL` check every
    # write route already uses. This is a judgment call, not a settled policy
    # -- see OPEN_DECISIONS.md.
    conn.execute("UPDATE students SET consented_at = NULL WHERE id = ?", (student_id,))
    conn.execute(
        "INSERT INTO consent_log (id, student_id, action, at) VALUES (?, ?, 'withdrawn', ?)",
        (str(uuid.uuid4()), student_id, now_iso()),
    )
    conn.commit()
    conn.close()
    return RedirectResponse("/student/consent", status_code=303)


def _load_entry(row) -> dict:
    return {
        **dict(row),
        "entry_text": crypto.decrypt(row["entry_text"]),
        "ai_reflection": crypto.decrypt(row["ai_reflection"]) if row["ai_reflection"] else None,
    }


def _load_plan(row) -> dict:
    return {**dict(row), "plan_text": crypto.decrypt(row["plan_text"])}


def _mood_trend_svg(moods: list[dict]) -> str | None:
    """A small inline sparkline (oldest -> newest) of 1-5 mood ratings.
    None if there are fewer than 2 points -- a single dot isn't a trend.
    Not a table/chart with multiple series, so no legend is needed; the
    text alternative (aria-label) and a per-point <title> stand in for an
    interactive hover layer, which a glanceable static trend doesn't need."""
    if len(moods) < 2:
        return None
    width, height, pad = 220, 40, 6
    n = len(moods)
    xs = [pad + i * (width - 2 * pad) / (n - 1) for i in range(n)]
    ys = [height - pad - (m["mood"] - 1) / 4 * (height - 2 * pad) for m in moods]
    points_attr = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    circles = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="var(--accent)">'
        f'<title>{html.escape(m["created_at"][:10])} &middot; mood {m["mood"]}/5</title></circle>'
        for x, y, m in zip(xs, ys, moods)
    )
    values_text = ", ".join(str(m["mood"]) for m in moods)
    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="Mood trend, oldest to newest, scale 1 to 5: {values_text}">'
        f'<polyline points="{points_attr}" fill="none" stroke="var(--accent)" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round"/>{circles}</svg>'
    )


def _mood_points(conn, student_id: str, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        """SELECT created_at, mood FROM journal_entries
           WHERE student_id = ? AND mood IS NOT NULL ORDER BY created_at ASC""",
        (student_id,),
    ).fetchall()
    return [{"created_at": r["created_at"], "mood": r["mood"]} for r in rows][-limit:]


def _recent_entries_for_memory(conn, student_id: str, before_created_at: str, limit: int = 2) -> list[dict]:
    """Up to `limit` of this student's own entries strictly before
    before_created_at, for the AI reflection's light callback continuity.
    Crisis-flagged entries are deliberately excluded -- a casual callback to
    something flagged as possible distress ("last time you said you wanted to
    die, how'd that go?") is exactly the wrong tone for a callback feature."""
    rows = conn.execute(
        """SELECT entry_text, created_at FROM journal_entries
           WHERE student_id = ? AND created_at < ? AND crisis_flag = 0
           ORDER BY created_at DESC LIMIT ?""",
        (student_id, before_created_at, limit),
    ).fetchall()
    return [
        {"created_at": r["created_at"], "entry_text": crypto.decrypt(r["entry_text"])[:400]}
        for r in rows
    ]


# A student journaling regularly over a semester, or a clinician's caseload
# history, would otherwise load every entry on every page view forever --
# fine at a handful of entries, not fine months in. Page size is
# configurable for the same reason the rate-limit thresholds are: a guess
# now, a config change (not a code change) once real usage shows what's
# actually comfortable to scroll through.
PAGE_SIZE = int(os.environ.get("SIKE_PAGE_SIZE", "10"))


def _paged_entries(conn, student_id: str, page: int):
    total = conn.execute(
        "SELECT COUNT(*) FROM journal_entries WHERE student_id = ?", (student_id,)
    ).fetchone()[0]
    total_pages = max(1, -(-total // PAGE_SIZE))  # ceil division
    page = max(1, min(page, total_pages))
    rows = conn.execute(
        "SELECT * FROM journal_entries WHERE student_id = ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
        (student_id, PAGE_SIZE, (page - 1) * PAGE_SIZE),
    ).fetchall()
    return [_load_entry(r) for r in rows], page, total_pages


def _page_containing_entry(conn, student_id: str, entry_id: str) -> int:
    """Which page a given entry falls on, so re-rendering after an action on
    that entry (e.g. "another perspective") shows the page it's actually on,
    not always page 1."""
    row = conn.execute(
        """SELECT COUNT(*) FROM journal_entries
           WHERE student_id = ? AND created_at > (SELECT created_at FROM journal_entries WHERE id = ?)""",
        (student_id, entry_id),
    ).fetchone()
    newer_count = row[0] if row else 0
    return (newer_count // PAGE_SIZE) + 1


def _render_student_journal(request: Request, student, second_perspective=None, page=1):
    student_id = student["id"]
    conn = db.get_conn()
    entries, page, total_pages = _paged_entries(conn, student_id, page)
    mood_svg = _mood_trend_svg(_mood_points(conn, student_id))

    latest_plan = conn.execute(
        "SELECT * FROM flight_plans WHERE student_id = ? ORDER BY created_at DESC LIMIT 1",
        (student_id,),
    ).fetchone()

    unseen_plan = None
    if latest_plan and not latest_plan["seen_by_student"] and second_perspective is None:
        unseen_plan = _load_plan(latest_plan)
        conn.execute("UPDATE flight_plans SET seen_by_student = 1 WHERE id = ?", (latest_plan["id"],))
        conn.commit()

    past_plans = [
        _load_plan(r) for r in conn.execute(
            "SELECT * FROM flight_plans WHERE student_id = ? ORDER BY created_at DESC",
            (student_id,),
        ).fetchall()
    ]
    conn.close()

    return templates.TemplateResponse(request, "student_journal.html", {
        "student": student,
        "entries": entries,
        "page": page,
        "total_pages": total_pages,
        "unseen_plan": unseen_plan,
        "past_plans": past_plans,
        "personas": ai.PERSONAS,
        "second_perspective": second_perspective,
        "mood_svg": mood_svg,
    })


@app.get("/student/journal")
def student_journal(request: Request):
    redirect = auth.require_student(request)
    if redirect:
        return redirect
    student_id = auth.current_student_id(request)

    conn = db.get_conn()
    student = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    conn.close()
    if not student["consented_at"]:
        return RedirectResponse("/student/consent", status_code=303)

    try:
        page = int(request.query_params.get("page", "1"))
    except ValueError:
        page = 1
    return _render_student_journal(request, student, page=page)


@app.post("/student/journal/entry")
def student_journal_entry(
    request: Request,
    background_tasks: BackgroundTasks,
    persona: str = Form(...),
    intensity: str = Form(...),
    entry_text: str = Form(...),
    mood: str = Form(None),
):
    redirect = auth.require_student(request)
    if redirect:
        return redirect
    student_id = auth.current_student_id(request)

    # Optional 1-5 mood rating. Anything else typed/forged (blank, out of
    # range, non-numeric) is silently treated as "skipped" rather than
    # rejecting the whole entry -- a student's journal entry is never lost
    # over a malformed mood value.
    mood_value = None
    if mood and mood.strip().isdigit() and 1 <= int(mood.strip()) <= 5:
        mood_value = int(mood.strip())

    throttle_key = f"journal_entry:{student_id}"
    # Cheap early exit if already well over the cap -- the real enforcement
    # point is the atomic try_proceed() call below, kept exactly where
    # record() used to fire (after validation/consent), so an invalid or
    # unconsented submission still doesn't consume quota, same as before.
    if _journal_throttle.blocked(throttle_key):
        return RedirectResponse("/student/journal", status_code=303)

    # Defense in depth: consent and input validity are checked again here, not
    # just on the page that renders the form, since a request can always be
    # replayed or forged directly against this endpoint.
    entry_text = entry_text.strip()
    if persona not in ai.PERSONAS or intensity not in ai.INTENSITY_INSTRUCTIONS or not entry_text:
        return RedirectResponse("/student/journal", status_code=303)

    conn = db.get_conn()
    student = conn.execute(
        """SELECT s.consented_at, s.display_name, c.email AS clinician_email, s.assigned_clinician_id
           FROM students s LEFT JOIN clinicians c ON c.id = s.assigned_clinician_id
           WHERE s.id = ?""",
        (student_id,),
    ).fetchone()
    if not student or not student["consented_at"]:
        conn.close()
        return RedirectResponse("/student/consent", status_code=303)

    if not _journal_throttle.try_proceed(throttle_key):
        conn.close()
        return RedirectResponse("/student/journal", status_code=303)

    crisis = ai.looks_crisis(entry_text)
    entry_id = str(uuid.uuid4())
    created_at = now_iso()

    # Save the entry first, AI call second: an AI failure (timeout, bad model
    # name, Anthropic outage) must never lose a student's journal entry.
    conn.execute(
        """INSERT INTO journal_entries
           (id, student_id, persona, intensity, entry_text, ai_reflection, crisis_flag, created_at, mood)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (entry_id, student_id, persona, intensity, crypto.encrypt(entry_text), None, int(crisis), created_at, mood_value),
    )
    conn.commit()
    conn.close()

    if crisis:
        # Fire-and-forget: a slow or down SMTP relay must never delay the
        # student's own save/redirect. Every attempt (sent or not) is logged
        # to escalation_log regardless -- see app/notify.py.
        background_tasks.add_task(
            notify.send_crisis_alert, entry_id, student["display_name"],
            student["clinician_email"], student["assigned_clinician_id"], student_id,
        )

    # Skip memory context entirely on a crisis-flagged entry -- the reflection
    # should stay fully present-focused on the escalation, not pulled toward
    # a casual callback to something unrelated from last week.
    prior_entries = None
    if not crisis:
        mem_conn = db.get_conn()
        prior_entries = _recent_entries_for_memory(mem_conn, student_id, created_at)
        mem_conn.close()

    try:
        reflection = ai.reflect_on_entry(persona, intensity, entry_text, crisis, prior_entries=prior_entries)
    except Exception:
        reflection = "Reflection unavailable right now. Your entry was saved; try reopening it in a moment."

    conn = db.get_conn()
    conn.execute(
        "UPDATE journal_entries SET ai_reflection = ? WHERE id = ? AND student_id = ?",
        (crypto.encrypt(reflection), entry_id, student_id),
    )
    conn.commit()
    conn.close()
    return RedirectResponse("/student/journal", status_code=303)


@app.post("/student/journal/entry/{entry_id}/another_perspective")
def another_perspective(request: Request, entry_id: str, persona: str = Form(...)):
    redirect = auth.require_student(request)
    if redirect:
        return redirect
    student_id = auth.current_student_id(request)
    if persona not in ai.PERSONAS:
        return RedirectResponse("/student/journal", status_code=303)

    throttle_key = f"another_perspective:{student_id}"
    if _perspective_throttle.blocked(throttle_key):
        return RedirectResponse("/student/journal", status_code=303)

    conn = db.get_conn()
    student = conn.execute(
        "SELECT * FROM students WHERE id = ? AND consented_at IS NOT NULL", (student_id,)
    ).fetchone()
    if not student:
        conn.close()
        return RedirectResponse("/student/consent", status_code=303)

    entry = conn.execute(
        "SELECT * FROM journal_entries WHERE id = ? AND student_id = ?", (entry_id, student_id)
    ).fetchone()
    if not entry:
        conn.close()
        return _render_student_journal(request, student)
    # Render whichever page this entry actually falls on, not always page 1
    # -- with pagination, the entry being asked about might be on page 2+.
    target_page = _page_containing_entry(conn, student_id, entry_id)
    conn.close()

    if not _perspective_throttle.try_proceed(throttle_key):
        return RedirectResponse("/student/journal", status_code=303)

    entry_text = crypto.decrypt(entry["entry_text"])
    entry_crisis = bool(entry["crisis_flag"])
    prior_entries = None
    if not entry_crisis:
        mem_conn = db.get_conn()
        prior_entries = _recent_entries_for_memory(mem_conn, student_id, entry["created_at"])
        mem_conn.close()

    try:
        text = ai.reflect_on_entry(persona, entry["intensity"], entry_text, entry_crisis, prior_entries=prior_entries)
    except Exception:
        text = "Reflection unavailable right now. Please try again in a moment."

    # The second perspective's text is rendered straight into this response and
    # never written to the session cookie: a signed cookie is still readable by
    # the browser it sits in, and journal-derived text doesn't belong there.
    second_perspective = {"entry_id": entry_id, "persona": persona, "text": text}
    return _render_student_journal(request, student, second_perspective=second_perspective, page=target_page)


# ---------- clinician ----------

@app.get("/clinician/login")
def clinician_login_get(request: Request):
    return templates.TemplateResponse(request, "clinician_login.html", {"error": None})


@app.post("/clinician/login")
def clinician_login_post(request: Request, username: str = Form(...), password: str = Form(...)):
    # Keyed by IP *and* username, not username alone: otherwise anyone who
    # knows a real counsellor's username could lock them out of their own
    # dashboard (and so out of crisis flags) just by guessing the password
    # wrong 8 times from one request.
    client_ip = _client_ip(request)
    throttle_key = f"clinician:{client_ip}:{username.strip().lower()}"
    if _login_throttle.blocked(throttle_key):
        return templates.TemplateResponse(
            request, "clinician_login.html",
            {"error": "Too many attempts. Try again in a few minutes."},
        )

    conn = db.get_conn()
    clinician = conn.execute("SELECT * FROM clinicians WHERE username = ?", (username,)).fetchone()
    conn.close()

    # Even for a username that doesn't exist, run a real hash comparison against
    # a fixed dummy hash, so "wrong password" and "no such user" take the same
    # time and can't be told apart by timing (same idea as claude_duet's build).
    if clinician:
        password_ok = auth.verify_password(password, clinician["salt"], clinician["password_hash"])
    else:
        auth.verify_password(password, auth.DUMMY_SALT, auth.DUMMY_HASH)
        password_ok = False

    if not clinician or not password_ok:
        _login_throttle.record(throttle_key)
        return templates.TemplateResponse(
            request, "clinician_login.html", {"error": "Incorrect username or password."}
        )

    _login_throttle.reset(throttle_key)
    request.session.clear()
    request.session["clinician_id"] = clinician["id"]
    request.session["clinician_role"] = clinician["role"]
    if clinician["role"] == "supervisor":
        return RedirectResponse("/supervisor/flags", status_code=303)
    return RedirectResponse("/clinician/students", status_code=303)


@app.get("/clinician/logout")
def clinician_logout(request: Request):
    request.session.pop("clinician_id", None)
    request.session.pop("clinician_role", None)
    return RedirectResponse("/clinician/login", status_code=303)


def _students_for_clinician(conn, clinician_id: str):
    if _flags_when_not_sharing() == "full_access":
        return conn.execute(
            "SELECT * FROM students WHERE assigned_clinician_id = ? ORDER BY display_name",
            (clinician_id,),
        ).fetchall()
    # hidden / flag_only: a student who withdrew (or never gave) consent is
    # excluded from the normal list -- see OPEN_DECISIONS.md item 2.
    return conn.execute(
        "SELECT * FROM students WHERE assigned_clinician_id = ? AND consented_at IS NOT NULL ORDER BY display_name",
        (clinician_id,),
    ).fetchall()


def _unshared_flagged_students(conn, clinician_id: str):
    """flag_only mode only: students not currently sharing who have at least
    one crisis-flagged entry from while they were. Pseudonym and count only
    -- no entry content, and nothing here links into their journal."""
    return conn.execute(
        """SELECT s.id, s.display_name, COUNT(*) AS flagged_count, MAX(j.created_at) AS latest_flag_at
           FROM students s JOIN journal_entries j ON j.student_id = s.id
           WHERE s.assigned_clinician_id = ? AND s.consented_at IS NULL AND j.crisis_flag = 1
           GROUP BY s.id
           ORDER BY latest_flag_at DESC""",
        (clinician_id,),
    ).fetchall()


def _student_if_assigned(conn, student_id: str, clinician_id: str):
    if _flags_when_not_sharing() == "full_access":
        return conn.execute(
            "SELECT * FROM students WHERE id = ? AND assigned_clinician_id = ?",
            (student_id, clinician_id),
        ).fetchone()
    # hidden / flag_only: no content access once not sharing, same reasoning
    # as _students_for_clinician above.
    return conn.execute(
        "SELECT * FROM students WHERE id = ? AND assigned_clinician_id = ? AND consented_at IS NOT NULL",
        (student_id, clinician_id),
    ).fetchone()


@app.get("/clinician/students")
def clinician_students(request: Request):
    redirect = auth.require_clinician(request)
    if redirect:
        return redirect
    clinician_id = auth.current_clinician_id(request)

    conn = db.get_conn()
    students = _students_for_clinician(conn, clinician_id)

    rows = []
    for s in students:
        last_entry = conn.execute(
            "SELECT created_at FROM journal_entries WHERE student_id = ? ORDER BY created_at DESC LIMIT 1",
            (s["id"],),
        ).fetchone()
        has_crisis = conn.execute(
            "SELECT 1 FROM journal_entries WHERE student_id = ? AND crisis_flag = 1 LIMIT 1",
            (s["id"],),
        ).fetchone()
        rows.append({
            "student": s,
            "last_entry_at": last_entry["created_at"] if last_entry else None,
            "has_crisis_flag": bool(has_crisis),
        })

    unshared_flagged = (
        _unshared_flagged_students(conn, clinician_id) if _flags_when_not_sharing() == "flag_only" else []
    )
    conn.close()

    # Flagged students first, same reasoning as claude_duet's listStudents query:
    # whoever needs attention should never be scrolled past. Two stable sorts,
    # not one combined key: most-recently-active first within each group,
    # rather than oldest-first / no-entries-first.
    rows.sort(key=lambda r: r["last_entry_at"] or "", reverse=True)
    rows.sort(key=lambda r: not r["has_crisis_flag"])
    return templates.TemplateResponse(request, "clinician_students.html", {
        "rows": rows,
        "unshared_flagged": unshared_flagged,
    })


@app.get("/clinician/students/{student_id}")
def clinician_student_detail(request: Request, student_id: str):
    redirect = auth.require_clinician(request)
    if redirect:
        return redirect
    clinician_id = auth.current_clinician_id(request)

    conn = db.get_conn()
    student = _student_if_assigned(conn, student_id, clinician_id)
    if not student:
        conn.close()
        return RedirectResponse("/clinician/students", status_code=303)

    try:
        page = int(request.query_params.get("page", "1"))
    except ValueError:
        page = 1
    entries, page, total_pages = _paged_entries(conn, student_id, page)
    mood_svg = _mood_trend_svg(_mood_points(conn, student_id))

    # Deliberately a separate query, not entries[0] -- entries is now just
    # the current page, and on page 2+ its first row is not the true latest
    # entry overall. Getting this wrong would mean a summary silently stops
    # noticing new entries once the list is more than one page long.
    latest_row = conn.execute(
        "SELECT id FROM journal_entries WHERE student_id = ? ORDER BY created_at DESC LIMIT 1",
        (student_id,),
    ).fetchone()
    latest_entry_id = latest_row["id"] if latest_row else None

    # Independent of pagination/page on purpose: the banner must reflect
    # "any flagged entry ever", not just whichever page happens to be open.
    has_any_crisis_flag = bool(conn.execute(
        "SELECT 1 FROM journal_entries WHERE student_id = ? AND crisis_flag = 1 LIMIT 1", (student_id,)
    ).fetchone())

    # Cache keyed by (student_id, clinician_id): if this student is ever
    # reassigned, the newly assigned clinician has no cached row yet, so a
    # summary regenerates for them instead of silently showing a summary the
    # previous clinician generated.
    cache = conn.execute(
        "SELECT * FROM summary_cache WHERE student_id = ? AND clinician_id = ?",
        (student_id, clinician_id),
    ).fetchone()
    needs_regen = (not cache) or (cache["covers_entries_up_to"] != latest_entry_id)

    plans = [
        _load_plan(r) for r in conn.execute(
            "SELECT * FROM flight_plans WHERE student_id = ? ORDER BY created_at DESC",
            (student_id,),
        ).fetchall()
    ]
    conn.close()

    summary_text = crypto.decrypt(cache["summary_text"]) if cache and not needs_regen else None
    return templates.TemplateResponse(request, "clinician_student_detail.html", {
        "student": student,
        "entries": entries,
        "page": page,
        "total_pages": total_pages,
        "plans": plans,
        "summary_text": summary_text,
        "needs_regen": needs_regen,
        "has_any_crisis_flag": has_any_crisis_flag,
        "mood_svg": mood_svg,
    })


@app.post("/clinician/students/{student_id}/summary/regenerate")
def regenerate_summary(request: Request, student_id: str):
    redirect = auth.require_clinician(request)
    if redirect:
        return redirect
    clinician_id = auth.current_clinician_id(request)

    conn = db.get_conn()
    student = _student_if_assigned(conn, student_id, clinician_id)
    if not student:
        conn.close()
        return RedirectResponse("/clinician/students", status_code=303)

    entries = conn.execute(
        "SELECT * FROM journal_entries WHERE student_id = ? ORDER BY created_at DESC",
        (student_id,),
    ).fetchall()
    entries_dicts = [
        {
            "persona": e["persona"], "intensity": e["intensity"],
            "entry_text": crypto.decrypt(e["entry_text"]),
            "created_at": e["created_at"], "crisis_flag": bool(e["crisis_flag"]),
        }
        for e in entries
    ]

    try:
        summary_text, _ = ai.summarize_entries(entries_dicts)
    except Exception:
        conn.close()
        return RedirectResponse(f"/clinician/students/{student_id}", status_code=303)

    # The risk line is written by this code from the stored flags, not left to
    # the model to mention or phrase well: it must be there even in stub mode,
    # if the API is down, or if the model words things differently. Same
    # reasoning as claude_duet's build.
    if any(e["crisis_flag"] for e in entries_dicts):
        summary_text = (
            "POSSIBLE DISTRESS: review the flagged entries below and follow your "
            "clinical escalation process.\n\n" + summary_text
        )

    latest_entry_id = entries[0]["id"] if entries else ""

    conn.execute(
        """INSERT INTO summary_cache (student_id, clinician_id, summary_text, generated_at, covers_entries_up_to)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(student_id) DO UPDATE SET
             clinician_id=excluded.clinician_id,
             summary_text=excluded.summary_text,
             generated_at=excluded.generated_at,
             covers_entries_up_to=excluded.covers_entries_up_to""",
        (student_id, clinician_id, crypto.encrypt(summary_text), now_iso(), latest_entry_id),
    )
    conn.commit()
    conn.close()
    return RedirectResponse(f"/clinician/students/{student_id}", status_code=303)


@app.post("/clinician/students/{student_id}/flight_plan")
def send_flight_plan(request: Request, student_id: str, plan_text: str = Form(...)):
    redirect = auth.require_clinician(request)
    if redirect:
        return redirect
    clinician_id = auth.current_clinician_id(request)

    plan_text = plan_text.strip()
    if not plan_text:
        return RedirectResponse(f"/clinician/students/{student_id}", status_code=303)

    conn = db.get_conn()
    student = _student_if_assigned(conn, student_id, clinician_id)
    if not student:
        conn.close()
        return RedirectResponse("/clinician/students", status_code=303)

    conn.execute(
        """INSERT INTO flight_plans (id, student_id, clinician_id, plan_text, created_at, seen_by_student)
           VALUES (?, ?, ?, ?, ?, 0)""",
        (str(uuid.uuid4()), student_id, clinician_id, crypto.encrypt(plan_text), now_iso()),
    )
    conn.commit()
    conn.close()
    return RedirectResponse(f"/clinician/students/{student_id}", status_code=303)


def _usage_window_rows(conn, student_filter_sql: str, params: tuple) -> dict:
    since_30d = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    since_7d = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()

    total_entries = conn.execute(
        f"SELECT COUNT(*) FROM journal_entries j JOIN students s ON s.id = j.student_id WHERE {student_filter_sql}",
        params,
    ).fetchone()[0]
    entries_30d = conn.execute(
        f"SELECT COUNT(*) FROM journal_entries j JOIN students s ON s.id = j.student_id "
        f"WHERE {student_filter_sql} AND j.created_at > ?",
        params + (since_30d,),
    ).fetchone()[0]
    active_students_7d = conn.execute(
        f"SELECT COUNT(DISTINCT j.student_id) FROM journal_entries j JOIN students s ON s.id = j.student_id "
        f"WHERE {student_filter_sql} AND j.created_at > ?",
        params + (since_7d,),
    ).fetchone()[0]
    crisis_flags_30d = conn.execute(
        f"SELECT COUNT(*) FROM journal_entries j JOIN students s ON s.id = j.student_id "
        f"WHERE {student_filter_sql} AND j.crisis_flag = 1 AND j.created_at > ?",
        params + (since_30d,),
    ).fetchone()[0]
    return {
        "total_entries": total_entries,
        "entries_30d": entries_30d,
        "active_students_7d": active_students_7d,
        "crisis_flags_30d": crisis_flags_30d,
    }


@app.get("/clinician/usage")
def clinician_usage(request: Request):
    redirect = auth.require_clinician(request)
    if redirect:
        return redirect
    clinician_id = auth.current_clinician_id(request)
    conn = db.get_conn()
    total_students = conn.execute(
        "SELECT COUNT(*) FROM students WHERE assigned_clinician_id = ?", (clinician_id,)
    ).fetchone()[0]
    stats = _usage_window_rows(conn, "s.assigned_clinician_id = ?", (clinician_id,))
    conn.close()
    stats["total_students"] = total_students
    return templates.TemplateResponse(request, "usage.html", {"stats": stats, "scope": "your assigned students"})


# ---------- supervisor ----------

@app.get("/supervisor/flags")
def supervisor_flags(request: Request):
    redirect = auth.require_supervisor(request)
    if redirect:
        return redirect
    conn = db.get_conn()
    # Deliberately scoped to crisis flags and who's assigned, not raw journal
    # text: a supervisor's job here is "has this been picked up by someone",
    # not reading entries that belong to a different clinician's caseload.
    rows = conn.execute(
        """SELECT s.id AS student_id, s.display_name AS student_name,
                  c.display_name AS clinician_name, c.username AS clinician_username,
                  MAX(j.created_at) AS last_flag_at,
                  (SELECT COUNT(*) FROM escalation_log el WHERE el.student_id = s.id AND el.success = 1) AS alerts_sent
           FROM journal_entries j
           JOIN students s ON s.id = j.student_id
           LEFT JOIN clinicians c ON c.id = s.assigned_clinician_id
           WHERE j.crisis_flag = 1
           GROUP BY s.id
           ORDER BY last_flag_at DESC""",
    ).fetchall()
    conn.close()
    return templates.TemplateResponse(request, "supervisor_flags.html", {"rows": rows})


@app.get("/supervisor/usage")
def supervisor_usage(request: Request):
    redirect = auth.require_supervisor(request)
    if redirect:
        return redirect
    conn = db.get_conn()
    total_students = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
    stats = _usage_window_rows(conn, "1 = 1", ())
    conn.close()
    stats["total_students"] = total_students
    return templates.TemplateResponse(request, "usage.html", {"stats": stats, "scope": "all students"})
