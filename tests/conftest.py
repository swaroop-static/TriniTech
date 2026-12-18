"""Test env setup. Must run before `app` is imported anywhere, since
crypto.py and auth.py read their config from env vars at import time."""
import os
import tempfile

_tmp_dir = tempfile.mkdtemp(prefix="sike_test_")
os.environ["SIKE_DB_PATH"] = os.path.join(_tmp_dir, "test.db")
os.environ["SIKE_DATA_KEY"] = "HJTwdPn1_NdUWEOuH6ezb_pkNQHk2vrmI_zaw3io0og="
os.environ["SESSION_SECRET"] = "test-only-secret"
os.environ.pop("SIKE_SMTP_HOST", None)
os.environ.pop("OIDC_ISSUER", None)
os.environ.pop("ANTHROPIC_API_KEY", None)

import uuid

import pytest
from starlette.testclient import TestClient

from app import auth, db, main

db.init_db()


@pytest.fixture(autouse=True)
def clean_db():
    """Every test starts from an empty DB -- scoping bugs are easy to mask
    with leftover rows from a previous test."""
    conn = db.get_conn()
    for table in ["ai_usage_log", "escalation_log", "rate_limit_events", "consent_log", "flight_plans",
                  "journal_entries", "summary_cache", "students", "clinicians"]:
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    conn.close()
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def seeded(client):
    """Two clinicians with one student each, plus a supervisor -- enough to
    exercise cross-clinician scoping and the supervisor-only view."""
    conn = db.get_conn()
    clinician_ids = {}
    for username, role in [("priya", "clinician"), ("tom", "clinician"), ("sarah", "supervisor")]:
        cid = str(uuid.uuid4())
        clinician_ids[username] = cid
        password_hash, salt = auth.hash_password("password123")
        conn.execute(
            "INSERT INTO clinicians (id, username, password_hash, salt, display_name, email, role) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cid, username, password_hash, salt, username.title(), f"{username}@example.test", role),
        )

    student_ids = {}
    for name, clinician_username in [("Jordan", "priya"), ("Alex", "tom")]:
        sid = str(uuid.uuid4())
        student_ids[name] = sid
        conn.execute(
            "INSERT INTO students (id, university_ref, display_name, assigned_clinician_id, consented_at) VALUES (?, ?, ?, ?, NULL)",
            (sid, f"ref-{name}", name, clinician_ids[clinician_username]),
        )
    conn.commit()
    conn.close()
    return {"clinician_ids": clinician_ids, "student_ids": student_ids}
