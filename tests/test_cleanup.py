import uuid
from datetime import datetime, timedelta, timezone

from app import db
from cleanup import run_cleanup


def test_prunes_old_rate_limit_and_ai_usage_rows_but_keeps_recent_ones():
    conn = db.get_conn()
    old = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    recent = datetime.now(timezone.utc).isoformat()
    conn.execute("INSERT INTO rate_limit_events (rl_key, at) VALUES ('stale-key', ?)", (old,))
    conn.execute("INSERT INTO rate_limit_events (rl_key, at) VALUES ('fresh-key', ?)", (recent,))
    conn.execute("INSERT INTO ai_usage_log (id, kind, at) VALUES (?, 'reflection', ?)", (str(uuid.uuid4()), old))
    conn.commit()
    conn.close()

    result = run_cleanup()
    assert result["rate_limit_events_deleted"] >= 1

    conn = db.get_conn()
    remaining_keys = {row[0] for row in conn.execute("SELECT rl_key FROM rate_limit_events")}
    conn.close()
    assert "stale-key" not in remaining_keys
    assert "fresh-key" in remaining_keys
