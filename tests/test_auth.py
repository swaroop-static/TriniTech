from app import auth, db


def test_password_hash_roundtrip():
    digest, salt = auth.hash_password("correct horse battery staple")
    assert auth.verify_password("correct horse battery staple", salt, digest)
    assert not auth.verify_password("wrong password", salt, digest)


def test_dummy_hash_is_a_real_valid_hash_not_a_placeholder():
    # The whole point of DUMMY_HASH is that verify_password actually does the
    # same scrypt work against it as against a real user's hash.
    assert not auth.verify_password("whatever", auth.DUMMY_SALT, auth.DUMMY_HASH)


def test_rate_limiter_blocks_after_max_events_and_resets():
    limiter = auth.RateLimiter(max_events=3, window_seconds=60)
    key = "test:some-key"
    limiter.reset(key)
    for _ in range(3):
        assert not limiter.blocked(key)
        limiter.record(key)
    assert limiter.blocked(key)
    limiter.reset(key)
    assert not limiter.blocked(key)


def test_login_lockout_after_repeated_wrong_password(client, seeded):
    for _ in range(8):
        resp = client.post("/clinician/login", data={"username": "priya", "password": "wrong"})
        assert "Incorrect username or password" in resp.text

    resp = client.post("/clinician/login", data={"username": "priya", "password": "password123"})
    assert "Too many attempts" in resp.text


def test_rate_limiter_keys_are_independent():
    # main.py's login throttle key is "clinician:{ip}:{username}" specifically
    # so that one IP's failures never lock out a different IP using the same
    # username -- that only holds if the limiter treats different keys as
    # fully independent, which is what this checks directly.
    limiter = auth.RateLimiter(max_events=2, window_seconds=60)
    limiter.reset("clinician:1.2.3.4:priya")
    limiter.reset("clinician:9.9.9.9:priya")
    limiter.record("clinician:1.2.3.4:priya")
    limiter.record("clinician:1.2.3.4:priya")
    assert limiter.blocked("clinician:1.2.3.4:priya")
    assert not limiter.blocked("clinician:9.9.9.9:priya")
