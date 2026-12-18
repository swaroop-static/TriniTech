"""Checks the thing that actually matters about SQLite under load: that
WAL mode (app/db.py) and busy_timeout mean concurrent writers queue and
retry instead of raising "database is locked", at a scale consistent with
one pilot institution (dozens of simultaneous users), not a sizing claim
for anything bigger. Each simulated student gets its own TestClient (and so
its own cookie jar) so this is a real concurrent-sessions test, not N
sequential requests dressed up as parallel ones."""
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from starlette.testclient import TestClient

from app import db, main


def _seed_students(n: int, clinician_id: str) -> list[str]:
    conn = db.get_conn()
    ids = []
    for i in range(n):
        sid = str(uuid.uuid4())
        ids.append(sid)
        conn.execute(
            "INSERT INTO students (id, university_ref, display_name, assigned_clinician_id, consented_at) VALUES (?, ?, ?, ?, NULL)",
            (sid, f"load-ref-{i}", f"Load Student {i}", clinician_id),
        )
    conn.commit()
    conn.close()
    return ids


def _journal_as(student_id: str, text: str) -> int:
    # Deliberately not `with TestClient(...)`: that triggers app startup
    # (db.init_db()) per call, and 25 of those firing at once is its own,
    # unrelated source of DB contention. The DB is already initialized by
    # conftest.py; each client just needs its own cookie jar here.
    c = TestClient(main.app)
    c.post(f"/student/login/{student_id}")
    c.post("/student/consent")
    resp = c.post("/student/journal/entry", data={
        "persona": "admiral", "intensity": "listen", "entry_text": text,
    })
    return resp.status_code


def test_concurrent_writes_from_many_students_all_succeed(seeded, monkeypatch):
    n = 25
    # This test is about SQLite/WAL write concurrency, not rate limiting --
    # but all n students log in from the same (fake) client IP, which would
    # otherwise run into the per-IP mock-SSO login cap (default 20) before
    # reaching the part this test actually measures. Raise it for this test
    # only; the cap itself is covered by its own tests.
    monkeypatch.setattr(main._mock_sso_throttle, "max_events", n * 10)
    student_ids = _seed_students(n, seeded["clinician_ids"]["priya"])

    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(_journal_as, sid, f"entry from {sid}") for sid in student_ids]
        statuses = [f.result(timeout=30) for f in as_completed(futures)]

    assert all(s in (200, 303) for s in statuses), statuses

    conn = db.get_conn()
    count = conn.execute(
        "SELECT COUNT(*) FROM journal_entries WHERE student_id IN ({})".format(
            ",".join("?" for _ in student_ids)
        ),
        student_ids,
    ).fetchone()[0]
    conn.close()
    # No writes lost or silently dropped under concurrent access.
    assert count == n
