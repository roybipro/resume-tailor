"""Which tables/columns hold Fernet-encrypted values, and whether any such value exists.

Shared by ``scripts/rotate_fernet_key.py`` and the key guard in :mod:`app.core.crypto`.
"""

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import ProgrammingError

from app.db import models  # noqa: F401  (registers tables on Base.metadata)
from app.db.base import Base
from app.db.types import EncryptedJSON, EncryptedText

FERNET_TOKEN_PREFIX = "gAAAAA"  # every Fernet token (version byte 0x80) starts like this


def encrypted_columns() -> dict[str, list[str]]:
    """``table -> [column, ...]`` for every ``EncryptedText``/``EncryptedJSON`` model column."""
    out: dict[str, list[str]] = {}
    for table in Base.metadata.sorted_tables:
        cols = [c.name for c in table.columns if isinstance(c.type, EncryptedText | EncryptedJSON)]
        if cols:
            out[table.name] = cols
    return out


def has_encrypted_values(conn: Connection) -> bool:
    """Whether any encrypted column holds a Fernet token (one cheap ``EXISTS`` per table).

    Looking for the token prefix (not just "not NULL") keeps plaintext rows that a pending
    migration is about to encrypt from counting. A missing table or column (database not
    migrated yet) means no encrypted data. Key material is never read or logged.
    """
    for table, columns in encrypted_columns().items():
        cond = " OR ".join(f"CAST(\"{c}\" AS text) LIKE '{FERNET_TOKEN_PREFIX}%'" for c in columns)
        try:
            with conn.begin_nested():
                found = conn.execute(
                    sa.text(f'SELECT EXISTS (SELECT 1 FROM "{table}" WHERE {cond})')
                )
                if found.scalar():
                    return True
        except ProgrammingError:  # undefined table / column: not migrated yet
            continue
    return False
