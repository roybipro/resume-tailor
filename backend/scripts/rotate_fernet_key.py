"""Re-encrypt every stored upload with the primary Fernet key.

Usage: ``uv run python scripts/rotate_fernet_key.py [--dry-run]``

Set ``RT_FERNET_KEY`` to the NEW key and ``RT_FERNET_OLD_KEYS`` to the key(s) the files are
currently encrypted with. Files already readable with the primary key are skipped, so the
script is idempotent. Files no configured key can decrypt are reported and left untouched
(exit code 1). Back up the storage directory first.
"""

import argparse
import sys
from dataclasses import dataclass

from cryptography.fernet import InvalidToken

from app.parsing import storage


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="report only; change nothing")
    args = parser.parse_args(argv)
    try:
        report = rotate_all(dry_run=args.dry_run)
    except storage.FernetConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    verb = "would rotate" if args.dry_run else "rotated"
    print(
        f"{verb}: {report.rotated}; already current: {report.already_current}; "
        f"failed: {report.failed}"
    )
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
