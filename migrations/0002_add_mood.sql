-- Optional 1-5 mood rating on a journal entry, for a lightweight trend view
-- (student-side and clinician-side). Nullable: existing rows and any entry
-- where the student skips it both just have mood = NULL. Not encrypted like
-- entry_text/ai_reflection -- it's a single digit 1-5, not free text, and
-- the trend sparkline needs to query it directly without decrypting every row.
ALTER TABLE journal_entries ADD COLUMN mood INTEGER;
