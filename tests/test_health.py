def test_health_ok(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_health_is_unauthenticated(client):
    # Must not require login -- this is what a load balancer/systemd probes.
    resp = client.get("/health")
    assert resp.status_code != 303
