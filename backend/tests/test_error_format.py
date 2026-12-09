"""Every error response is ``{"detail": str, "code": str, "errors"?: list}``."""

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.errors import summarize_errors
from app.main import create_app
from tests.conftest import CLIENT_HEADERS


def _check(response: object, status: int, code: str) -> dict[str, object]:
    body = response.json()  # type: ignore[attr-defined]
    assert response.status_code == status  # type: ignore[attr-defined]
    assert isinstance(body["detail"], str) and body["detail"]
    assert body["code"] == code
    return body  # type: ignore[no-any-return]


def test_unknown_route_is_404(client: TestClient) -> None:
    _check(client.get("/nope"), 404, "not_found")


def test_wrong_method_is_405(client: TestClient) -> None:
    _check(client.put("/health"), 405, "method_not_allowed")


def test_request_validation_error_has_string_detail_and_errors_list(client: TestClient) -> None:
    client.app.dependency_overrides[deps.rate_limit_dep] = lambda: None  # type: ignore[attr-defined]
    body = _check(client.post("/jobs/analyze", json={}), 422, "validation_error")
    assert body["detail"].startswith("Invalid request: body.jd_text")  # type: ignore[attr-defined]
    errors = body["errors"]
    assert isinstance(errors, list) and errors[0]["loc"] == ["body", "jd_text"]
    assert set(errors[0]) == {"loc", "msg", "type"}  # no echoed input


def test_validation_errors_do_not_echo_input(client: TestClient) -> None:
    secret = "my-secret-resume-text"
    response = client.post("/verify", json={"claim": secret})
    assert response.status_code == 422
    assert secret not in response.text


@pytest.mark.db
def test_profile_validation_error_keeps_detail_a_string(db_client: TestClient) -> None:
    body = _check(
        db_client.post("/profiles", json={"basics": {"name": ""}, "experience": "x"}),
        422,
        "validation_error",
    )
    assert body["detail"].startswith("Invalid profile")  # type: ignore[attr-defined]
    assert isinstance(body["errors"], list) and body["errors"]


@pytest.mark.db
def test_profile_op_error_keeps_detail_a_string(
    db_client: TestClient, sample_profile_data: dict[str, object]
) -> None:
    pid = db_client.post("/profiles", json=sample_profile_data).json()["id"]
    response = db_client.post(
        f"/profiles/{pid}/ops",
        json={"ops": [{"op": "add_bullet", "entry_id": "nope", "bullet": {"text": "One"}}]},
    )
    body = _check(response, 422, "op_error")
    assert body["errors"][0]["loc"][:2] == ["body", "ops"]  # type: ignore[index]


def test_missing_client_header_is_403_with_code() -> None:
    with TestClient(create_app()) as bare:
        _check(bare.post("/me"), 403, "missing_client_header")


def test_unexpected_exception_is_a_generic_500() -> None:
    app = create_app()

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("leaky internal detail /etc/passwd")

    with TestClient(app, headers=CLIENT_HEADERS, raise_server_exceptions=False) as c:
        response = c.get("/boom")
    body = _check(response, 500, "internal_error")
    assert "leaky" not in str(body)


def test_render_error_is_coded(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api import render
    from app.render.typst import RenderError

    monkeypatch.setattr(render, "typst_available", lambda: True)

    def fail(*_a: object, **_k: object) -> bytes:
        raise RenderError("The resume could not be compiled to PDF.")

    monkeypatch.setattr(render, "render_pdf", fail)
    body = _check(
        client.post("/render/pdf", json={"basics": {"name": "A"}, "sections": []}),
        422,
        "render_failed",
    )
    assert "compiled" in body["detail"]  # type: ignore[operator]


def test_summarize_errors_truncates() -> None:
    errors = [{"loc": ["body", f"f{i}"], "msg": "bad", "type": "x"} for i in range(5)]
    text = summarize_errors(errors)
    assert text.count("bad") == 3 and text.endswith("(and 2 more)")
    assert summarize_errors([]) == "Invalid request."
