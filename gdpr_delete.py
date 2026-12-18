"""UK GDPR erasure for one student: deletes every row referencing them and
the student record itself, in one transaction.

Idea borrowed from claude_duet's build (scripts/admin.js `delete-student`),
which does the same erasure plus a VACUUM afterward -- backups are outside
this app, so erasure needs a matching backup-retention policy to actually mean
something (see backup.py's docstring and OPEN_DECISIONS.md).

Usage:
    python gdpr_delete.py --university-ref neu-00123
    python gdpr_delete.py --student-id <uuid>
"""
import argparse
import sys

from app import db

# Every table with a student_id (or equivalent) column. Kept as an explicit
# list, not a reflection-based "find all FKs" trick: a new table added later
# and forgotten here would otherwise erase silently incompletely, which is
# worse than a loud error.
_TABLES_WITH_STUDENT_ID = [
    "escalation_log", "consent_log", "flight_plans", "journal_entries", "summary_cache",
]


def erase_student(conn, student_id: str) -> None:
    conn.execute("BEGIN")
    for table in _TABLES_WITH_STUDENT_ID:
        conn.execute(f"DELETE FROM {table} WHERE student_id = ?", (student_id,))
    conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
    conn.commit()


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--student-id")
    group.add_argument("--university-ref")
    parser.add_argument("--yes", action="store_true", help="Skip the confirmation prompt.")
    args = parser.parse_args()

    conn = db.get_conn()
    if args.student_id:
        row = conn.execute(
            "SELECT id, display_name, university_ref FROM students WHERE id = ?", (args.student_id,)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id, display_name, university_ref FROM students WHERE university_ref = ?",
            (args.university_ref,),
        ).fetchone()

    if not row:
        print("No matching student found.")
        sys.exit(1)

    print(f"About to permanently erase: {row['display_name']} ({row['university_ref']}, id={row['id']})")
    entry_count = conn.execute(
        "SELECT COUNT(*) FROM journal_entries WHERE student_id = ?", (row["id"],)
    ).fetchone()[0]
    plan_count = conn.execute(
        "SELECT COUNT(*) FROM flight_plans WHERE student_id = ?", (row["id"],)
    ).fetchone()[0]
    print(f"  {entry_count} journal entries, {plan_count} flight plans, any cached summaries/consent/escalation history.")

    if not args.yes:
        confirm = input("Type DELETE to proceed: ")
        if confirm != "DELETE":
            print("Aborted, nothing deleted.")
            sys.exit(1)

    erase_student(conn, row["id"])
    conn.execute("VACUUM")
    conn.close()
    print("Erased.")


if __name__ == "__main__":
    _main()
