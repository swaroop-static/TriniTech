# Sike — pilot build (this implementation)

A real, standalone build of the Northeastern University London pilot's two halves:
the student journal and the clinician dashboard. Built against `claude duet_sent/SPEC.md`
and `claude duet_sent/STUDENT_SPEC.md`.

Stack: FastAPI + server-rendered Jinja2 templates + SQLite (one file, `app.db`) +
the Anthropic API directly for AI reflections/summaries. No JS framework, no build
step — chosen for pilot scale, not because it's the only right answer.

## Fifth pass: the two remaining testing-debt items, for real

The fourth pass explicitly left "a real SMTP server" and "real multi-worker
load" off its list because no tool in that environment could provide either.
Both are now closed for real, not simulated:

- **A real SMTP server** (`tests/test_real_smtp_integration.py`): a local
  `aiosmtpd` server, self-signed TLS cert, real STARTTLS negotiation, real
  `smtplib` client exactly as `app/notify.py` uses in production. Two tests:
  one proves a crisis alert actually delivers to every recipient (clinician
  + auto-cc'd supervisor) with the entry text never present in any delivered
  message; the other proves the opposite path works too -- without the
  test-only unverified-context override, the real client correctly *refuses*
  the self-signed cert, same as it would refuse a misconfigured real relay,
  rather than silently sending over an unverified connection.
- **Real multi-worker load**: ran `uvicorn app.main:app --workers 4` (4 real
  separate OS processes, not threads in one process) and fired genuinely
  concurrent traffic at it. This is how it found a real bug, not how it
  confirmed a clean pass -- see the next section.

### Found by the above: the rate limiter raced under real concurrent load

`app/auth.py`'s `RateLimiter` checked the cap (`blocked()`) and recorded an
event (`record()`) as two separate round trips. Each call alone is atomic;
the gap *between* them wasn't, and nothing exposes that gap like real
separate OS processes genuinely running at the same time. Measured against
the real 4-worker server above: with a configured cap of 20, 60 concurrent
login attempts let **42** through before blocking caught up -- more than
double the limit. A same-process thread-based test of the same two-step
pattern (`tests/test_rate_limiter_concurrency.py`'s
`test_old_blocked_then_record_pattern_would_have_raced`) reproduces the
overshoot too, just not as dramatically, which is itself the lesson: a
same-process test is a reasonable proxy for this class of bug, but real
multi-process load is what actually proves it, and proves the fix.

Fixed with `RateLimiter.try_proceed()`: one `INSERT ... SELECT ... WHERE
(SELECT COUNT(...)) < cap` statement, so the check and the count happen
inside the single write-lock SQLite already takes for any one statement --
no other writer can see a stale count. Replaces the two-step at the three
call sites where "allowed" and "counts as an event" are the same action
(mock-SSO login, journal entries, "another perspective" requests) in
`app/main.py`. Re-ran the identical real 4-worker test after the fix: 60
attempts, exactly 20 allowed, 40 blocked -- matching the configured cap
precisely.

**Not fixed, and said so rather than overclaimed:** the clinician
username/password login throttle (`_login_throttle`) can't use the same
atomic pattern, because whether an attempt counts (a wrong password) depends
on work -- the password check itself -- that has to happen before the
count. Its pre-check (`blocked()`) keeps a narrower version of the same race:
a burst of concurrent wrong-password guesses can each pass the pre-check
before enough failures are recorded to trip the lock, so a determined
concurrent attacker may get a handful of extra guesses right at the
threshold. It still locks out reliably once failures accumulate -- this
isn't an unbounded bypass -- but closing it fully would mean serializing
password verification itself behind the write lock, which costs every
legitimate login too. See `auth.RateLimiter.record()`'s docstring.

## Fourth pass: health check, session timeout, real migrations, pagination, CI

Closed the remaining code-side items from the third pass's own pending list
(testing-debt items -- a real browser, real screen reader, real SMTP server,
real multi-worker load -- are explicitly **not** in this list; none of
those tools were available in this environment, see the note at the end):

- **`GET /health`**: unauthenticated, actually runs `SELECT 1` against the
  DB (not just "the process is alive"), returns 503 if that fails. Point
  nginx/systemd/a load balancer at it (see `deploy/README.md`).
- **Session timeout**: previously unset, so Starlette's own default (2
  weeks) applied silently. Now `SIKE_SESSION_MAX_AGE_SECONDS` (default 8h,
  sliding).
- **Real DB migrations** (`migrations/`, `app/db.py`): replaced the
  hardcoded `CREATE TABLE IF NOT EXISTS` script with a versioned-migration
  runner (`schema_migrations` table + numbered `.sql` files, applied once
  each, tracked, idempotent on restart). `0001_initial.sql` is the schema as
  it stood before this change. Every prior schema change in this project's
  history was handled by deleting `app.db` and reseeding -- fine before any
  real student data existed, not an option afterward. See
  `migrations/README.md` for how to add the next one.
- **Pagination**: the student journal and clinician detail pages no longer
  load every entry ever written on every view. `SIKE_PAGE_SIZE` (default
  10). Two correctness traps this had to avoid, both covered by
  `tests/test_pagination.py`: the clinician's "possible distress" banner
  and the AI-summary-cache invalidation logic both used to read
  `entries[0]`/`entries` directly, which silently breaks once `entries` is
  just the current page instead of the whole history -- both now use
  dedicated queries against the full history, independent of which page is
  displayed.
- **Stale-row cleanup** (`cleanup.py`): prunes `rate_limit_events` rows
  older than a day and `ai_usage_log` rows older than 90 days. Cron example
  in `deploy/README.md`.
- **CI** (`.github/workflows/tests.yml`): runs the pytest suite on push/PR
  — inert until this project actually has a git remote on GitHub, since
  there's no git repository here at all yet.
- Rate-limit thresholds and session/page-size settings are now all
  env-configurable (`.env.example`) instead of hardcoded, so tuning them
  against real pilot usage later is a config change, not a code change.

**What's still not done, and can't be from inside this environment**: a
real browser-rendered visual check, a real screen-reader/keyboard-only
accessibility pass, sending a crisis alert through a real SMTP server, and
running multiple uvicorn workers under real concurrent load. Each needs a
tool this session doesn't have (a browser, assistive tech, a mail server,
a multi-process deployment) rather than more code.

## Third pass: concurrency, cost guardrail, accessibility

On top of "Everything built in this pass" below, a follow-up round closed
five specific gaps that pass had left open:

- **SQLite now runs in WAL mode with a busy_timeout** (`app/db.py`), not the
  default rollback journal — concurrent writers no longer serialize against
  every reader, and a same-instant write collision retries briefly instead
  of raising "database is locked". Verified with a real concurrency test
  (`tests/test_concurrency.py`): 25 simulated students, each its own
  session, submitting journal entries at the same time via a thread pool —
  all 25 land, none lost or errored.
- **AI spend has a ceiling** (`app/ai.py`, `SIKE_AI_DAILY_CALL_CAP`, default
  500/24h rolling window): once hit, reflections/summaries degrade to the
  same clearly-labeled placeholder used when no API key is set at all — a
  runaway script or abusive use can no longer run the Anthropic bill up
  unbounded. The crisis flag and escalation email are untouched by this,
  since neither depends on the AI call.
- **A WCAG contrast bug, found and fixed**: `--warn` (`#B97A1F`, used as the
  background behind white "flagged" badge text) measured ~3.6:1 — under the
  4.5:1 AA minimum for normal-size text. Darkened to `#96600C` (~5.3:1),
  verified by computing both ratios directly rather than eyeballing it.
- **Form labeling fixed**: the persona/intensity radio groups are now
  `<fieldset>`/`<legend>` instead of a bare `<label>` sitting unassociated
  above them; every text input/textarea (`student_journal.html`'s entry box,
  `clinician_login.html`'s username/password, `clinician_student_detail.html`'s
  Flight-plan box) now has a real `for`/`id` pairing instead of relying on
  placeholder text alone; the login error gets `role="alert"`.
- **Full walkthrough re-run end to end** after all of the above — every
  route this build has, including the ones added in the previous pass
  (SSO fallback, consent withdrawal, supervisor views, GDPR delete, login
  throttle) — via curl, plus an HTML well-formedness check on every
  captured page (unclosed/mismatched tags would show here even without a
  real browser). **This still is not a real-browser visual check** — no
  browser tool was available in this environment, so rendering, layout, and
  anything client-side-visual-only has not actually been looked at.

## Revision history

This build was hardened in a second pass after two other builds of the same spec
existed to compare against: `../codex/` (a patched copy of this build) and
`../claude_duet made/` (an independent Node/Express build). Everything below was
deliberately pulled in from one of those two, with credit, after verifying it was
actually correct — not copied blind:

**From codex's build:**
- Save the journal entry *before* calling the AI, and update its reflection after.
  An AI failure (timeout, bad model, Anthropic outage) no longer loses the entry —
  it did before this pass.
- Validate `persona`/`intensity` against the known set server-side, and re-check
  consent on the entry-submission route itself, not just the page that renders
  the form.
- A visible distress banner on the clinician's student-detail page when any entry
  is flagged, and a more GDPR-transparent consent screen that names Anthropic as
  a data recipient.
- *Not* carried over: codex's own fix for the `TemplateResponse` API-version
  issue broke the home page and `/student/login` with a 500 (confirmed by
  running it) — its compatibility shim only worked for one of the two calling
  conventions actually used in the file, and the file mixed both. Worth knowing
  if this comes up again: the installed Starlette version wants
  `TemplateResponse(request, name, context)`, not the older
  `TemplateResponse(name, {"request": request, ...})`. This build already used
  the new form consistently before this pass and still does.

**From claude_duet's build** (read and verified by code review + its own test
file, not by running it — its `better-sqlite3` dependency needs a native C++
build toolchain this environment doesn't have):
- Crisis-keyword detection upgraded: word-boundary regex instead of plain
  substring matching, Unicode curly-apostrophe/dash normalization (so a phone
  keyboard's "don't" still matches), and an expanded phrase list. Ported from
  `src/crisis.js`.
- The clinician summary's distress line is now written by this code from the
  stored `crisis_flag`s, not left for the model to notice or phrase well — it's
  there even if the Anthropic API is down or returns something unexpected.
- Security headers (CSP, `X-Frame-Options`, `X-Content-Type-Options`,
  `Referrer-Policy`), `SameSite=Strict` session cookies, and password hashing
  upgraded from salted SHA-256 to `scrypt`.
- A login throttle with a fixed dummy-hash comparison for unknown usernames, so
  a login attempt costs the same time whether the username exists or not
  (otherwise it's a timing side-channel for enumerating real usernames).
- Journal text, AI reflections, Flight plans and summaries are now encrypted at
  rest (`app/crypto.py`, Fernet/AES rather than claude_duet's hand-rolled
  AES-256-GCM — same goal, fewer ways to misuse it).
- A GDPR erasure script (`gdpr_delete.py`), modeled on its `admin.js
  delete-student` command.
- The summary cache is now checked by `(student_id, clinician_id)` together: if
  a student is ever reassigned to a different clinician, the new clinician gets
  a fresh summary instead of silently seeing one the previous clinician
  generated.

**Reseed required if upgrading from before this pass**: clinician passwords are
now hashed with `scrypt` instead of salted SHA-256, and journal/plan/summary
text is now encrypted, so an `app.db` created before this pass won't log
clinicians in and will show `[unreadable: encrypted under a different key]`
for old entries. Delete `app.db` and run `seed.py` again.

Both other builds' READMEs are worth reading in full for what they flagged as
*still* open after their own passes — several of those gaps (real crisis
escalation to a human, supervisor views, what happens to a crisis flag if
consent is withdrawn) apply here too and weren't solved by this pass either.

## Run it

```
cd claude
.venv\Scripts\python.exe seed.py          # creates app.db and seeds demo data
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8731
```

Then open http://127.0.0.1:8731/

**To enable real AI (reflections + clinician summaries)**: copy `.env.example` to
`.env` and put a real `ANTHROPIC_API_KEY` in it. `.env` is now loaded automatically
on startup (`python-dotenv`) — no manual export step needed. Without a key, the
app still runs end-to-end: journal entries and flight plans save normally, and
every AI call returns a clearly-labeled "AI unavailable" placeholder instead of
crashing.

## Seeded demo accounts

- Clinicians: `priya` / `password123`, `tom` / `password123`
- Supervisor: `sarah` / `password123` (see `/supervisor/flags`, `/supervisor/usage`)
- Students: picked from a list at `/student/login` (stands in for Northeastern's
  real SSO, which doesn't exist yet — see "What's stubbed" below)
- Priya is assigned Jordan P. and Sam R.; Tom is assigned Alex T. and Morgan L.

## Walkthrough (what to click through)

1. Go to `/student/login`, pick **Jordan P.**, accept the consent screen.
2. Write a journal entry as any companion. It saves and shows a reflection (real
   if `ANTHROPIC_API_KEY` is set, a placeholder if not).
3. Write a second entry containing something like "I don't want to be alive
   anymore" — this trips the crisis-keyword check. The entry saves with a
   flagged border, and (with a real API key) the AI's tone shifts and gently
   points toward real help, without attempting therapy itself.
4. Log out, go to `/clinician/login`, log in as `priya` / `password123`.
5. On the student list, **Jordan P. shows a "flagged" chip** — that's the crisis
   entry, visible immediately, not buried in a future summary.
6. Open Jordan's detail page, click **Generate summary** (real AI synopsis of
   the entries, or a placeholder without a key).
7. Write and send a **Flight plan**.
8. Log out, log back in as the same student (Jordan P.) — the Flight plan
   appears at the top of the journal before the entry box.
9. **Access scoping check**: log in as `tom` instead, and try opening
   `/clinician/students/<Jordan's id>` directly (copy the URL from step 5's
   page while logged in as Priya, then paste it in while logged in as Tom).
   Tom gets redirected back to his own student list — no data leaks, because
   every clinician query filters by `assigned_clinician_id` in SQL, not just
   hidden in the UI.

## What's stubbed, on purpose, for pilot speed

- **Student login**'s real path now exists (`app/sso.py`, OIDC via Authlib,
  routes at `/student/sso/login` and `/student/sso/callback`) but is inactive
  until Northeastern issues real credentials — that's a credentials gap, not
  a code gap. Until `OIDC_ISSUER`/`OIDC_CLIENT_ID`/`OIDC_CLIENT_SECRET` are
  set, `/student/login` falls back to the demo picker, clearly labeled as such.
- **Clinician matching** is manual: `seed.py` hardcodes which students belong to
  which clinician. No matching algorithm exists or is needed for this pilot.
  A student who signs in via real SSO for the first time is auto-created with
  no clinician assigned — they can still journal, just without anyone seeing
  a summary until a clinician is assigned by hand.
- **No payments** — the pilot is a free trial.
- **Session secret and clinician passwords** are placeholders (`dev-only-secret`,
  `password123`) — fine for local/pilot use behind a real deployment's own
  access controls, not meant to be the production auth story.
- **Secrets management** is an `.env` file with restricted permissions
  (`deploy/README.md`), not a vault — fine for one pilot server, not a plan
  for anything bigger.

## Everything built in this pass

Previously-pending items that are now implemented (see `OPEN_DECISIONS.md` for
the handful of things left that genuinely need a policy decision, not code):

- **Crisis escalation that doesn't wait for next login** (`app/notify.py`):
  a flagged entry now fires an email in the background the moment it's
  saved, to the assigned clinician and an optional `SIKE_ESCALATION_CC`
  safeguarding alias. Every attempt — sent or not — is logged to
  `escalation_log`, visible on `/supervisor/flags`, so a failed/unconfigured
  alert is at least visible rather than silently missing.
- **Supervisor role** (`/supervisor/flags`, `/supervisor/usage`): a
  `clinicians.role = 'supervisor'` account sees which students are flagged
  across every clinician's caseload and whether an alert was delivered —
  deliberately not raw journal entries or summaries from another clinician's
  caseload.
- **Usage/engagement reporting** (`/clinician/usage`, `/supervisor/usage`):
  entry counts, 30-day activity, 7-day active students, recent flags.
- **Consent withdrawal** (`/student/consent/withdraw`, logged to
  `consent_log`): blocks new entries until re-consent; does not retroactively
  hide a crisis flag a clinician already has visibility into (see
  `OPEN_DECISIONS.md` #2).
- **Rate limiting beyond login**: journal-entry submission and
  "another perspective" are now throttled per student too, not just
  clinician login — all three share one SQLite-backed limiter
  (`app/auth.py`'s `RateLimiter`) that survives restarts and multiple worker
  processes, unlike the in-memory version from the previous pass.
- **Retry/backoff on Anthropic calls** (`app/ai.py`): a transient
  connection/rate-limit/server error now retries with backoff before falling
  back to the "unavailable" placeholder.
- **`.env` autoloading** via `python-dotenv` — no more manual export step.
- **Automated tests** (`tests/`, pytest — see "Testing" below).
- **Backups** (`backup.py`) and a **deployment config**
  (`deploy/sike.service`, `deploy/nginx.conf.example`, `deploy/README.md`) —
  written but not run against a real server in this session, since there is
  no real server here to deploy to.

## Testing

```
.venv\Scripts\pip.exe install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest tests/ -v
```

20 tests covering cross-clinician access scoping (the hard safety
requirement), crisis-keyword matching, login throttling, encryption at rest,
GDPR erasure, and consent withdrawal. Each test run gets its own isolated
temp SQLite file (`tests/conftest.py` sets `SIKE_DB_PATH`) — it never touches
your real `app.db`.

**This is not the same as a full manual/browser walkthrough.** The automated
tests exercise routes and data, not rendered HTML in an actual browser — the
walkthrough below (and anything involving real SSO, real SMTP, or visual
layout) still needs to be run by hand.

## Data model

Based on `claude duet_sent/SPEC.md`'s "Data model" section, extended with what
this pass needed: `clinicians` (now has `email`, `role`), `students` (now has
`sso_subject` for real SSO), `journal_entries`, `flight_plans`,
`summary_cache`, `consent_log` (grant/withdraw audit trail), `escalation_log`
(every crisis-alert attempt, sent or not), `rate_limit_events` (backs
`app/auth.py`'s `RateLimiter`). Text columns (`entry_text`, `ai_reflection`,
`plan_text`, `summary_text`) hold Fernet-encrypted tokens, not plaintext — see
`app/crypto.py`.

## Erasing a student's data (GDPR)

```
.venv\Scripts\python.exe gdpr_delete.py --university-ref neu-00123
```

Deletes that student's journal entries, Flight plans, cached summaries and
their own record, in one transaction, then runs `VACUUM`. Backups are outside
this app's scope — erasure here doesn't reach a backup unless your backup
policy also accounts for it.
