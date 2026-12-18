"""Regression test for a real bug found via a real 4-worker uvicorn process
under concurrent load (not just threads in one process): the old
blocked()-then-record() two-step let 42 of 60 concurrent attempts through
against a configured cap of 20 -- over double. try_proceed() closes that by
making the check and the count one atomic statement. This test reproduces
the race in-process with threads; it won't catch a regression that only
shows up across separate OS processes, but it does prove the atomic
statement itself holds under real concurrent callers, which the old
two-step did not even with every caller in the same process."""
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from app import auth, db


def test_try_proceed_never_exceeds_cap_under_concurrent_callers():
    limiter = auth.RateLimiter(max_events=20, window_seconds=900)
    key = f"test-key-{uuid.uuid4()}"

    with ThreadPoolExecutor(max_workers=40) as pool:
        futures = [pool.submit(limiter.try_proceed, key) for _ in range(60)]
        results = [f.result() for f in as_completed(futures)]

    allowed = sum(1 for r in results if r)
    assert allowed == 20, f"expected exactly 20 allowed, got {allowed}"

    conn = db.get_conn()
    count = conn.execute("SELECT COUNT(*) FROM rate_limit_events WHERE rl_key = ?", (key,)).fetchone()[0]
    conn.close()
    assert count == 20  # the table reflects exactly what was actually allowed, not 60


def test_old_blocked_then_record_pattern_would_have_raced():
    """Demonstrates the bug this file's other test guards against: the
    separate-calls pattern try_proceed() replaced really did overshoot a
    real cap under real concurrent callers, not just in theory."""
    limiter = auth.RateLimiter(max_events=20, window_seconds=900)
    key = f"test-key-old-{uuid.uuid4()}"

    def old_pattern():
        if limiter.blocked(key):
            return False
        limiter.record(key)
        return True

    with ThreadPoolExecutor(max_workers=40) as pool:
        futures = [pool.submit(old_pattern) for _ in range(60)]
        results = [f.result() for f in as_completed(futures)]

    allowed = sum(1 for r in results if r)
    # Not asserting an exact number here -- the point is only that the old
    # pattern is not reliable, which `allowed > 20` already demonstrates.
    # (If this ever starts asserting `allowed == 20`, something changed
    # blocked()/record()'s semantics back toward atomic -- check try_proceed()
    # is still the one actually used at every call site in app/main.py.)
    assert allowed > 20, (
        f"expected the old two-step pattern to overshoot the cap of 20 under "
        f"concurrent load (it allowed {allowed}); if it no longer does, "
        f"something about blocked()/record()'s timing changed"
    )
