from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.main import create_app
from tests.conftest import CLIENT_HEADERS


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["version"]


def test_health_db_down() -> None:
    class _Broken:
        def execute(self, *_a: object, **_k: object) -> None:
            raise RuntimeError("db down")

    application = create_app()
    application.dependency_overrides[get_db] = lambda: _Broken()
    with TestClient(application, headers=CLIENT_HEADERS) as c:
        response = c.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error"
    assert body["db"] == "error"


def test_health_uses_session(db_client: TestClient, db_session: Session) -> None:
    assert db_client.get("/health").json()["db"] == "ok"
