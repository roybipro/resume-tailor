import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from alembic import command
from app.db.session import engine, get_db
from app.main import create_app
from app.schemas.profile import MasterProfile

FIXTURES = Path(__file__).parent / "fixtures"


BACKEND_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def migrated_db() -> None:
    """Bring the configured database to the latest migration once per test session."""
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(cfg, "head")


@pytest.fixture
def db_session(migrated_db: None) -> Iterator[Session]:
    """A session whose work is rolled back after the test (commit() only releases a savepoint)."""
    connection = engine.connect()
    outer = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        autoflush=False,
        expire_on_commit=False,
    )
    try:
        yield session
    finally:
        session.close()
        outer.rollback()
        connection.close()


@pytest.fixture
def db_client(db_session: Session) -> Iterator[TestClient]:
    """TestClient whose ``get_db`` yields the rolled-back-per-test ``db_session``."""
    application = create_app()
    application.dependency_overrides[get_db] = lambda: db_session
    with TestClient(application) as test_client:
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
