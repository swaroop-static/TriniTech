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


def test_reflect_on_entry_includes_prior_entries_in_prompt(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-not-actually-called")
    captured = {}
    monkeypatch.setattr(ai, "_complete", lambda prompt, max_tokens: captured.setdefault("prompt", prompt) or "ok")

    prior = [{"created_at": "2026-01-01T00:00:00+00:00", "entry_text": "missed the bus again"}]
    ai.reflect_on_entry("comma", "talk", "today was fine", False, prior_entries=prior)

    assert "missed the bus again" in captured["prompt"]
    assert "2026-01-01" in captured["prompt"]


def test_reflect_on_entry_always_includes_honesty_rule(monkeypatch):
    # Regression: an earlier edit moved this into the *else* branch of the
    # crisis/non-crisis split, so a crisis-flagged entry -- exactly where a
    # distressed student is most likely to ask "are you real?" -- got no
    # honesty instruction at all. Must hold for both branches.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-not-actually-called")
    for crisis in (True, False):
        captured = {}
        monkeypatch.setattr(ai, "_complete", lambda prompt, max_tokens: captured.setdefault("prompt", prompt) or "ok")
        ai.reflect_on_entry("admiral", "listen", "some entry", crisis)
        assert "never claim to be human" in captured["prompt"]
        assert "say yes plainly" in captured["prompt"]


def test_reflect_on_entry_with_no_prior_entries_omits_memory_block(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-not-actually-called")
    captured = {}
    monkeypatch.setattr(ai, "_complete", lambda prompt, max_tokens: captured.setdefault("prompt", prompt) or "ok")

    ai.reflect_on_entry("comma", "talk", "today was fine", False, prior_entries=None)

    assert "recent earlier entries" not in captured["prompt"]
