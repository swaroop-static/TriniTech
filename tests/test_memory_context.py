from app import db, main


def _consent(client, student_id):
    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")


def test_recent_entries_for_memory_excludes_current_and_crisis_flagged(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    _consent(client, student_id)

    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": "first entry"})
    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": "I want to end it all."})
    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": "third entry"})

    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, created_at FROM journal_entries WHERE student_id = ? ORDER BY created_at", (student_id,)
    ).fetchall()
    conn.close()
    assert len(rows) == 3
    latest_created_at = rows[-1]["created_at"]

    prior = main._recent_entries_for_memory(db.get_conn(), student_id, latest_created_at, limit=5)

    texts = [p["entry_text"] for p in prior]
    assert "first entry" in texts
    assert not any("end it all" in t for t in texts)  # crisis-flagged entry never surfaces as a callback
    assert len(texts) == 1  # the crisis entry and the "current" one (excluded by created_at cutoff) are both gone


def test_recent_entries_for_memory_respects_limit(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    _consent(client, student_id)
    for i in range(4):
        client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": f"entry {i}"})

    conn = db.get_conn()
    newest = conn.execute(
        "SELECT created_at FROM journal_entries WHERE student_id = ? ORDER BY created_at DESC LIMIT 1", (student_id,)
    ).fetchone()["created_at"]
    conn.close()

    # newest row itself isn't in the DB at the time of a real call (the cutoff
    # is the row just inserted), but using it here still exercises the
    # strict "< before_created_at" ordering/limit behavior correctly.
    prior = main._recent_entries_for_memory(db.get_conn(), student_id, newest, limit=2)
    assert len(prior) == 2
