"""Re-encrypt every stored upload and encrypted DB column with the primary Fernet key.

Usage: ``uv run python scripts/rotate_fernet_key.py [--dry-run] [--skip-files] [--skip-db]``

Set ``RT_FERNET_KEY`` to the NEW key and ``RT_FERNET_OLD_KEYS`` to the key(s) the data is
currently encrypted with. Values already readable with the primary key are skipped, so the
script is idempotent. Values no configured key can decrypt are reported and left untouched
(exit code 1). Each table is rewritten in its own transaction, with its user triggers (the
immutability triggers) disabled only inside that transaction. Back up the storage directory
and the database first.
"""

import argparse
import sys
from dataclasses import dataclass, field

import sqlalchemy as sa
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from app.db.base import Base
from app.db.encrypted_data import encrypted_columns
from app.parsing import storage

BATCH = 500


@dataclass
class RotationReport:
    rotated: int = 0
    already_current: int = 0
    failed: int = 0


def rotate_all(*, dry_run: bool = False) -> RotationReport:
    primary, multi = storage.get_fernets()
    report = RotationReport()
    for path in sorted(storage.uploads_dir().glob("*.bin")):
        token = path.read_bytes()
        try:
            primary.decrypt(token)
        except InvalidToken:
            pass
        else:
            report.already_current += 1
            continue
        try:
            new_token = multi.rotate(token)
        except InvalidToken:
            report.failed += 1
            print(f"cannot decrypt {path.name} with any configured key", file=sys.stderr)
            continue
        if not dry_run:
            storage.write_private(path, new_token)
        report.rotated += 1
    return report


@dataclass
class ColumnRotationReport(RotationReport):
    per_column: dict[str, int] = field(default_factory=dict)
    """``table.column`` -> values rotated (or that would be, with ``dry_run``)."""


def _rotate_token(
    token: str, primary: Fernet, multi: MultiFernet, report: RotationReport, where: str
) -> str | None:
    raw = token.encode("ascii")
    try:
        primary.decrypt(raw)
    except InvalidToken:
        pass
    else:
        report.already_current += 1
        return None
    try:
        new = multi.rotate(raw)
    except InvalidToken:
        report.failed += 1
        print(f"cannot decrypt {where} with any configured key", file=sys.stderr)
        return None
    report.rotated += 1
    return new.decode("ascii")


def rotate_table(
    conn: Connection,
    table: str,
    columns: list[str],
    report: ColumnRotationReport,
    *,
    dry_run: bool = False,
) -> None:
    """Rotate ``columns`` of ``table`` on ``conn`` (the caller owns the transaction)."""
    primary, multi = storage.get_fernets()
    # FOR UPDATE: a concurrent writer cannot change a row between our read and our write.
    select = sa.text(
        f"SELECT id, {', '.join(columns)} FROM {table} WHERE id > :last ORDER BY id LIMIT :n "
        "FOR UPDATE"
    )
    disabled = False
    # String UUID ids start below every value as ""; integer ids (tailored_edits) as 0.
    last: int | str = 0 if Base.metadata.tables[table].c.id.type.python_type is int else ""
    while True:
        rows = conn.execute(select, {"last": last, "n": BATCH}).mappings().all()
        if not rows:
            break
        last = rows[-1]["id"]
        for row in rows:
            changed: dict[str, str] = {}
            for col in columns:
                if row[col] is None:
                    continue
                where = f"{table}.{col} id={row['id']}"
                new = _rotate_token(row[col], primary, multi, report, where)
                if new is not None:
                    changed[col] = new
                    key = f"{table}.{col}"
                    report.per_column[key] = report.per_column.get(key, 0) + 1
            if changed and not dry_run:
                if not disabled:  # immutability triggers reject UPDATE; this tx only
                    conn.execute(sa.text(f"ALTER TABLE {table} DISABLE TRIGGER USER"))
                    disabled = True
                sets = ", ".join(f"{c} = :{c}" for c in changed)
                # Compare-and-set on the old ciphertext: never overwrite a concurrent change.
                same = " AND ".join(f"{c} IS NOT DISTINCT FROM :old_{c}" for c in changed)
                result = conn.execute(
                    sa.text(f"UPDATE {table} SET {sets} WHERE id = :id AND {same}"),
                    {"id": row["id"], **changed, **{f"old_{c}": row[c] for c in changed}},
                )
                if result.rowcount != 1:
                    raise RuntimeError(
                        f"{table} id={row['id']} changed during rotation; stop the app and re-run"
                    )
    if disabled:
        conn.execute(sa.text(f"ALTER TABLE {table} ENABLE TRIGGER USER"))


def rotate_columns(*, dry_run: bool = False) -> ColumnRotationReport:
    """Rotate every encrypted column, one transaction per table."""
    from app.db.session import engine

    report = ColumnRotationReport()
    for table, columns in encrypted_columns().items():
        with engine.begin() as conn:
            rotate_table(conn, table, columns, report, dry_run=dry_run)
    return report


def _print(label: str, report: RotationReport, dry_run: bool) -> None:
    verb = "would rotate" if dry_run else "rotated"
    print(
        f"{label}: {verb}: {report.rotated}; already current: {report.already_current}; "
        f"failed: {report.failed}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="report only; change nothing")
    parser.add_argument("--skip-files", action="store_true", help="do not touch upload files")
    parser.add_argument("--skip-db", action="store_true", help="do not touch the database")
    args = parser.parse_args(argv)
    failed = 0
    try:
        if not args.skip_files:
            files = rotate_all(dry_run=args.dry_run)
            _print("files", files, args.dry_run)
            failed += files.failed
        if not args.skip_db:
            columns = rotate_columns(dry_run=args.dry_run)
            _print("db columns", columns, args.dry_run)
            for name, count in sorted(columns.per_column.items()):
                print(f"  {name}: {count}")
            failed += columns.failed
    except storage.FernetConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:  # a row changed mid-rotation (the table's transaction rolled back)
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        print(f"database error: {type(exc).__name__}", file=sys.stderr)
        return 2
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
