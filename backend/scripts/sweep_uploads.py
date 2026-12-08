"""Delete stored upload files that no profile ever committed (no ``uploads`` row).

Usage: ``uv run python scripts/sweep_uploads.py [--ttl-hours N] [--dry-run]``

Files younger than the TTL (default ``RT_UPLOAD_ORPHAN_TTL_HOURS``, 24) are kept because a
commit may still be on its way. The API also runs this once at startup.
"""

import argparse
import time

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import Upload
from app.db.session import SessionLocal
from app.parsing import storage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ttl-hours", type=float, default=None, help="override the TTL")
    parser.add_argument("--dry-run", action="store_true", help="only count, delete nothing")
    args = parser.parse_args()
    ttl = get_settings().upload_orphan_ttl_hours if args.ttl_hours is None else args.ttl_hours
    with SessionLocal() as session:
        if args.dry_run:
            cutoff = time.time() - ttl * 3600
            known = set(session.scalars(select(Upload.id)))
            count = sum(
                1
                for p in storage.uploads_dir().glob("*.bin")
                if p.stem not in known and p.stat().st_mtime < cutoff
            )
            print(f"{count} orphaned upload file(s) would be removed")
            return 0
        removed = storage.sweep_orphan_uploads(session, ttl_hours=ttl)
    print(f"removed {removed} orphaned upload file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
