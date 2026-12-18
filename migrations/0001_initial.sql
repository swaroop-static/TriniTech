CREATE TABLE IF NOT EXISTS clinicians (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    display_name TEXT NOT NULL,
    email TEXT,
    role TEXT NOT NULL DEFAULT 'clinician'
);

CREATE TABLE IF NOT EXISTS students (
    id TEXT PRIMARY KEY,
    university_ref TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    assigned_clinician_id TEXT REFERENCES clinicians(id),
    consented_at TEXT,
    sso_subject TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS consent_log (
    id TEXT PRIMARY KEY,
    student_id TEXT NOT NULL REFERENCES students(id),
    action TEXT NOT NULL,
    at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS journal_entries (
    id TEXT PRIMARY KEY,
    student_id TEXT NOT NULL REFERENCES students(id),
    persona TEXT NOT NULL,
    intensity TEXT NOT NULL,
    entry_text TEXT NOT NULL,
    ai_reflection TEXT,
    crisis_flag INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flight_plans (
    id TEXT PRIMARY KEY,
    student_id TEXT NOT NULL REFERENCES students(id),
    clinician_id TEXT NOT NULL REFERENCES clinicians(id),
    plan_text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    seen_by_student INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS summary_cache (
    student_id TEXT PRIMARY KEY REFERENCES students(id),
    clinician_id TEXT NOT NULL,
    summary_text TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    covers_entries_up_to TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS escalation_log (
    id TEXT PRIMARY KEY,
    journal_entry_id TEXT NOT NULL REFERENCES journal_entries(id),
    student_id TEXT NOT NULL REFERENCES students(id),
    clinician_id TEXT REFERENCES clinicians(id),
    channel TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    success INTEGER NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS rate_limit_events (
    rl_key TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rate_limit_events_key ON rate_limit_events(rl_key);

CREATE TABLE IF NOT EXISTS ai_usage_log (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_usage_log_at ON ai_usage_log(at);
