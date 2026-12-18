"""Cross-clinician access scoping: the one hard safety requirement from the
spec. Modeled on claude_duet's test/scoping.test.js -- assert on absence of
leaked data, not just a status code, since a 303 with the data still in the
body would be a much worse bug than a 404."""
from app import db


def _login_clinician(client, username):
    resp = client.post("/clinician/login", data={"username": username, "password": "password123"})
    assert resp.status_code in (200, 303)
    return client


def _consent_and_entry(client, student_id, text="Feeling a bit stressed about exams."):
    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")
    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": text})


def test_clinician_cannot_view_another_clinicians_student(client, seeded):
    jordan_id = seeded["student_ids"]["Jordan"]  # assigned to priya
    _consent_and_entry(client, jordan_id, "This is Jordan's private entry about family stuff.")

    tom = _login_clinician(client, "tom")
    resp = tom.get(f"/clinician/students/{jordan_id}", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/clinician/students"

    resp_followed = tom.get(f"/clinician/students/{jordan_id}")
    assert "Jordan's private entry" not in resp_followed.text
    assert "family stuff" not in resp_followed.text


def test_clinician_cannot_send_flight_plan_to_unassigned_student(client, seeded):
    jordan_id = seeded["student_ids"]["Jordan"]
    tom = _login_clinician(client, "tom")
    resp = tom.post(f"/clinician/students/{jordan_id}/flight_plan", data={"plan_text": "secret plan"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/clinician/students"

    conn = db.get_conn()
    count = conn.execute("SELECT COUNT(*) FROM flight_plans WHERE student_id = ?", (jordan_id,)).fetchone()[0]
    conn.close()
    assert count == 0


def test_clinician_cannot_regenerate_summary_for_unassigned_student(client, seeded):
    jordan_id = seeded["student_ids"]["Jordan"]
    _consent_and_entry(client, jordan_id)
    tom = _login_clinician(client, "tom")
    tom.post(f"/clinician/students/{jordan_id}/summary/regenerate")

    conn = db.get_conn()
    count = conn.execute("SELECT COUNT(*) FROM summary_cache WHERE student_id = ?", (jordan_id,)).fetchone()[0]
    conn.close()
    assert count == 0


def test_student_list_only_shows_own_assigned_students(client, seeded):
    tom = _login_clinician(client, "tom")
    resp = tom.get("/clinician/students")
    assert "Jordan" not in resp.text
    assert "Alex" in resp.text


def test_students_cannot_reach_clinician_routes(client, seeded):
    jordan_id = seeded["student_ids"]["Jordan"]
    client.post(f"/student/login/{jordan_id}")
    resp = client.get("/clinician/students", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/clinician/login"


def test_clinicians_cannot_reach_supervisor_routes(client, seeded):
    priya = _login_clinician(client, "priya")
    resp = priya.get("/supervisor/flags", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/clinician/students"


def test_supervisor_sees_flags_across_clinicians_without_raw_entries(client, seeded):
    jordan_id = seeded["student_ids"]["Jordan"]
    _consent_and_entry(client, jordan_id, "I want to kill myself honestly.")

    sarah = _login_clinician(client, "sarah")
    resp = sarah.get("/supervisor/flags")
    assert resp.status_code == 200
    assert "Jordan" in resp.text
    # The raw entry text must never appear on the supervisor's page.
    assert "kill myself" not in resp.text
