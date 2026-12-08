"""Column types that store values encrypted at rest with the app's Fernet key.

``EncryptedText`` holds a ``str``; ``EncryptedJSON`` holds any JSON value (dicts here). Both are
stored as a Fernet token in a ``TEXT`` column, encrypted on bind and decrypted on load with
:mod:`app.core.crypto` (the same key setup as uploaded files). ``None`` is stored as SQL
``NULL``, so ``IS [NOT] NULL`` still works; every other SQL operator on these columns
(``=``, ``LIKE``, ordering, JSON operators) would compare ciphertext and is refused at
query-build time. Filter in Python, or add a non-sensitive derived column.

A value that no configured key can open raises :class:`app.core.crypto.ColumnDecryptError`.
"""

import json
from typing import Any

from sqlalchemy import Text
from sqlalchemy.engine import Dialect
from sqlalchemy.sql import operators
from sqlalchemy.types import TypeDecorator

from app.core.crypto import decrypt_str, encrypt_str

_ALLOWED_OPS = {operators.is_, operators.is_not}


class _NoSqlComparator(TypeDecorator.Comparator[Any]):
    def operate(self, op: Any, *other: Any, **kwargs: Any) -> Any:
        if op not in _ALLOWED_OPS:
            raise NotImplementedError(
                f"encrypted column {self.expr} cannot be used with {op.__name__} in SQL; "
                "filter or sort in Python instead"
            )
        return super().operate(op, *other, **kwargs)

    def reverse_operate(self, op: Any, other: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(f"encrypted column {self.expr} cannot be used in SQL {op}")


class EncryptedText(TypeDecorator[str]):
    """A ``str`` stored as a Fernet token."""

    impl = Text
    cache_ok = True
    comparator_factory = _NoSqlComparator

    def process_bind_param(self, value: str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError(f"EncryptedText expects str, got {type(value).__name__}")
        return encrypt_str(value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> str | None:
        return None if value is None else decrypt_str(value)


class EncryptedJSON(TypeDecorator[Any]):
    """A JSON value stored as a Fernet token of its compact JSON encoding."""

    impl = Text
    cache_ok = True
    comparator_factory = _NoSqlComparator

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return encrypt_str(json.dumps(value, ensure_ascii=False, separators=(",", ":")))

    def process_result_value(self, value: str | None, dialect: Dialect) -> Any:
        return None if value is None else json.loads(decrypt_str(value))
