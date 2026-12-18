import uuid
from datetime import datetime, timedelta, timezone

from app import ai, db


def _insert_usage_rows(n: int, hours_ago: float = 0):
    conn = db.get_conn()
    at = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    for _ in range(n):
        conn.execute("INSERT INTO ai_usage_log (id, kind, at) VALUES (?, 'reflection', ?)", (str(uuid.uuid4()), at))
    conn.commit()
    conn.close()


def test_budget_not_exceeded_when_under_cap():
    _insert_usage_rows(3)
    assert ai._AI_DAILY_CALL_CAP > 3
    assert not ai._budget_exceeded()


def test_budget_exceeded_once_cap_reached(monkeypatch):
    monkeypatch.setattr(ai, "_AI_DAILY_CALL_CAP", 5)
    _insert_usage_rows(5)
    assert ai._budget_exceeded()


def test_budget_window_is_rolling_24h_not_calendar_day(monkeypatch):
    monkeypatch.setattr(ai, "_AI_DAILY_CALL_CAP", 5)
    _insert_usage_rows(5, hours_ago=30)  # outside the 24h window
    assert not ai._budget_exceeded()


def test_reflect_on_entry_degrades_gracefully_once_budget_exceeded(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-not-actually-called")
    monkeypatch.setattr(ai, "_AI_DAILY_CALL_CAP", 1)
    _insert_usage_rows(1)
    text = ai.reflect_on_entry("admiral", "listen", "a normal entry", False)
    assert "usage cap" in text.lower()
