"""Takes a consistent SQLite backup and prunes old ones.

Run on a schedule (see deploy/sike.timer / cron example in deploy/README.md).
Uses sqlite3's own `VACUUM INTO`, which produces a complete, non-corrupt
snapshot even if the app is mid-write at the moment this runs (unlike copying
the .db file directly, which can grab a half-written page) -- no need to stop
the app first.

Retention matters here specifically because of gdpr_delete.py: erasing a
student from the live DB does nothing about a backup taken before the
erasure. A real retention number is a policy decision (see OPEN_DECISIONS.md),
not something this script can decide on its own -- SIKE_BACKUP_RETENTION_DAYS
defaults to 30 only as a starting point for pilot use.
"""
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from app import db

BACKUP_DIR = Path(os.environ.get("SIKE_BACKUP_DIR", str(Path(__file__).resolve().parent / "backups")))
RETENTION_DAYS = int(os.environ.get("SIKE_BACKUP_RETENTION_DAYS", "30"))


def run_backup() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = BACKUP_DIR / f"app_{stamp}.db"

    conn = db.get_conn()
    conn.execute("VACUUM INTO ?", (str(dest),))
    conn.close()
    return dest


def prune_old_backups() -> list[Path]:
    cutoff = time.time() - RETENTION_DAYS * 86400
    removed = []
    for path in BACKUP_DIR.glob("app_*.db"):
        if path.stat().st_mtime < cutoff:
            path.unlink()
            removed.append(path)
    return removed


if __name__ == "__main__":
    dest = run_backup()
    print(f"Backed up to {dest}")
    removed = prune_old_backups()
    if removed:
        print(f"Pruned {len(removed)} backup(s) older than {RETENTION_DAYS} days.")
    sys.exit(0)
