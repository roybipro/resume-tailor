"""Free-text bullet edits on a tailored resume: endpoint, verifier warnings, edit count, exports."""

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from alembic import command
from app.api import jobs
from app.db.models import TailoredEdit
from app.db.session import engine
from app.eval import metrics
from app.llm.fake import FakeProvider
from app.parsing.extract import extract_text
from app.render.ats import extract_pdf_text, normalise
from app.render.typst import typst_available
from tests.conftest import BACKEND_DIR, FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")
UNGROUNDED = "Led a Terraform migration for 900 enterprise customers"


class Stored:
    def __init__(self, tailored_id: str, bullet_id: str, generated: str, original: str) -> None:
        self.id = tailored_id
        self.bullet_id = bullet_id
        self.generated = generated
        self.original = original


@pytest.fixture
def api(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[jobs.provider_dep] = FakeProvider
    overrides[jobs.rate_limit_dep] = lambda: None
    return db_client


@pytest.fixture
def stored(api: TestClient, sample_profile_data: dict[str, object]) -> Stored:
    created = api.post("/profiles", json=sample_profile_data)
    assert created.status_code == 201
    job = api.post("/jobs/analyze", json={"jd_text": JD})
    body = api.post(
        "/tailor", json={"profile_id": created.json()["id"], "job_id": job.json()["job_id"]}
    ).json()
    bullet = next(b for s in body["resume"]["sections"] for e in s["entries"] for b in e["bullets"])
    return Stored(
        body["tailored_id"], bullet["source_bullet_id"], bullet["text"], bullet["original_text"]
    )


def _items(diff: dict[str, object]) -> dict[str, dict[str, object]]:
    return {
        b["bullet_id"]: b
        for s in diff["sections"]  # type: ignore[attr-defined]
        for e in s["entries"]
        for b in e["bullets"]
    }


def _edit(api: TestClient, st: Stored, new_text: str, bullet_id: str | None = None) -> dict:  # type: ignore[type-arg]
    response = api.put(
        f"/tailored/{st.id}/bullets/{bullet_id or st.bullet_id}/edit", json={"text": new_text}
    )
    assert response.status_code == 200, response.text
    body: dict = response.json()  # type: ignore[type-arg]
    return body


def _grounded(st: Stored) -> str:
    """The original bullet with an added harmless lead-in: same numbers and skills."""
    return f"Successfully {st.original[0].lower()}{st.original[1:]}"


def test_grounded_edit_is_stored_shown_and_counted(
    api: TestClient, db_session: Session, stored: Stored
) -> None:
    grounded = _grounded(stored)
    diff = _edit(api, stored, f"  {grounded}\n ")
    item = _items(diff)[stored.bullet_id]
    assert item["edited"] is True
    assert item["edited_text"] == grounded  # whitespace normalized
    assert item["edit_warnings"] == []
    assert item["effective_text"] == grounded
    assert item["tailored_text"] == stored.generated  # the generated text is kept
    ops = item["ops"]
    assert "".join(o["text"] for o in ops if o["op"] != "delete") == grounded  # type: ignore[attr-defined]
    assert diff["edit_count"] == 1
    assert diff["counts"]["edited"] == 1 and diff["counts"]["edit_warnings"] == 0
    row = db_session.scalars(select(TailoredEdit)).one()
    assert row.text == grounded and row.warnings == [] and row.verdict is not None
    assert api.get(f"/tailored/{stored.id}/diff").json() == diff


def test_ungrounded_edit_is_kept_with_warnings(api: TestClient, stored: Stored) -> None:
    diff = _edit(api, stored, UNGROUNDED)
    item = _items(diff)[stored.bullet_id]
    warnings = item["edit_warnings"]
    assert item["edited_text"] == UNGROUNDED
    assert item["effective_text"] == UNGROUNDED  # never silently reverted
    assert any(w.startswith("numbers:") and "900" in w for w in warnings)  # type: ignore[attr-defined]
    assert any(w.startswith("skills:") and "Terraform" in w for w in warnings)  # type: ignore[attr-defined]
    assert diff["counts"]["edit_warnings"] == 1


def test_edit_count_and_revert(api: TestClient, db_session: Session, stored: Stored) -> None:
    _edit(api, stored, UNGROUNDED)
    assert _edit(api, stored, UNGROUNDED)["edit_count"] == 1  # same text again: no-op
    _edit(api, stored, _grounded(stored))
    response = api.delete(f"/tailored/{stored.id}/bullets/{stored.bullet_id}/edit")
    assert response.status_code == 200
    diff = response.json()
    item = _items(diff)[stored.bullet_id]
    assert item["edited"] is False and item["edited_text"] is None
    assert item["edit_warnings"] == []
    assert item["tailored_text"] == stored.generated
    assert diff["edit_count"] == 2  # reverts are not edits; history is kept
    assert diff["counts"]["edited"] == 0
    rows = db_session.scalars(select(TailoredEdit).order_by(TailoredEdit.id)).all()
    assert [r.text for r in rows] == [UNGROUNDED, _grounded(stored), None]
    # Reverting again is a no-op; saving the generated text also clears an edit.
    api.delete(f"/tailored/{stored.id}/bullets/{stored.bullet_id}/edit")
    _edit(api, stored, UNGROUNDED)
    diff = _edit(api, stored, stored.generated)
    assert _items(diff)[stored.bullet_id]["edited"] is False
    assert diff["edit_count"] == 3
    assert db_session.scalar(select(func.count()).select_from(TailoredEdit)) == 5


def test_stored_resume_is_never_modified(api: TestClient, stored: Stored) -> None:
    before = api.get(f"/tailored/{stored.id}").json()["resume"]
    _edit(api, stored, UNGROUNDED)
    assert api.get(f"/tailored/{stored.id}").json()["resume"] == before


def test_edit_overrides_a_reject_decision(api: TestClient, stored: Stored) -> None:
    api.post(
        f"/tailored/{stored.id}/decisions",
        json={"decisions": [{"target_id": stored.bullet_id, "decision": "reject"}]},
    )
    diff = _edit(api, stored, UNGROUNDED)
    assert _items(diff)[stored.bullet_id]["effective_text"] == UNGROUNDED
    # Edited bullets are not counted as decided or undecided.
    counts = diff["counts"]
    assert counts["rejected"] == 0


def test_errors(api: TestClient, db_session: Session, stored: Stored) -> None:
    url = f"/tailored/{stored.id}/bullets/{stored.bullet_id}/edit"
    assert api.put("/tailored/nope/bullets/x/edit", json={"text": "a"}).status_code == 404
    assert (
        api.put(f"/tailored/{stored.id}/bullets/nope/edit", json={"text": "a"}).status_code == 404
    )
    assert (
        api.put(f"/tailored/{stored.id}/bullets/summary/edit", json={"text": "a"}).status_code
        == 404
    )
    assert api.delete(f"/tailored/{stored.id}/bullets/nope/edit").status_code == 404
    assert api.delete("/tailored/nope/bullets/x/edit").status_code == 404
    for body in (
        {"text": ""},
        {"text": "   \n  "},
        {"text": "x" * 1001},
        {},
        {"text": "a", "x": 1},
    ):
        assert api.put(url, json=body).status_code == 422, body
    assert db_session.scalar(select(func.count()).select_from(TailoredEdit)) == 0


def _docx_text(api: TestClient, tid: str) -> str:
    response = api.get(f"/tailored/{tid}/docx")
    assert response.status_code == 200
    return normalise(extract_text(response.content, "r.docx", None).text)


def test_docx_uses_edited_text(api: TestClient, stored: Stored) -> None:
    marker = normalise("Terraform migration for 900 enterprise customers")
    assert marker not in _docx_text(api, stored.id)
    _edit(api, stored, UNGROUNDED)
    assert marker in _docx_text(api, stored.id)
    api.delete(f"/tailored/{stored.id}/bullets/{stored.bullet_id}/edit")
    assert marker not in _docx_text(api, stored.id)


@pytest.mark.skipif(not typst_available(), reason="typst CLI not installed")
def test_pdf_uses_edited_text(api: TestClient, stored: Stored) -> None:
    _edit(api, stored, UNGROUNDED)
    response = api.get(f"/tailored/{stored.id}/pdf")
    assert response.status_code == 200
    shown = normalise(extract_pdf_text(response.content)[0])
    assert normalise("Terraform migration for 900 enterprise customers") in shown


def test_tracked_in_app_counts_edits(api: TestClient, db_session: Session, stored: Stored) -> None:
    _edit(api, stored, UNGROUNDED)
    _edit(api, stored, _grounded(stored))
    tracked = metrics.tracked_in_app(db_session)
    assert tracked["edits"] == 2
    assert tracked["edits_per_resume"] == 2 / tracked["tailored_resumes"]


def test_delete_me_and_profile_delete_remove_edits(
    api: TestClient, db_session: Session, stored: Stored
) -> None:
    _edit(api, stored, UNGROUNDED)
    profile_id = api.get("/profiles").json()[0]["id"]
    assert api.delete(f"/profiles/{profile_id}").status_code == 204
    assert db_session.scalar(select(func.count()).select_from(TailoredEdit)) == 0


def test_delete_me_removes_edits(api: TestClient, db_session: Session, stored: Stored) -> None:
    _edit(api, stored, UNGROUNDED)
    assert api.delete("/me").status_code == 204
    assert db_session.scalar(select(func.count()).select_from(TailoredEdit)) == 0


# --- migration ------------------------------------------------------------------------------


def _table_exists() -> bool:
    with engine.connect() as connection:
        return "tailored_edits" in inspect(connection).get_table_names()


def test_migration_0007_up_and_down(migrated_db: None) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    assert _table_exists()
    try:
        command.downgrade(cfg, "0006_jd_drafts")
        assert not _table_exists()
    finally:
        command.upgrade(cfg, "head")
    assert _table_exists()
    with engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert version == ScriptDirectory.from_config(cfg).get_current_head()
