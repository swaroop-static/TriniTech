"""Tests for the two policy settings and the broader escalation routing
picked up from claude_duet's build -- see OPEN_DECISIONS.md items 1-3."""
from datetime import datetime, timezone

import pytest

from app import db, notify


# ---------- office-hours parsing (notify.py) ----------

def test_parse_office_days_range():
    assert notify._parse_office_days("Mon-Fri") == {0, 1, 2, 3, 4}


def test_parse_office_days_list():
    assert notify._parse_office_days("Mon,Wed,Fri") == {0, 2, 4}


def test_parse_office_days_wrapping_range():
    # Fri-Mon wraps across the week boundary rather than being empty/invalid.
    assert notify._parse_office_days("Fri-Mon") == {4, 5, 6, 0}


def test_parse_office_days_bad_input_raises():
    with pytest.raises(ValueError):
        notify._parse_office_days("Notaday")


def test_parse_office_hours():
    assert notify._parse_office_hours("09:00-17:00") == (9 * 60, 17 * 60)


def test_parse_office_hours_bad_input_raises():
    with pytest.raises(ValueError):
        notify._parse_office_hours("not a range")


def test_in_office_hours_true_during_a_weekday_afternoon(monkeypatch):
    monkeypatch.setenv("SIKE_TIMEZONE", "Europe/London")
    monkeypatch.setenv("SIKE_OFFICE_DAYS", "Mon-Fri")
    monkeypatch.setenv("SIKE_OFFICE_HOURS", "09:00-17:00")
    # 2026-12-16 is a Wednesday.
    at = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    assert notify._in_office_hours(at)


def test_in_office_hours_false_at_night(monkeypatch):
    monkeypatch.setenv("SIKE_TIMEZONE", "Europe/London")
    monkeypatch.setenv("SIKE_OFFICE_DAYS", "Mon-Fri")
    monkeypatch.setenv("SIKE_OFFICE_HOURS", "09:00-17:00")
    at = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)
    assert not notify._in_office_hours(at)


def test_in_office_hours_false_on_a_weekend(monkeypatch):
    monkeypatch.setenv("SIKE_TIMEZONE", "Europe/London")
    monkeypatch.setenv("SIKE_OFFICE_DAYS", "Mon-Fri")
    monkeypatch.setenv("SIKE_OFFICE_HOURS", "09:00-17:00")
    # 2026-12-19 is a Saturday.
    at = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    assert not notify._in_office_hours(at)


# ---------- recipient routing (notify.py) ----------

def _make_supervisor(username="sarah_sup", email="sarah@example.test"):
    import uuid

    from app import auth
    conn = db.get_conn()
    cid = str(uuid.uuid4())
    password_hash, salt = auth.hash_password("password123")
    conn.execute(
        "INSERT INTO clinicians (id, username, password_hash, salt, display_name, email, role) VALUES (?, ?, ?, ?, ?, ?, 'supervisor')",
        (cid, username, password_hash, salt, "Sarah", email),
    )
    conn.commit()
    conn.close()
    return cid


def test_supervisors_are_always_cc_d():
    sup_id = _make_supervisor()
    conn = db.get_conn()
    recipients = notify._recipients(conn, "clinician@example.test", "clin-1", datetime.now(timezone.utc))
    conn.close()
    kinds = [(k, addr) for k, addr, _ in recipients]
    assert ("clinician", "clinician@example.test") in kinds
    assert ("supervisor", "sarah@example.test") in kinds
    assert any(cid == sup_id for kind, _, cid in recipients if kind == "supervisor")


def test_escalation_contact_hears_when_no_clinician_assigned(monkeypatch):
    monkeypatch.setenv("SIKE_ESCALATION_EMAIL", "oncall@example.test")
    monkeypatch.delenv("SIKE_ESCALATION_WHEN", raising=False)  # default: out_of_hours
    conn = db.get_conn()
    recipients = notify._recipients(conn, None, None, datetime.now(timezone.utc))
    conn.close()
    assert ("escalation", "oncall@example.test", None) in recipients


def test_escalation_contact_silent_when_never_even_with_no_clinician_assigned(monkeypatch):
    monkeypatch.setenv("SIKE_ESCALATION_EMAIL", "oncall@example.test")
    monkeypatch.setenv("SIKE_ESCALATION_WHEN", "never")
    conn = db.get_conn()
    recipients = notify._recipients(conn, None, None, datetime.now(timezone.utc))
    conn.close()
    assert not any(kind == "escalation" for kind, _, _ in recipients)


def test_escalation_contact_not_cc_d_in_hours_by_default(monkeypatch):
    monkeypatch.setenv("SIKE_ESCALATION_EMAIL", "oncall@example.test")
    monkeypatch.delenv("SIKE_ESCALATION_WHEN", raising=False)  # default: out_of_hours
    monkeypatch.setenv("SIKE_TIMEZONE", "Europe/London")
    monkeypatch.setenv("SIKE_OFFICE_DAYS", "Mon-Fri")
    monkeypatch.setenv("SIKE_OFFICE_HOURS", "09:00-17:00")
    conn = db.get_conn()
    in_hours = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)  # Wednesday noon
    recipients = notify._recipients(conn, "clinician@example.test", "clin-1", in_hours)
    conn.close()
    assert not any(kind == "escalation" for kind, _, _ in recipients)


def test_escalation_contact_cc_d_out_of_hours(monkeypatch):
    monkeypatch.setenv("SIKE_ESCALATION_EMAIL", "oncall@example.test")
    monkeypatch.delenv("SIKE_ESCALATION_WHEN", raising=False)
    monkeypatch.setenv("SIKE_TIMEZONE", "Europe/London")
    monkeypatch.setenv("SIKE_OFFICE_DAYS", "Mon-Fri")
    monkeypatch.setenv("SIKE_OFFICE_HOURS", "09:00-17:00")
    conn = db.get_conn()
    out_of_hours = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)
    recipients = notify._recipients(conn, "clinician@example.test", "clin-1", out_of_hours)
    conn.close()
    assert any(kind == "escalation" for kind, _, _ in recipients)


def test_escalation_contact_never_when_set_to_never(monkeypatch):
    monkeypatch.setenv("SIKE_ESCALATION_EMAIL", "oncall@example.test")
    monkeypatch.setenv("SIKE_ESCALATION_WHEN", "never")
    conn = db.get_conn()
    out_of_hours = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)
    recipients = notify._recipients(conn, "clinician@example.test", "clin-1", out_of_hours)
    conn.close()
    assert not any(kind == "escalation" for kind, _, _ in recipients)


def test_send_crisis_alert_logs_one_row_per_recipient(seeded, monkeypatch):
    """With SMTP configured and a supervisor in the DB (the `seeded` fixture
    already includes one, sarah@example.test), a single flagged entry should
    produce one escalation_log row per recipient, not one."""
    import uuid

    monkeypatch.setenv("SIKE_SMTP_HOST", "smtp.example.test")

    student_id = seeded["student_ids"]["Jordan"]
    clinician_id = seeded["clinician_ids"]["priya"]
    entry_id = str(uuid.uuid4())
    conn = db.get_conn()
    conn.execute(
        """INSERT INTO journal_entries (id, student_id, persona, intensity, entry_text, crisis_flag, created_at)
           VALUES (?, ?, 'admiral', 'listen', 'I want to end it all.', 1, '2026-01-01T00:00:00+00:00')""",
        (entry_id, student_id),
    )
    conn.commit()
    conn.close()

    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=10):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            pass

        def send_message(self, msg):
            sent.append(msg["To"])

    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)

    notify.send_crisis_alert(entry_id, "Jordan", "priya@example.test", clinician_id, student_id)

    assert sent.count("priya@example.test") == 1
    assert sent.count("sarah@example.test") == 1

    conn = db.get_conn()
    rows = conn.execute("SELECT channel, success, detail FROM escalation_log WHERE student_id = ?", (student_id,)).fetchall()
    conn.close()
    assert len(rows) == 2
    assert all(r["success"] == 1 for r in rows)


# ---------- SIKE_FLAGS_WHEN_NOT_SHARING (app/main.py) ----------

def test_flags_when_not_sharing_defaults_to_full_access():
    from app import main
    assert main._flags_when_not_sharing() == "full_access"


def test_hidden_mode_removes_non_sharing_student_from_clinician_view(client, seeded, monkeypatch):
    monkeypatch.setenv("SIKE_FLAGS_WHEN_NOT_SHARING", "hidden")
    clinician_id = seeded["clinician_ids"]["priya"]
    student_id = seeded["student_ids"]["Jordan"]

    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")
    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": "a fine day"})
    client.post("/student/consent/withdraw")

    client.post("/clinician/login", data={"username": "priya", "password": "password123"})
    list_resp = client.get("/clinician/students")
    assert "Jordan" not in list_resp.text

    detail_resp = client.get(f"/clinician/students/{student_id}", follow_redirects=False)
    assert detail_resp.status_code == 303  # redirected away: not found for this clinician


def test_full_access_mode_keeps_non_sharing_student_visible(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")
    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": "a fine day"})
    client.post("/student/consent/withdraw")

    client.post("/clinician/login", data={"username": "priya", "password": "password123"})
    list_resp = client.get("/clinician/students")
    assert "Jordan" in list_resp.text


def test_flag_only_mode_shows_pseudonym_and_count_not_content(client, seeded, monkeypatch):
    monkeypatch.setenv("SIKE_FLAGS_WHEN_NOT_SHARING", "flag_only")
    student_id = seeded["student_ids"]["Jordan"]
    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")
    client.post("/student/journal/entry", data={
        "persona": "admiral", "intensity": "listen", "entry_text": "I want to end it all.",
    })
    client.post("/student/consent/withdraw")

    client.post("/clinician/login", data={"username": "priya", "password": "password123"})
    list_resp = client.get("/clinician/students")
    assert "Not sharing, but flagged" in list_resp.text
    assert "Jordan" in list_resp.text
    assert "I want to end it all" not in list_resp.text

    detail_resp = client.get(f"/clinician/students/{student_id}", follow_redirects=False)
    assert detail_resp.status_code == 303


# ---------- SIKE_TELL_STUDENTS_ABOUT_SUMMARIES (app/main.py) ----------

def test_consent_page_mentions_summary_by_default(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    client.post(f"/student/login/{student_id}")
    resp = client.get("/student/consent")
    assert "summary" in resp.text.lower()


def test_consent_page_omits_summary_mention_when_disabled(client, seeded, monkeypatch):
    monkeypatch.setenv("SIKE_TELL_STUDENTS_ABOUT_SUMMARIES", "false")
    student_id = seeded["student_ids"]["Jordan"]
    client.post(f"/student/login/{student_id}")
    resp = client.get("/student/consent")
    assert "summary" not in resp.text.lower()
