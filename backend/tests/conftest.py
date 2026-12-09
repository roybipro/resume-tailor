import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://resume:resume@localhost:5434/resume_tailor_test"
TEST_DATABASE_URL = os.getenv("RT_TEST_DATABASE_URL") or DEFAULT_TEST_DATABASE_URL
# Point the app at the dedicated test database before any app module reads its settings, so the
# dev database is never touched by the test suite.
os.environ["RT_DATABASE_URL"] = TEST_DATABASE_URL
# The Starlette TestClient sends Host: testserver.
os.environ["RT_ALLOWED_HOSTS"] = '["localhost", "127.0.0.1", "[::1]", "testserver"]'

from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alembic import command  # noqa: E402
from app.db.session import engine, get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas.profile import MasterProfile  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
CLIENT_HEADERS = {"X-RT-Client": "test"}


BACKEND_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(), headers=CLIENT_HEADERS) as test_client:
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
    with TestClient(application, headers=CLIENT_HEADERS) as test_client:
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


def _ensure_test_database() -> None:
    """Create the test database if missing (via the ``postgres`` maintenance database)."""
    url = make_url(TEST_DATABASE_URL)
    admin = create_engine(
        url.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 3},
    )
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database}
            ).scalar()
            if not exists:
                name = (url.database or "").replace('"', '""')
                conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        admin.dispose()


def _db_reachable() -> bool:
    try:
        _ensure_test_database()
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
    monkeypatch.setenv("RT_FERNET_OLD_KEYS", "")
    monkeypatch.setenv("RT_REQUIRE_FERNET_KEY", "false")
    monkeypatch.setenv("RT_FERNET_KEY_FILE", str(tmp_path / "config" / "fernet.key"))
    # The first-key guard asks the database whether encrypted data exists; keep unit tests
    # independent of whatever a shared test database holds (key-guard tests opt back in).
    monkeypatch.setattr("app.core.crypto._db_has_encrypted_data", lambda: False)
    get_settings.cache_clear()
    yield storage
    get_settings.cache_clear()
