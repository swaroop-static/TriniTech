"""Sends a crisis-escalation email the moment a flagged entry is saved.

This is the fix for the gap every build of this spec named and left open
(including claude_duet's own README): a flagged entry used to only surface
when the clinician next happened to open the dashboard, with no route to a
human outside that -- no supervisor awareness, no out-of-hours contact. This
still isn't a 24/7 clinical escalation service -- it's SMTP mail, which is
best-effort and can be delayed or land in spam -- but it's a real push
instead of a passive wait, and every attempt (one row per recipient) is
logged to `escalation_log` either way, so a missed send is at least visible,
not silent.

Configure via env vars (see .env.example): SIKE_SMTP_HOST/PORT/USERNAME/
PASSWORD/FROM, plus:
  SIKE_ESCALATION_CC    -- always-cc'd address (e.g. a safeguarding alias).
  SIKE_ESCALATION_EMAIL -- a distinct out-of-hours / no-clinician-assigned
                           escalation contact.
  SIKE_ESCALATION_WHEN  -- when SIKE_ESCALATION_EMAIL hears: "always",
                           "out_of_hours" (default) or "never". It also
                           hears whenever the student has no clinician
                           assigned, unless this is set to "never".
  SIKE_OFFICE_HOURS/SIKE_OFFICE_DAYS/SIKE_TIMEZONE -- what "out of hours"
                           means (default 09:00-17:00, Mon-Fri, Europe/London).
Every clinician with role='supervisor' and an email is cc'd automatically --
our schema has no per-trainee supervisor link (see OPEN_DECISIONS.md item 7),
so this is "every supervisor hears about every flag", which is fine at pilot
scale. The idea is picked up from claude_duet's build, which routes the same
alert to a trainee's specific supervisor; ours broadens to every supervisor
since there's no per-trainee link to narrow it with.

Without SIKE_SMTP_HOST set, this degrades the same way the AI calls do: it
logs the attempt as a no-op and the app keeps working. This still isn't a
24/7 clinical escalation service -- see OPEN_DECISIONS.md item 1.
"""
import os
import re
import smtplib
import ssl
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from . import db

_DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]  # matches datetime.weekday(): Mon=0


def _smtp_configured() -> bool:
    return bool(os.environ.get("SIKE_SMTP_HOST"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_office_days(spec: str | None) -> set[int]:
    """"Mon-Fri" or "Mon,Tue,Thu" -> a set of datetime.weekday() ints."""
    out: set[int] = set()
    for part in (spec or "Mon-Fri").lower().split(","):
        part = part.strip()
        a, _, b = part.partition("-")
        b = b or a
        try:
            ai, bi = _DAY_NAMES.index(a.strip()[:3]), _DAY_NAMES.index(b.strip()[:3])
        except ValueError:
            raise ValueError(f'SIKE_OFFICE_DAYS: can\'t read "{part}"')
        d = ai
        while True:
            out.add(d)
            if d == bi:
                break
            d = (d + 1) % 7
    return out


def _parse_office_hours(spec: str | None) -> tuple[int, int]:
    """"09:00-17:00" -> (540, 1020), in minutes since midnight."""
    m = re.match(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$", (spec or "09:00-17:00").strip())
    if not m:
        raise ValueError("SIKE_OFFICE_HOURS should look like 09:00-17:00")
    sh, sm, eh, em = (int(g) for g in m.groups())
    return sh * 60 + sm, eh * 60 + em


def _in_office_hours(at: datetime) -> bool:
    """Whether `at` (timezone-aware) falls inside configured office hours,
    evaluated in SIKE_TIMEZONE so DST etc. are handled correctly."""
    tz = ZoneInfo(os.environ.get("SIKE_TIMEZONE", "Europe/London"))
    local = at.astimezone(tz)
    days = _parse_office_days(os.environ.get("SIKE_OFFICE_DAYS"))
    start, end = _parse_office_hours(os.environ.get("SIKE_OFFICE_HOURS"))
    minutes = local.hour * 60 + local.minute
    return local.weekday() in days and start <= minutes < end


def _log(conn, entry_id: str, student_id: str, clinician_id: str | None, channel: str, success: bool, detail: str) -> None:
    conn.execute(
        """INSERT INTO escalation_log (id, journal_entry_id, student_id, clinician_id, channel, sent_at, success, detail)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), entry_id, student_id, clinician_id, channel, _now_iso(), int(success), detail),
    )
    conn.commit()


def _recipients(conn, clinician_email: str | None, clinician_id: str | None, at: datetime) -> list[tuple[str, str, str | None]]:
    """Returns (kind, address, clinician_id_for_log) tuples. kind is one of
    'clinician', 'cc', 'supervisor', 'escalation'."""
    out: list[tuple[str, str, str | None]] = []
    if clinician_email:
        out.append(("clinician", clinician_email, clinician_id))

    cc = os.environ.get("SIKE_ESCALATION_CC", "").strip()
    if cc:
        out.append(("cc", cc, None))

    for row in conn.execute(
        "SELECT id, email FROM clinicians WHERE role = 'supervisor' AND email IS NOT NULL AND email != ''"
    ).fetchall():
        out.append(("supervisor", row["email"], row["id"]))

    esc_email = os.environ.get("SIKE_ESCALATION_EMAIL", "").strip()
    if esc_email:
        esc_when = os.environ.get("SIKE_ESCALATION_WHEN", "out_of_hours").strip().lower()
        if esc_when not in ("always", "out_of_hours", "never"):
            esc_when = "out_of_hours"
        escalate = esc_when != "never" and (
            esc_when == "always"
            or not clinician_id  # no clinician assigned: the escalation contact hears too
            or (esc_when == "out_of_hours" and not _in_office_hours(at))
        )
        if escalate:
            out.append(("escalation", esc_email, None))
    return out


def send_crisis_alert(entry_id: str, student_display_name: str, clinician_email: str | None, clinician_id: str | None, student_id: str) -> None:
    """Best-effort; never raises. A failed send must not break journal saving."""
    conn = db.get_conn()
    try:
        if not _smtp_configured():
            _log(conn, entry_id, student_id, clinician_id, "email", False,
                 "SIKE_SMTP_HOST not set -- no escalation channel configured.")
            return

        recipients = _recipients(conn, clinician_email, clinician_id, datetime.now(timezone.utc))
        if not recipients:
            _log(conn, entry_id, student_id, clinician_id, "email", False,
                 "No clinician email and no escalation recipients configured.")
            return

        host = os.environ.get("SIKE_SMTP_HOST")
        port = int(os.environ.get("SIKE_SMTP_PORT", "587"))
        username = os.environ.get("SIKE_SMTP_USERNAME")
        password = os.environ.get("SIKE_SMTP_PASSWORD")
        sender = os.environ.get("SIKE_SMTP_FROM", "sike-alerts@localhost")
        note_by_kind = {
            "supervisor": " You are getting this as a supervisor.",
            "escalation": " You are getting this as the pilot's escalation contact.",
        }

        for kind, address, log_clinician_id in recipients:
            msg = EmailMessage()
            msg["Subject"] = "Sike: possible distress flagged in a student journal entry"
            msg["From"] = sender
            msg["To"] = address
            # Deliberately no entry text in the email body: the content is
            # sensitive, and an unencrypted SMTP relay is not somewhere to put
            # it. The alert's job is "go look now", not "here's the entry".
            msg.set_content(
                f"A journal entry from {student_display_name} was flagged as possible "
                f"distress just now ({_now_iso()}).\n\n"
                f"Open the dashboard and review it: this message intentionally does not "
                f"include the entry text.{note_by_kind.get(kind, '')}\n\n"
                f"This is an automated, best-effort alert. If you do not act on it, no "
                f"other channel currently escalates further -- see OPEN_DECISIONS.md."
            )
            try:
                context = ssl.create_default_context()
                with smtplib.SMTP(host, port, timeout=10) as server:
                    server.starttls(context=context)
                    if username and password:
                        server.login(username, password)
                    server.send_message(msg)
                _log(conn, entry_id, student_id, log_clinician_id, "email", True, f"Sent to {kind} ({address})")
            except Exception as exc:
                _log(conn, entry_id, student_id, log_clinician_id, "email", False,
                     f"{kind} ({address}): {type(exc).__name__}: {exc}")
    finally:
        conn.close()
