import uuid

from app import crypto, db
from gdpr_delete import erase_student


def _consent_and_entry(client, student_id, text):
    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")
    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": text})


def test_journal_text_is_encrypted_at_rest(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    _consent_and_entry(client, student_id, "a very specific secret phrase xyzzy123")

    conn = db.get_conn()
    row = conn.execute("SELECT entry_text FROM journal_entries WHERE student_id = ?", (student_id,)).fetchone()
    conn.close()
    assert "xyzzy123" not in row["entry_text"]
    assert crypto.decrypt(row["entry_text"]) == "a very specific secret phrase xyzzy123"


def test_gdpr_erase_removes_every_related_row(seeded, client):
    student_id = seeded["student_ids"]["Jordan"]
    clinician_id = seeded["clinician_ids"]["priya"]
    _consent_and_entry(client, student_id, "entry to be erased")

    conn = db.get_conn()
    conn.execute(
        "INSERT INTO flight_plans (id, student_id, clinician_id, plan_text, created_at, seen_by_student) VALUES (?, ?, ?, ?, ?, 0)",
        (str(uuid.uuid4()), student_id, clinician_id, crypto.encrypt("plan"), "2026-01-01T00:00:00"),
    )
    conn.execute(
        "INSERT INTO summary_cache (student_id, clinician_id, summary_text, generated_at, covers_entries_up_to) VALUES (?, ?, ?, ?, ?)",
        (student_id, clinician_id, crypto.encrypt("summary"), "2026-01-01T00:00:00", "x"),
    )
    conn.commit()

    erase_student(conn, student_id)

    for table in ["journal_entries", "flight_plans", "summary_cache", "consent_log", "escalation_log"]:
        count = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE student_id = ?", (student_id,)).fetchone()[0]
        assert count == 0, f"{table} still has rows for an erased student"

    student = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    conn.close()
    assert student is None


def test_consent_withdrawal_blocks_new_entries_but_keeps_existing_crisis_flag(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    _consent_and_entry(client, student_id, "I want to end it all.")

    conn = db.get_conn()
    flagged_before = conn.execute(
        "SELECT COUNT(*) FROM journal_entries WHERE student_id = ? AND crisis_flag = 1", (student_id,)
    ).fetchone()[0]
    conn.close()
    assert flagged_before == 1

    client.post("/student/consent/withdraw")
    resp = client.post("/student/journal/entry", data={
        "persona": "admiral", "intensity": "listen", "entry_text": "trying to write after withdrawing",
    }, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/student/consent"

    conn = db.get_conn()
    total_entries = conn.execute(
        "SELECT COUNT(*) FROM journal_entries WHERE student_id = ?", (student_id,)
    ).fetchone()[0]
    flagged_after = conn.execute(
        "SELECT COUNT(*) FROM journal_entries WHERE student_id = ? AND crisis_flag = 1", (student_id,)
    ).fetchone()[0]
    conn.close()
    assert total_entries == 1  # the withdrawal-attempt entry was correctly rejected, not saved
    assert flagged_after == 1  # the earlier flag is still there, not wiped by the withdrawal
