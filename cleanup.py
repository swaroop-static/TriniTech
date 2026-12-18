"""Prunes rows that are only ever useful for a short rolling window, so two
tables don't grow forever: `rate_limit_events` (app/auth.py's RateLimiter
self-prunes per-key on that key's *next* hit, but a key that's hit once and
never again leaves a permanent stray row) and `ai_usage_log` (only needed for
ai.py's 24h budget check, kept a bit longer than that for basic usage-trend
visibility, then pruned).

Run on a schedule alongside backup.py (see deploy/README.md).
"""
import sys
from datetime import datetime, timedelta, timezone

from app import db

# The longest-lived limiter window currently in use is 15 minutes (login
# throttle) -- a day is a generous margin past every window actually in play.
_RATE_LIMIT_EVENTS_MAX_AGE_HOURS = 24
# Longer than the 24h budget window itself, so a few days of usage trend
# stay inspectable without the table growing without bound.
_AI_USAGE_LOG_MAX_AGE_DAYS = 90


def run_cleanup() -> dict:
    conn = db.get_conn()
    rate_cutoff = (datetime.now(timezone.utc) - timedelta(hours=_RATE_LIMIT_EVENTS_MAX_AGE_HOURS)).isoformat()
    ai_cutoff = (datetime.now(timezone.utc) - timedelta(days=_AI_USAGE_LOG_MAX_AGE_DAYS)).isoformat()

    rate_cur = conn.execute("DELETE FROM rate_limit_events WHERE at < ?", (rate_cutoff,))
    ai_cur = conn.execute("DELETE FROM ai_usage_log WHERE at < ?", (ai_cutoff,))
    conn.commit()
    conn.close()
    return {"rate_limit_events_deleted": rate_cur.rowcount, "ai_usage_log_deleted": ai_cur.rowcount}


if __name__ == "__main__":
    result = run_cleanup()
    print(f"Pruned {result['rate_limit_events_deleted']} stale rate_limit_events row(s), "
          f"{result['ai_usage_log_deleted']} old ai_usage_log row(s).")
    sys.exit(0)
