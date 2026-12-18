from app import db


def test_schema_migrations_table_records_initial_migration():
    conn = db.get_conn()
    versions = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    conn.close()
    assert 1 in versions


def test_init_db_is_idempotent():
    # Startup calls this every time the app boots -- it must be safe to run
    # against a DB that's already fully migrated, not just a fresh one.
    db.init_db()
    db.init_db()
    conn = db.get_conn()
    count = conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = 1").fetchone()[0]
    conn.close()
    assert count == 1  # not reapplied, not duplicated


def test_all_tables_from_0001_exist():
    conn = db.get_conn()
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    for expected in [
        "clinicians", "students", "consent_log", "journal_entries", "flight_plans",
        "summary_cache", "escalation_log", "rate_limit_events", "ai_usage_log", "schema_migrations",
    ]:
        assert expected in tables
