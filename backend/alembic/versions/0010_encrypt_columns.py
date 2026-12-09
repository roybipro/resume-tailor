"""Encrypt sensitive columns at rest with the app's Fernet key.

Each column below becomes ``TEXT`` holding a Fernet token (see ``app.db.types``): a new
``<col>__enc`` column is added, every row is encrypted in Python in batches with the configured
key (``app.core.crypto``), then the old column is dropped and the new one renamed. Downgrade
decrypts back into the original types. The immutability triggers on ``profile_versions``,
``tailored_resumes`` and ``cover_letters`` reject every UPDATE, so they are disabled for the
rewrite and re-enabled before the (single, transactional) migration commits.

No SQL in the app, indexes or triggers reads inside these columns; only ``jobs.analysis IS NOT
NULL`` is used, which still works because ``None`` stays SQL ``NULL``.

Revision ID: 0010_encrypt_columns
Revises: 0009_llm_run_cost
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0010_encrypt_columns"
down_revision = "0009_llm_run_cost"
branch_labels = None
depends_on = None

BATCH = 500
IMMUTABLE_TRIGGERS = {
    "profile_versions": "profile_versions_immutable",
    "tailored_resumes": "tailored_resumes_immutable",
    "cover_letters": "cover_letters_immutable",
}
INTEGER_ID_TABLES = {"tailored_edits"}  # BIGINT identity ids; every other table has UUID text ids


@dataclass(frozen=True)
class Col:
    name: str
    is_json: bool
    nullable: bool
    plain_type: Any
    server_default: str | None = None


COLUMNS: dict[str, list[Col]] = {
    "profiles": [Col("name", False, False, sa.String(200))],
    "profile_versions": [
        Col("data", True, False, JSONB()),
        Col("note", False, False, sa.String(500), ""),
    ],
    "uploads": [Col("filename", False, False, sa.String(255), "")],
    "jobs": [Col("jd_text", False, False, sa.Text()), Col("analysis", True, True, JSONB())],
    "jd_drafts": [Col("jd_text", False, False, sa.Text())],
    "tailored_resumes": [Col("data", True, False, JSONB()), Col("report", True, True, JSONB())],
    "tailored_edits": [Col("text", False, True, sa.Text())],
    "applications": [Col("notes", False, False, sa.Text(), "")],
    "cover_letters": [Col("data", True, False, JSONB()), Col("report", True, False, JSONB())],
}


def _rewrite(table: str, cols: list[Col], convert: Callable[[Col, Any], Any], cast: str) -> None:
    """Fill ``<col>__new`` from ``<col>`` for every row, in id-ordered batches."""
    conn = op.get_bind()
    names = ", ".join(c.name for c in cols)
    select = sa.text(f"SELECT id, {names} FROM {table} WHERE id > :last ORDER BY id LIMIT :n")
    sets = ", ".join(
        f"{c.name}__new = " + (f"CAST(:{c.name} AS {cast})" if cast and c.is_json else f":{c.name}")
        for c in cols
    )
    update = sa.text(f"UPDATE {table} SET {sets} WHERE id = :id")
    last: int | str = 0 if table in INTEGER_ID_TABLES else ""
    while True:
        rows = conn.execute(select, {"last": last, "n": BATCH}).mappings().all()
        if not rows:
            return
        params = [
            {"id": row["id"], **{c.name: convert(c, row[c.name]) for c in cols}} for row in rows
        ]
        conn.execute(update, params)
        last = rows[-1]["id"]


def _encrypt(col: Col, value: Any) -> str | None:
    from app.core.crypto import encrypt_str  # imported lazily: needs the configured key

    if value is None and col.nullable:
        return None
    if col.is_json:
        return encrypt_str(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    return encrypt_str(value)


def _decrypt(col: Col, value: str | None) -> str | None:
    from app.core.crypto import decrypt_str

    if value is None:
        return None
    plain = decrypt_str(value)
    if col.is_json and col.nullable and json.loads(plain) is None:
        return None
    return plain  # JSON text is cast to jsonb by the UPDATE


def _swap(table: str, cols: list[Col], *, restore_defaults: bool) -> None:
    for c in cols:
        op.drop_column(table, c.name)
        op.alter_column(table, f"{c.name}__new", new_column_name=c.name)
        if not c.nullable:
            op.alter_column(table, c.name, nullable=False)
        if restore_defaults and c.server_default is not None:
            op.alter_column(table, c.name, server_default=c.server_default)


def _migrate(*, to_encrypted: bool) -> None:
    # Load (or, on a first run with no encrypted data, create) the key before any DDL takes
    # table locks: the key guard reads the database on a separate connection.
    from app.core.crypto import get_fernets

    get_fernets()
    for table in IMMUTABLE_TRIGGERS:
        op.execute(f"ALTER TABLE {table} DISABLE TRIGGER {IMMUTABLE_TRIGGERS[table]}")
    for table, cols in COLUMNS.items():
        for c in cols:
            column_type = sa.Text() if to_encrypted else c.plain_type
            op.add_column(table, sa.Column(f"{c.name}__new", column_type, nullable=True))
        if to_encrypted:
            _rewrite(table, cols, _encrypt, cast="")
            _swap(table, cols, restore_defaults=False)  # no server defaults on ciphertext
        else:
            _rewrite(table, cols, _decrypt, cast="jsonb")
            _swap(table, cols, restore_defaults=True)
    for table in IMMUTABLE_TRIGGERS:
        op.execute(f"ALTER TABLE {table} ENABLE TRIGGER {IMMUTABLE_TRIGGERS[table]}")


def upgrade() -> None:
    _migrate(to_encrypted=True)


def downgrade() -> None:
    logging.getLogger("alembic.runtime.migration").warning(
        "Downgrading 0010_encrypt_columns writes PLAINTEXT back into the database "
        "(resumes, job descriptions, notes, cover letters). Protect or wipe this database "
        "and any backup of it afterwards."
    )
    _migrate(to_encrypted=False)
