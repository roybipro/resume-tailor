from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Profile, ProfileVersion, Upload
from app.parsing import storage
from app.schemas.profile import MasterProfile
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db


def _create(client: TestClient, data: dict[str, Any], **extra: Any) -> dict[str, Any]:
    response = client.post("/profiles", json={**data, **extra})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def _ops(client: TestClient, pid: str, ops: list[dict[str, Any]]) -> Any:
    return client.post(f"/profiles/{pid}/ops", json={"ops": ops})


def test_create_returns_version_one(
    db_client: TestClient, sample_profile_data: dict[str, Any]
) -> None:
    body = _create(db_client, sample_profile_data, name="My profile")
    assert body["name"] == "My profile"
    assert body["current_version"]["version_number"] == 1
    assert MasterProfile.model_validate(body["current_version"]["data"]).missing_ids() == []
    got = db_client.get(f"/profiles/{body['id']}")
    assert got.status_code == 200 and got.json()["id"] == body["id"]
    listed = db_client.get("/profiles").json()
    assert [(p["id"], p["current_version_number"]) for p in listed] == [(body["id"], 1)]


def test_create_validation_error_is_422(db_client: TestClient) -> None:
    assert db_client.post("/profiles", json={"bogus": 1}).status_code == 422
    assert db_client.post("/profiles", json={"profile": {"nope": 1}}).status_code == 422


def test_put_edit_bullet_keeps_id_and_old_version(
    db_client: TestClient, sample_profile_data: dict[str, Any]
) -> None:
    body = _create(db_client, sample_profile_data)
    pid = body["id"]
    data = body["current_version"]["data"]
    bullet_id = data["experience"][0]["bullets"][0]["id"]
    original_text = data["experience"][0]["bullets"][0]["text"]
    data["experience"][0]["bullets"][0]["text"] = "Edited text"
    put = db_client.put(f"/profiles/{pid}", json=data, params={"note": "edit"})
    assert put.status_code == 200
    assert put.json()["current_version"]["version_number"] == 2
    assert put.json()["current_version"]["data"]["experience"][0]["bullets"][0]["id"] == bullet_id
    v1 = db_client.get(f"/profiles/{pid}/versions/1").json()
    assert v1["data"]["experience"][0]["bullets"][0]["text"] == original_text
    versions = db_client.get(f"/profiles/{pid}/versions").json()
    assert [v["version_number"] for v in versions] == [2, 1]
    assert versions[0]["note"] == "edit"


def test_ops_add_bullet_new_unique_id(
    db_client: TestClient, sample_profile_data: dict[str, Any]
) -> None:
    body = _create(db_client, sample_profile_data)
    pid = body["id"]
    entry_id = body["current_version"]["data"]["experience"][0]["id"]
    before = {b["id"] for e in body["current_version"]["data"]["experience"] for b in e["bullets"]}
    ops = [
        {"op": "add_bullet", "entry_id": entry_id, "bullet": {"text": "One"}},
        {"op": "add_bullet", "entry_id": entry_id, "bullet": {"text": "Two"}, "index": 0},
    ]
    response = _ops(db_client, pid, ops)
    assert response.status_code == 200
    out = response.json()["current_version"]
    assert out["version_number"] == 2
    bullets = out["data"]["experience"][0]["bullets"]
    new_ids = [b["id"] for b in bullets if b["id"] not in before]
    assert len(new_ids) == 2 and len(set(new_ids)) == 2
    assert bullets[0]["text"] == "Two"


def test_ops_reorder_persists(db_client: TestClient, sample_profile_data: dict[str, Any]) -> None:
    body = _create(db_client, sample_profile_data)
    pid = body["id"]
    data = body["current_version"]["data"]
    entry_ids = [e["id"] for e in data["experience"]]
    bullet_ids = [b["id"] for b in data["experience"][0]["bullets"]]
    assert len(entry_ids) >= 2 and len(bullet_ids) >= 2
    response = _ops(
        db_client,
        pid,
        [
            {"op": "move_entry", "entry_id": entry_ids[0], "to_index": 1},
            {"op": "move_bullet", "bullet_id": bullet_ids[0], "to_index": len(bullet_ids) - 1},
        ],
    )
    assert response.status_code == 200
    got = db_client.get(f"/profiles/{pid}").json()["current_version"]["data"]
    assert got["experience"][1]["id"] == entry_ids[0]
    assert [b["id"] for b in got["experience"][1]["bullets"]] == bullet_ids[1:] + bullet_ids[:1]


def test_ops_entry_crud(db_client: TestClient, sample_profile_data: dict[str, Any]) -> None:
    body = _create(db_client, sample_profile_data)
    pid = body["id"]
    n_before = len(body["current_version"]["data"]["projects"])
    added = _ops(
        db_client,
        pid,
        [
            {
                "op": "add_entry",
                "section": "projects",
                "entry": {"name": "New", "bullets": [{"text": "did a thing"}]},
                "index": 0,
            }
        ],
    ).json()["current_version"]["data"]["projects"]
    assert len(added) == n_before + 1
    new_id = added[0]["id"]
    assert new_id and added[0]["bullets"][0]["id"]
    updated = _ops(
        db_client,
        pid,
        [{"op": "update_entry", "entry_id": new_id, "fields": {"name": "Renamed"}}],
    ).json()["current_version"]["data"]["projects"]
    assert updated[0]["name"] == "Renamed" and updated[0]["bullets"][0]["text"] == "did a thing"
    deleted = _ops(db_client, pid, [{"op": "delete_entry", "entry_id": new_id}]).json()
    assert all(p["id"] != new_id for p in deleted["current_version"]["data"]["projects"])
    assert deleted["current_version"]["version_number"] == 4


def test_ops_batch_is_atomic(db_client: TestClient, sample_profile_data: dict[str, Any]) -> None:
    body = _create(db_client, sample_profile_data)
    pid = body["id"]
    bullet_id = body["current_version"]["data"]["experience"][0]["bullets"][0]["id"]
    bad_batches: list[list[dict[str, Any]]] = [
        [
            {"op": "update_bullet", "bullet_id": bullet_id, "fields": {"text": "ok"}},
            {"op": "delete_bullet", "bullet_id": "does-not-exist"},
        ],
        [
            {"op": "update_bullet", "bullet_id": bullet_id, "fields": {"text": ""}},
        ],
        [
            {"op": "update_bullet", "bullet_id": bullet_id, "fields": {"id": "other"}},
        ],
        [
            {
                "op": "move_entry",
                "entry_id": body["current_version"]["data"]["experience"][0]["id"],
                "to_index": 99,
            }
        ],
        [{"op": "frobnicate"}],
    ]
    for ops in bad_batches:
        assert _ops(db_client, pid, ops).status_code == 422, ops
    versions = db_client.get(f"/profiles/{pid}/versions").json()
    assert [v["version_number"] for v in versions] == [1]
    current = db_client.get(f"/profiles/{pid}").json()["current_version"]["data"]
    assert current["experience"][0]["bullets"][0]["text"] != "ok"


def test_not_found(db_client: TestClient, sample_profile_data: dict[str, Any]) -> None:
    pid = _create(db_client, sample_profile_data)["id"]
    assert db_client.get("/profiles/nope").status_code == 404
    assert db_client.put("/profiles/nope", json=sample_profile_data).status_code == 404
    assert _ops(db_client, "nope", [{"op": "delete_entry", "entry_id": "x"}]).status_code == 404
    assert db_client.get(f"/profiles/{pid}/versions/9").status_code == 404
    assert db_client.get("/profiles/nope/versions").status_code == 404
    assert db_client.delete("/profiles/nope").status_code == 404
    assert db_client.get(f"/profiles/{pid}/versions/abc").status_code == 422


def test_delete_profile(db_client: TestClient, sample_profile_data: dict[str, Any]) -> None:
    pid = _create(db_client, sample_profile_data)["id"]
    assert db_client.delete(f"/profiles/{pid}").status_code == 204
    assert db_client.get(f"/profiles/{pid}").status_code == 404
    assert db_client.get("/profiles").json() == []


def test_delete_profile_removes_linked_upload_row_and_file(
    db_client: TestClient, db_session: Session
) -> None:
    pdf = (FIXTURES / "resume_sample.pdf").read_bytes()
    parsed = db_client.post(
        "/profiles/parse", files={"file": ("r.pdf", pdf, "application/pdf")}
    ).json()
    created = db_client.post(
        "/profiles", json={"upload_id": parsed["upload_id"], "profile": parsed["profile"]}
    )
    assert created.status_code == 201
    assert db_session.scalar(select(func.count()).select_from(Upload)) == 1
    assert storage.upload_size(parsed["upload_id"]) > 0
    assert db_client.delete(f"/profiles/{created.json()['id']}").status_code == 204
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(Upload)) == 0
    with pytest.raises(storage.UploadNotFoundError):
        storage.upload_size(parsed["upload_id"])


def test_delete_me_wipes_rows_and_uploads(
    db_client: TestClient, db_session: Session, sample_profile_data: dict[str, Any]
) -> None:
    pdf = (FIXTURES / "resume_sample.pdf").read_bytes()
    parsed = db_client.post(
        "/profiles/parse", files={"file": ("r.pdf", pdf, "application/pdf")}
    ).json()
    created = db_client.post(
        "/profiles", json={"upload_id": parsed["upload_id"], "profile": parsed["profile"]}
    )
    assert created.status_code == 201
    _create(db_client, sample_profile_data)
    assert db_session.scalar(select(func.count()).select_from(Upload)) == 1
    stray = storage.save_upload(b"no Upload row")  # e.g. a parse that was never committed
    assert db_client.delete("/me").status_code == 204
    assert storage.load_upload(stray) == b"no Upload row"
    for model in (Profile, ProfileVersion, Upload):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0
    with pytest.raises(storage.UploadNotFoundError):
        storage.load_upload(parsed["upload_id"])
    assert db_client.get("/profiles").json() == []


def test_create_from_parse_result_end_to_end(db_client: TestClient, db_session: Session) -> None:
    pdf = (FIXTURES / "resume_sample.pdf").read_bytes()
    parse = db_client.post("/profiles/parse", files={"file": ("r.pdf", pdf, "application/pdf")})
    assert parse.status_code == 200
    parsed = parse.json()
    response = db_client.post(
        "/profiles",
        json={
            "upload_id": parsed["upload_id"],
            "profile": parsed["profile"],
            "filename": "r.pdf",
            "content_type": "application/pdf",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "Alex Rivera"
    assert body["current_version"]["version_number"] == 1
    assert body["current_version"]["data"] == parsed["profile"]
    upload = db_session.get(Upload, parsed["upload_id"])
    assert (
        upload is not None
        and upload.size == storage.upload_size(parsed["upload_id"])
        and upload.filename == "r.pdf"
    )
    unknown = db_client.post(
        "/profiles", json={"upload_id": "f" * 32, "profile": parsed["profile"]}
    )
    assert unknown.status_code == 404
