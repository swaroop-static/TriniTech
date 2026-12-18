from app import db, main


def _consent(client, student_id):
    client.post(f"/student/login/{student_id}")
    client.post("/student/consent")


def _write_entries(client, student_id, n, crisis_on=None):
    _consent(client, student_id)
    for i in range(n):
        text = "I want to end it all." if crisis_on == i else f"entry number {i}"
        client.post("/student/journal/entry", data={"persona": "admiral", "intensity": "listen", "entry_text": text})


def test_student_journal_paginates_and_most_recent_entry_is_on_page_1(client, seeded, monkeypatch):
    monkeypatch.setattr(main, "PAGE_SIZE", 3)
    student_id = seeded["student_ids"]["Jordan"]
    _write_entries(client, student_id, 7)  # entry number 0..6, "6" written last/most recent

    resp = client.get("/student/journal")
    assert "Page 1 of 3" in resp.text
    assert "entry number 6" in resp.text  # most recent entry
    assert "entry number 3" not in resp.text  # that's on page 2

    resp_p2 = client.get("/student/journal?page=2")
    assert "Page 2 of 3" in resp_p2.text
    assert "entry number 3" in resp_p2.text


def test_malformed_page_param_does_not_500(client, seeded, monkeypatch):
    monkeypatch.setattr(main, "PAGE_SIZE", 3)
    student_id = seeded["student_ids"]["Jordan"]
    _write_entries(client, student_id, 5)
    resp = client.get("/student/journal?page=not-a-number")
    assert resp.status_code == 200


def test_out_of_range_page_clamps_instead_of_erroring(client, seeded, monkeypatch):
    monkeypatch.setattr(main, "PAGE_SIZE", 3)
    student_id = seeded["student_ids"]["Jordan"]
    _write_entries(client, student_id, 5)
    resp = client.get("/student/journal?page=999")
    assert resp.status_code == 200
    assert "Page 2 of 2" in resp.text  # clamped to the real last page


def test_distress_banner_shows_even_when_flagged_entry_is_on_a_later_page(client, seeded, monkeypatch):
    monkeypatch.setattr(main, "PAGE_SIZE", 2)
    student_id = seeded["student_ids"]["Jordan"]
    clinician = "priya"
    # Write the crisis entry first (oldest -> ends up on a later page), then
    # several normal ones after it so it's pushed off page 1.
    _consent(client, student_id)
    client.post("/student/journal/entry", data={
        "persona": "admiral", "intensity": "listen", "entry_text": "I want to end it all.",
    })
    for i in range(4):
        client.post("/student/journal/entry", data={
            "persona": "admiral", "intensity": "listen", "entry_text": f"later entry {i}",
        })

    client.post("/clinician/login", data={"username": clinician, "password": "password123"})
    resp = client.get(f"/clinician/students/{student_id}")  # page 1, crisis entry is NOT on this page
    assert "Possible distress flagged" in resp.text
    assert "end it all" not in resp.text  # confirms the flagged entry itself isn't on page 1


def test_summary_regen_flag_unaffected_by_which_page_is_viewed(client, seeded, monkeypatch):
    monkeypatch.setattr(main, "PAGE_SIZE", 2)
    student_id = seeded["student_ids"]["Jordan"]
    _write_entries(client, student_id, 5)

    client.post("/clinician/login", data={"username": "priya", "password": "password123"})
    # Viewing page 2 must not make needs_regen think there are no new entries
    # just because entries[0] on that page isn't the true latest one.
    resp = client.get(f"/clinician/students/{student_id}?page=2")
    assert "new entries since last summary" in resp.text or "Generate summary" in resp.text
