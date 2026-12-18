from app import db, main


def _consent(client, student_id):
    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")


def test_entry_with_valid_mood_saves_correctly(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    _consent(client, student_id)
    client.post("/student/journal/entry", data={
        "persona": "admiral", "intensity": "listen", "entry_text": "a fine day", "mood": "4",
    })

    conn = db.get_conn()
    row = conn.execute("SELECT mood FROM journal_entries WHERE student_id = ?", (student_id,)).fetchone()
    conn.close()
    assert row["mood"] == 4


def test_entry_without_mood_still_saves(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    _consent(client, student_id)
    resp = client.post("/student/journal/entry", data={
        "persona": "admiral", "intensity": "listen", "entry_text": "no mood given",
    })
    assert resp.status_code in (200, 303)

    conn = db.get_conn()
    row = conn.execute("SELECT mood, entry_text FROM journal_entries WHERE student_id = ?", (student_id,)).fetchone()
    conn.close()
    assert row["mood"] is None


def test_out_of_range_or_malformed_mood_is_nulled_not_rejected(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    _consent(client, student_id)
    for bad_mood in ["0", "6", "banana", "-1", ""]:
        client.post("/student/journal/entry", data={
            "persona": "admiral", "intensity": "listen", "entry_text": f"entry with mood {bad_mood}",
            "mood": bad_mood,
        })

    conn = db.get_conn()
    rows = conn.execute("SELECT mood FROM journal_entries WHERE student_id = ?", (student_id,)).fetchall()
    conn.close()
    assert len(rows) == 5
    assert all(r["mood"] is None for r in rows)


def test_mood_trend_svg_none_below_two_points():
    assert main._mood_trend_svg([]) is None
    assert main._mood_trend_svg([{"created_at": "2026-01-01", "mood": 3}]) is None


def test_mood_trend_svg_renders_points_and_text_alternative():
    moods = [{"created_at": "2026-01-01", "mood": 2}, {"created_at": "2026-01-02", "mood": 5}]
    svg = main._mood_trend_svg(moods)
    assert svg is not None
    assert "aria-label" in svg
    assert "2, 5" in svg  # values_text in the text alternative
    assert svg.count("<circle") == 2


def test_journal_page_shows_mood_trend_once_two_moods_exist(client, seeded):
    student_id = seeded["student_ids"]["Jordan"]
    _consent(client, student_id)
    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": "a", "mood": "2"})
    client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": "b", "mood": "4"})

    resp = client.get("/student/journal")
    assert "Mood trend" in resp.text
    assert "mood 2/5" in resp.text
    assert "mood 4/5" in resp.text
