"""Creates the database and seeds it with demo clinicians and students.
Safe to re-run: clears existing data first.
"""
import uuid

from app import auth, db

db.init_db()
conn = db.get_conn()

conn.execute("DELETE FROM escalation_log")
conn.execute("DELETE FROM rate_limit_events")
conn.execute("DELETE FROM consent_log")
conn.execute("DELETE FROM flight_plans")
conn.execute("DELETE FROM journal_entries")
conn.execute("DELETE FROM summary_cache")
conn.execute("DELETE FROM students")
conn.execute("DELETE FROM clinicians")

clinicians = [
    ("priya", "password123", "Priya Shah (trainee counsellor)", "priya@example.test", "clinician"),
    ("tom", "password123", "Tom Okafor (newly qualified counsellor)", "tom@example.test", "clinician"),
    ("sarah", "password123", "Sarah Lin (clinical supervisor)", "sarah@example.test", "supervisor"),
]
clinician_ids = {}
for username, password, display_name, email, role in clinicians:
    cid = str(uuid.uuid4())
    clinician_ids[username] = cid
    password_hash, salt = auth.hash_password(password)
    conn.execute(
        """INSERT INTO clinicians (id, username, password_hash, salt, display_name, email, role)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (cid, username, password_hash, salt, display_name, email, role),
    )

students = [
    ("Jordan P.", "neu-00123", "priya"),
    ("Sam R.", "neu-00456", "priya"),
    ("Alex T.", "neu-00789", "tom"),
    ("Morgan L.", "neu-00234", "tom"),
]
for display_name, university_ref, clinician_username in students:
    conn.execute(
        "INSERT INTO students (id, university_ref, display_name, assigned_clinician_id, consented_at) VALUES (?, ?, ?, ?, NULL)",
        (str(uuid.uuid4()), university_ref, display_name, clinician_ids[clinician_username]),
    )

conn.commit()
conn.close()

print("Seeded 2 clinicians, 1 supervisor, and 4 students.")
print("Clinician logins: priya / password123, tom / password123")
print("Supervisor login: sarah / password123")
