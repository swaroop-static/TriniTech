# Deploying the pilot build

None of this has been run against a real server in this session -- there is
no real server to deploy to here. This is the configuration to use when one
exists, written out so the deployment step isn't starting from a blank page.

## Layout assumed below

- App checked out to `/opt/sike`, owned by a dedicated non-root `sike` user.
- `/opt/sike/.venv` has `pip install -r requirements.txt` already run.
- `/opt/sike/.env` holds the real secrets (copy `.env.example`, fill it in,
  `chmod 600`). **Set `SIKE_ENV=production`** -- without it, `app/crypto.py`
  will fall back to generating its own throwaway dev key.

## Steps

1. `python seed.py` once, by hand, to create `app.db` and the initial
   clinician/supervisor accounts -- then change those seeded passwords
   immediately; `password123` is a placeholder for local dev only.
2. Copy `sike.service` to `/etc/systemd/system/sike.service`, adjust the
   paths/user if different, then:
   ```
   systemctl daemon-reload
   systemctl enable --now sike
   ```
3. Copy `nginx.conf.example` to `/etc/nginx/sites-available/sike`, fill in
   the real domain and certificate paths (e.g. via `certbot`), symlink into
   `sites-enabled`, `nginx -t && systemctl reload nginx`.
4. Add daily backup + cleanup jobs via cron (as the `sike` user):
   ```
   0 3 * * * cd /opt/sike && /opt/sike/.venv/bin/python backup.py >> /opt/sike/backups/backup.log 2>&1
   15 3 * * * cd /opt/sike && /opt/sike/.venv/bin/python cleanup.py >> /opt/sike/backups/cleanup.log 2>&1
   ```
   See `backup.py`'s docstring and `OPEN_DECISIONS.md` for why the retention
   number there is a placeholder, not a decided policy. `cleanup.py` just
   prunes stale rate-limit/AI-usage-log rows -- no policy question there.
5. Confirm `SIKE_HTTPS_ONLY=1` is set in `.env` once nginx is actually
   serving HTTPS -- it makes the session cookie `Secure`, so leaving it unset
   while testing over plain HTTP is expected, but it must be `1` before this
   is reachable from outside the server.
6. Point whatever's watching uptime (nginx's own health check, a load
   balancer, an external monitor) at `GET /health` -- it's unauthenticated
   and actually touches the DB (`SELECT 1`), so a corrupt/locked/missing
   database shows up as a failed health check, not a false "it's up".

## What this doesn't cover

- **Running more than one uvicorn worker has never actually been tested,
  only designed for.** The rate limiter is SQLite-backed specifically so it
  *should* work correctly across multiple workers (no in-memory state that
  would be per-process), and `app/db.py` already runs in WAL mode with a
  busy_timeout for exactly this reason -- but nobody has actually started
  `uvicorn --workers 4` and hit it with concurrent traffic. The concurrency
  test that does exist (`tests/test_concurrency.py`) exercises many
  concurrent *requests*, all still handled by one worker process (pytest's
  TestClient doesn't spawn real separate processes) -- a real multi-worker
  run could still surface something that single-process testing can't.
- Monitoring/alerting on the server itself (disk space, process health
  beyond systemd's own restart-on-failure) beyond the `/health` endpoint above.
- Secrets management beyond a `chmod 600` env file. A real secrets vault is
  listed as still-pending in `OPEN_DECISIONS.md`.
