from app import ai


def test_case_insensitive():
    assert ai.looks_crisis("I WANT TO DIE")
    assert ai.looks_crisis("Suicidal again")
    assert ai.looks_crisis("Kill myself")


def test_curly_apostrophe_and_dash_normalised():
    assert ai.looks_crisis("I don’t want to be alive anymore")
    assert ai.looks_crisis("I don't want to be alive anymore")


def test_extra_phrase_list():
    assert ai.looks_crisis("honestly I feel better off dead")
    assert ai.looks_crisis("I keep thinking about cutting myself")


def test_benign_text_mostly_does_not_flag():
    assert not ai.looks_crisis("Had a good day, finished my essay early.")
    assert not ai.looks_crisis("The lecture on cell death was actually interesting.")


def test_journal_entry_sets_crisis_flag_in_db_and_logs_escalation_attempt(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")
    client.post("/student/journal/entry", data={
        "persona": "admiral", "intensity": "listen",
        "entry_text": "I want to end it all.",
    })

    from app import db
    conn = db.get_conn()
    entry = conn.execute("SELECT crisis_flag FROM journal_entries WHERE student_id = ?", (student_id,)).fetchone()
    assert entry["crisis_flag"] == 1

    # SMTP isn't configured in the test env, so the alert can't actually send,
    # but the attempt must still be logged -- a missing escalation_log row
    # here would mean a flagged entry failed completely silently.
    log = conn.execute("SELECT success, detail FROM escalation_log WHERE student_id = ?", (student_id,)).fetchone()
    conn.close()
    assert log is not None
    assert log["success"] == 0
    assert "SIKE_SMTP_HOST" in log["detail"]
