import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import engine
from app.main import create_app
from app.schemas.profile import MasterProfile

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture
def sample_profile_data() -> dict[str, Any]:
    """Raw JSON of the synthetic "Alex Rivera" profile (fresh copy per test)."""
    data: dict[str, Any] = json.loads((FIXTURES / "profile_sample.json").read_text("utf-8"))
    return data


@pytest.fixture
def sample_profile(sample_profile_data: dict[str, Any]) -> MasterProfile:
    """Validated synthetic master profile, reused across milestones."""
    return MasterProfile.model_validate(sample_profile_data)


def _db_reachable() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return False
    return True


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    db_items = [item for item in items if item.get_closest_marker("db")]
    if not db_items or _db_reachable():
        return
    if os.getenv("CI"):
        pytest.exit("Postgres is required in CI but is not reachable", returncode=1)
    skip = pytest.mark.skip(reason="Postgres database is not reachable")
    for item in db_items:
        item.add_marker(skip)


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point upload storage at a per-test temp dir (and a generated key); never touch the repo."""
    from app.core.config import get_settings

    storage = tmp_path / "storage"
    monkeypatch.setenv("RT_STORAGE_DIR", str(storage))
    monkeypatch.setenv("RT_FERNET_KEY", "")
    get_settings.cache_clear()
    yield storage
    get_settings.cache_clear()
