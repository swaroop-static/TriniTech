# Open decisions this build can't make for you

Everything here needs a person with the right authority (clinical,
safeguarding, legal) to decide -- not another line of code. Where a default
was still needed to make the app runnable, the default and where it's
implemented is noted, but it is a placeholder, not a recommendation.

1. **Crisis escalation beyond the counsellor.** `app/notify.py` sends an
   email the moment an entry is flagged, instead of waiting for the
   clinician's next login. As of this pass it's broader than just the
   assigned clinician and `SIKE_ESCALATION_CC`: every clinician with
   `role='supervisor'` is cc'd automatically (picked up from claude_duet's
   build, which routes to a trainee's specific supervisor -- our schema has
   no per-trainee supervisor link, so this broadens to every supervisor
   instead, fine at pilot scale), and an optional, separate
   `SIKE_ESCALATION_EMAIL` can be set to hear on an out-of-hours basis
   (`SIKE_OFFICE_HOURS`/`SIKE_OFFICE_DAYS`/`SIKE_TIMEZONE`,
   `SIKE_ESCALATION_WHEN=always|out_of_hours|never`), or when the student has
   no clinician assigned at all (unless turned off with
   `SIKE_ESCALATION_WHEN=never`). It is still just email, still
   best-effort, and still has no SMS/phone escalation and no defined "nobody
   acted within N hours" fallback. `/supervisor/flags` exists so a supervisor
   *can* check whether an alert was ever delivered (`escalation_log`, now one
   row per recipient), but nothing pages anyone automatically if a send
   failed. Needs: a real safeguarding escalation policy (who, what channel,
   what timeout) to build against -- the mechanics above are just what that
   policy would configure, not a policy by themselves.

2. **Crisis flag visibility after consent withdrawal.** Now a setting,
   `SIKE_FLAGS_WHEN_NOT_SHARING` (`app/main.py`), picked up from
   claude_duet's build, which had turned the same open question into a
   setting rather than a hardcoded answer. Default `full_access` matches
   what this app already shipped with (a judgment call favoring safety over
   a strict reading of withdrawal): withdrawing consent blocks *new* entries
   but a clinician keeps access to previously-written entries and flags.
   `hidden` makes the student disappear from the clinician entirely once not
   sharing, flags included -- claude_duet's own spec-matching default.
   `flag_only` hides the student from the normal list but still shows a
   pseudonym-and-count-only row on `/clinician/students` if they have an
   existing flag, with no entry content and no link into their journal. The
   default is unchanged here deliberately -- which of the three is right is
   still a safeguarding-officer decision, not an engineering one.

3. **GDPR transparency vs. "the student should never know a summary
   exists."** Now a setting, `SIKE_TELL_STUDENTS_ABOUT_SUMMARIES`
   (`app/main.py`, default `true`), also picked up from claude_duet's build.
   `true` (the existing, unchanged default) names Anthropic as a data
   recipient on the consent screen and says a clinician-facing summary is
   generated. `false` only says the clinician can read the journal, with no
   mention of a summary -- closer to the unobtrusive feel claude_duet's own
   README flags as being in tension with full transparency. Needs a decision
   on which value the university's DPO wants; claude_duet's README notes
   `true` is the safer reading of UK GDPR transparency, for what that's
   worth against the unobtrusiveness goal.

4. **Backup retention period.** `backup.py` defaults to 30 days
   (`SIKE_BACKUP_RETENTION_DAYS`) purely so the script has *a* number. A GDPR
   erasure via `gdpr_delete.py` does not reach into existing backups -- a
   real retention period has to come from an actual data-retention policy,
   not an engineering guess.

5. **Insurance and clinical liability review.** Nothing in this codebase
   changes this. A mental-health-adjacent product with an AI in the loop and
   real crisis-keyword detection needs a liability/insurance review before a
   real pilot, independent of how well the code works.

6. **Clinical advisor / safeguarding sign-off on the keyword approach
   itself.** `app/ai.py`'s crisis detection is deterministic keyword
   matching (hardened this pass with word-boundary + Unicode normalization),
   not a risk assessment. It will miss phrasings it doesn't know and will
   occasionally flag a figure of speech. Whether that false-negative/
   false-positive balance is acceptable for a real pilot is a clinical
   judgment call, not a testing question.

7. **Supervisor role scope.** `/supervisor/flags` and `/supervisor/usage`
   were built with a narrow, specific scope (crisis flags and
   whether an alert fired; aggregate usage numbers) deliberately excluding
   raw journal entries or AI summaries, to avoid a supervisor seeing a
   clinician's full caseload content without being assigned to it. Whether a
   supervisor *should* be able to see more (e.g. a flagged entry's actual
   text, for triage) is a role-design decision this build doesn't resolve.
