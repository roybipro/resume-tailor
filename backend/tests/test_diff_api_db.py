"""Tailor Review API (FR-9): diff, append-only decisions, and export of decided text."""

from datetime import UTC, datetime

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from alembic import command
from app.api import deps
from app.db.models import LOCAL_USER_ID, TailoredDecision
from app.db.models import TailoredResume as TailoredResumeRow
from app.db.session import engine
from app.llm.fake import FakeProvider
from app.parsing.extract import extract_text
from app.render import docx as docx_mod
from app.render.ats import extract_pdf_text, normalise
from app.render.typst import typst_available
from app.schemas.tailored import TailoredResume
from tests.conftest import BACKEND_DIR, FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")
SAFE_TEXT = "Delivered a rewritten, safe phrasing of the first achievement"
INVENTED = "Spearheaded a quantum blockchain rewrite for 900 enterprise customers"


class Stored:
    def __init__(
        self, tailored_id: str, safe_id: str, flagged_id: str, safe_orig: str, flag_orig: str
    ):
        self.id = tailored_id
        self.safe_id = safe_id
        self.flagged_id = flagged_id
        self.safe_orig = safe_orig
        self.flag_orig = flag_orig


@pytest.fixture
def api(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


@pytest.fixture
def stored(api: TestClient, db_session: Session, sample_profile_data: dict[str, object]) -> Stored:
    """A stored resume whose first bullet is rephrased (safe) and second flagged (invented)."""
    created = api.post("/profiles", json=sample_profile_data)
    assert created.status_code == 201
    job = api.post("/jobs/analyze", json={"jd_text": JD})
    body = api.post(
        "/tailor", json={"profile_id": created.json()["id"], "job_id": job.json()["job_id"]}
    ).json()
    original = db_session.get(TailoredResumeRow, body["tailored_id"])
    assert original is not None
    resume = TailoredResume.model_validate(original.data)
    bullets = [b for _, _, b in resume.iter_bullets()]
    assert len({b.source_bullet_id for b in bullets}) == len(bullets) >= 3
    safe, flagged = bullets[0], bullets[1]
    safe.text, safe.status, safe.flags = SAFE_TEXT, "rephrased", []
    flagged.text, flagged.status = INVENTED, "flagged"
    flagged.flags = ["rephrase: scope word 'Spearheaded' is not in the source"]
    row = TailoredResumeRow(
        user_id=LOCAL_USER_ID,
        job_id=original.job_id,
        profile_version_id=original.profile_version_id,
        data=TailoredResume.model_validate(resume.model_dump()).model_dump(mode="json"),
        report=original.report,
        created_at=datetime.now(UTC),
    )
    db_session.add(row)
    db_session.flush()
    return Stored(
        row.id,
        safe.source_bullet_id,
        flagged.source_bullet_id,
        safe.original_text,
        flagged.original_text,
    )


def _items(diff: dict[str, object]) -> dict[str, dict[str, object]]:
    return {
        b["bullet_id"]: b
        for s in diff["sections"]  # type: ignore[attr-defined]
        for e in s["entries"]
        for b in e["bullets"]
    }


def _decide(api: TestClient, tid: str, *pairs: tuple[str, str]) -> dict[str, object]:
    response = api.post(
        f"/tailored/{tid}/decisions",
        json={"decisions": [{"target_id": t, "decision": d} for t, d in pairs]},
    )
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


def _pdf_text(api: TestClient, tid: str) -> str:
    response = api.get(f"/tailored/{tid}/pdf")
    assert response.status_code == 200
    return normalise(extract_pdf_text(response.content)[0])


def test_diff_shape_and_defaults(api: TestClient, stored: Stored) -> None:
    response = api.get(f"/tailored/{stored.id}/diff")
    assert response.status_code == 200
    diff = response.json()
    items = _items(diff)
    safe, flagged = items[stored.safe_id], items[stored.flagged_id]
    assert safe["source_bullet_id"] == stored.safe_id
    assert safe["original_text"] == stored.safe_orig and safe["tailored_text"] == SAFE_TEXT
    assert safe["status"] == "rephrased" and safe["decision"] is None
    assert safe["effective_text"] == SAFE_TEXT
    ops = safe["ops"]
    assert "".join(o["text"] for o in ops if o["op"] != "insert") == stored.safe_orig  # type: ignore[attr-defined]
    assert "".join(o["text"] for o in ops if o["op"] != "delete") == SAFE_TEXT  # type: ignore[attr-defined]
    # Flagged text is shown in the diff but the effective (exported) text is the original.
    assert flagged["status"] == "flagged" and flagged["flags"]
    assert flagged["tailored_text"] == INVENTED and flagged["effective_text"] == stored.flag_orig
    counts = diff["counts"]
    assert counts["rephrased"] >= 1 and counts["flagged"] == 1
    assert counts["undecided"] == counts["rephrased"] + counts["flagged"]
    assert counts["accepted"] == counts["rejected"] == 0
    assert counts["bullets"] == sum(
        len(e["bullets"]) for s in diff["sections"] for e in s["entries"]
    )


def test_diff_unknown_tailored_is_404(api: TestClient) -> None:
    assert api.get("/tailored/nope/diff").status_code == 404
    body = {"decisions": [{"target_id": "x", "decision": "accept"}]}
    assert api.post("/tailored/nope/decisions", json=body).status_code == 404


def test_decisions_append_only_latest_wins(
    api: TestClient, db_session: Session, stored: Stored
) -> None:
    _decide(api, stored.id, (stored.safe_id, "reject"))
    _decide(api, stored.id, (stored.safe_id, "accept"))
    diff = _decide(api, stored.id, (stored.safe_id, "reject"), (stored.flagged_id, "accept"))
    items = _items(diff)
    assert items[stored.safe_id]["decision"] == "reject"
    assert items[stored.safe_id]["effective_text"] == stored.safe_orig
    assert items[stored.flagged_id]["decision"] == "accept"
    assert items[stored.flagged_id]["effective_text"] == INVENTED
    rows = db_session.scalars(
        select(TailoredDecision).where(TailoredDecision.tailored_resume_id == stored.id)
    ).all()
    assert [(r.target_id, r.decision) for r in rows] == [
        (stored.safe_id, "reject"),
        (stored.safe_id, "accept"),
        (stored.safe_id, "reject"),
        (stored.flagged_id, "accept"),
    ]
    assert api.get(f"/tailored/{stored.id}/diff").json() == diff
    counts = diff["counts"]  # type: ignore[index]
    assert counts["accepted"] == 1 and counts["rejected"] == 1  # type: ignore[index]
    assert counts["undecided"] == counts["rephrased"] + counts["flagged"] - 2  # type: ignore[index]


def test_stored_resume_is_never_modified(api: TestClient, stored: Stored) -> None:
    before = api.get(f"/tailored/{stored.id}").json()["resume"]
    _decide(api, stored.id, (stored.safe_id, "reject"), (stored.flagged_id, "accept"))
    assert api.get(f"/tailored/{stored.id}").json()["resume"] == before


@pytest.mark.parametrize(
    "targets",
    [["not-a-bullet"], ["summary-x"], ["VALID", "not-a-bullet"]],
)
def test_invalid_target_is_422_and_nothing_stored(
    api: TestClient, db_session: Session, stored: Stored, targets: list[str]
) -> None:
    decisions = [
        {"target_id": stored.safe_id if t == "VALID" else t, "decision": "reject"} for t in targets
    ]
    response = api.post(f"/tailored/{stored.id}/decisions", json={"decisions": decisions})
    assert response.status_code == 422
    assert db_session.scalar(select(func.count()).select_from(TailoredDecision)) == 0


@pytest.mark.parametrize(
    "body",
    [
        {"decisions": []},
        {"decisions": [{"target_id": "x", "decision": "edit"}]},
        {"decisions": [{"target_id": "x", "decision": "accept", "text": "free text"}]},
        {"decisions": [{"target_id": "", "decision": "accept"}]},
    ],
)
def test_malformed_body_is_422(api: TestClient, stored: Stored, body: dict[str, object]) -> None:
    assert api.post(f"/tailored/{stored.id}/decisions", json=body).status_code == 422


@pytest.mark.skipif(not typst_available(), reason="typst CLI not installed")
def test_pdf_reject_restores_original(api: TestClient, stored: Stored) -> None:
    assert normalise(SAFE_TEXT)[:40] in _pdf_text(api, stored.id)
    _decide(api, stored.id, (stored.safe_id, "reject"))
    shown = _pdf_text(api, stored.id)
    assert normalise(SAFE_TEXT)[:40] not in shown
    assert normalise(stored.safe_orig)[:40] in shown


@pytest.mark.skipif(not typst_available(), reason="typst CLI not installed")
def test_flagged_text_reaches_pdf_only_when_accepted(api: TestClient, stored: Stored) -> None:
    marker = normalise("quantum blockchain")
    assert marker not in _pdf_text(api, stored.id)
    _decide(api, stored.id, (stored.flagged_id, "reject"))
    assert marker not in _pdf_text(api, stored.id)
    _decide(api, stored.id, (stored.flagged_id, "accept"))
    shown = _pdf_text(api, stored.id)
    assert marker in shown and normalise(stored.flag_orig)[:40] not in shown
    _decide(api, stored.id, (stored.flagged_id, "reject"))
    assert marker not in _pdf_text(api, stored.id)


def test_delete_me_removes_decisions(api: TestClient, db_session: Session, stored: Stored) -> None:
    _decide(api, stored.id, (stored.safe_id, "reject"))
    assert db_session.scalar(select(func.count()).select_from(TailoredDecision)) == 1
    assert api.delete("/me").status_code == 204
    assert db_session.scalar(select(func.count()).select_from(TailoredDecision)) == 0


def test_profile_delete_cascades_decisions(
    api: TestClient, db_session: Session, stored: Stored
) -> None:
    _decide(api, stored.id, (stored.safe_id, "reject"))
    profile_id = api.get("/profiles").json()[0]["id"]
    assert api.delete(f"/profiles/{profile_id}").status_code == 204
    assert db_session.scalar(select(func.count()).select_from(TailoredDecision)) == 0


# --- migration ------------------------------------------------------------------------------


def _table_exists() -> bool:
    with engine.connect() as connection:
        return "tailored_decisions" in inspect(connection).get_table_names()


def test_migration_0004_up_and_down(migrated_db: None) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    assert _table_exists()
    try:
        command.downgrade(cfg, "0003_tailored_report")
        assert not _table_exists()
    finally:
        command.upgrade(cfg, "head")
    assert _table_exists()
    with engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert version == ScriptDirectory.from_config(cfg).get_current_head()


def _docx_text(api: TestClient, tid: str) -> str:
    response = api.get(f"/tailored/{tid}/docx")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    return normalise(extract_text(response.content, "r.docx", None).text)


def test_docx_uses_exportable_view(api: TestClient, stored: Stored) -> None:
    marker = normalise("quantum blockchain")
    shown = _docx_text(api, stored.id)
    assert normalise(SAFE_TEXT) in shown  # undecided rephrase is exported
    assert marker not in shown  # flagged text never leaks
    assert normalise(stored.flag_orig) in shown
    _decide(api, stored.id, (stored.safe_id, "reject"))
    shown = _docx_text(api, stored.id)
    assert normalise(SAFE_TEXT) not in shown
    assert normalise(stored.safe_orig) in shown
    _decide(api, stored.id, (stored.flagged_id, "accept"))
    assert marker in _docx_text(api, stored.id)


def test_docx_unknown_id_and_bad_paper(api: TestClient, stored: Stored) -> None:
    assert api.get("/tailored/nope/docx").status_code == 404
    assert api.get(f"/tailored/{stored.id}/docx?paper=legal").status_code == 422


def test_docx_render_error_is_422(
    api: TestClient, stored: Stored, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(docx_mod, "MAX_RESUME_CHARS", 50)
    response = api.get(f"/tailored/{stored.id}/docx")
    assert response.status_code == 422
    assert "too long" in response.json()["detail"]
