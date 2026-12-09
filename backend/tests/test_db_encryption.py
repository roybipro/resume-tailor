"""Sensitive DB columns are Fernet-encrypted at rest (``app.db.types``, migration 0010)."""

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api import deps
from app.core import crypto
from app.core.config import get_settings
from app.db.encrypted_data import has_encrypted_values
from app.db.models import Application, Job, ProfileVersion, TailoredEdit
from app.llm.fake import FakeProvider
from app.main import create_app
from tests.conftest import BACKEND_DIR, FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")
NOTE = "Recruiter Dana said call back Tuesday at 555-0199"
FILENAME = "Alex_Rivera_Resume.pdf"
EDIT_TEXT = "Shipped the Springfield pricing model with a 17% lift in Rivera's pilot"


def _set(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    for name, value in env.items():
        monkeypatch.setenv(f"RT_{name}", value)
    get_settings.cache_clear()


def _rotate_module() -> Any:
    path = BACKEND_DIR / "scripts" / "rotate_fernet_key.py"
    spec = importlib.util.spec_from_file_location("rotate_fernet_key", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["rotate_fernet_key"] = module
    spec.loader.exec_module(module)
    return module


def _migration_module() -> Any:
    path = BACKEND_DIR / "alembic" / "versions" / "0010_encrypt_columns.py"
    spec = importlib.util.spec_from_file_location("m0009", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def api(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


def _populate(api: TestClient, profile: dict[str, Any]) -> dict[str, str]:
    """Write one row into every encrypted column through the API."""
    pdf = (FIXTURES / "resume_sample.pdf").read_bytes()
    parsed = api.post("/profiles/parse", files={"file": (FILENAME, pdf, "application/pdf")})
    assert parsed.status_code == 200, parsed.text
    created = api.post(
        "/profiles",
        json={"profile": profile, "upload_id": parsed.json()["upload_id"], "filename": FILENAME},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    replaced = api.put(f"/profiles/{pid}", params={"note": "moved to Springfield"}, json=profile)
    assert replaced.status_code == 200, replaced.text
    job = api.post("/jobs/analyze", json={"jd_text": JD})
    assert job.status_code == 200, job.text
    tailored = api.post("/tailor", json={"profile_id": pid, "job_id": job.json()["job_id"]})
    assert tailored.status_code == 200, tailored.text
    tid = tailored.json()["tailored_id"]
    bullet = next(
        b for s in tailored.json()["resume"]["sections"] for e in s["entries"] for b in e["bullets"]
    )
    edited = api.put(
        f"/tailored/{tid}/bullets/{bullet['source_bullet_id']}/edit", json={"text": EDIT_TEXT}
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["edit_count"] == 1
    reverted = api.put(
        f"/tailored/{tid}/bullets/{bullet['source_bullet_id']}/edit",
        json={"text": bullet["text"]},
    )
    assert reverted.status_code == 200, reverted.text  # appends a revert row: text stays NULL
    again = api.put(
        f"/tailored/{tid}/bullets/{bullet['source_bullet_id']}/edit", json={"text": EDIT_TEXT}
    )
    assert again.status_code == 200, again.text
    letter = api.post(f"/tailored/{tid}/cover-letter")
    assert letter.status_code == 200, letter.text
    app_row = api.post("/applications", json={"tailored_resume_id": tid, "notes": NOTE})
    assert app_row.status_code == 201, app_row.text
    draft = api.post("/jobs/drafts", json={"jd_text": JD, "title": "ML Intern"})
    assert draft.status_code == 200, draft.text
    return {"profile_id": pid, "job_id": job.json()["job_id"], "tailored_id": tid}


def _raw_values(db: Session) -> dict[str, list[str | None]]:
    script = _rotate_module()
    out: dict[str, list[str | None]] = {}
    for table, cols in script.encrypted_columns().items():
        for col in cols:
            out[f"{table}.{col}"] = list(db.execute(text(f"SELECT {col} FROM {table}")).scalars())
    return out


def test_encrypted_columns_match_migration() -> None:
    script = _rotate_module()
    migration = _migration_module()
    expected = {t: sorted(c.name for c in cols) for t, cols in migration.COLUMNS.items()}
    assert {t: sorted(c) for t, c in script.encrypted_columns().items()} == expected


def test_api_round_trip_and_no_plaintext_at_rest(
    api: TestClient, db_session: Session, sample_profile_data: dict[str, Any]
) -> None:
    ids = _populate(api, sample_profile_data)

    # Round trip through the API: the decrypted values come back unchanged.
    got = api.get(f"/profiles/{ids['profile_id']}").json()
    assert got["current_version"]["data"]["basics"]["email"] == "alex.rivera@example.com"
    assert got["name"] == "Alex Rivera"
    assert got["current_version"]["note"] == "moved to Springfield"
    application = api.get("/applications").json()[0]
    assert application["notes"] == NOTE
    assert api.get(f"/tailored/{ids['tailored_id']}").status_code == 200
    job = db_session.get(Job, ids["job_id"])
    assert job is not None and job.jd_text == JD.strip() and job.analysis
    edits = db_session.scalars(select(TailoredEdit).order_by(TailoredEdit.id)).all()
    assert [e.text for e in edits] == [EDIT_TEXT, None, EDIT_TEXT]
    # A revert row stays SQL NULL (not an encrypted empty value); edit rows are tokens.
    raw_edits = db_session.execute(text("SELECT text FROM tailored_edits ORDER BY id")).scalars()
    raw_list = list(raw_edits)
    assert raw_list[1] is None and all(isinstance(v, str) for v in (raw_list[0], raw_list[2]))
    assert "pricing model" not in " ".join(v for v in raw_list if v)

    # Raw SQL sees only Fernet tokens: no email, name, note or JD text.
    raw = _raw_values(db_session)
    key = crypto.get_fernets()[0]
    secrets = [
        "alex.rivera@example.com",
        "Alex Rivera",
        NOTE,
        "Springfield",
        JD[:40],
        "Rivera",
        EDIT_TEXT,
        "pricing model",
    ]
    for column, values in raw.items():
        present = [v for v in values if v is not None]
        assert present, f"{column} was not populated by the test"
        for value in present:
            assert not any(s in value for s in secrets), column
            key.decrypt(value.encode("ascii"))  # a valid token for the configured key
    dump = json.dumps(raw)
    assert "alex.rivera" not in dump and "Rivera" not in dump


def test_wrong_key_is_a_clear_error(
    api: TestClient,
    db_session: Session,
    sample_profile_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = _populate(api, sample_profile_data)
    db_session.expire_all()
    _set(monkeypatch, FERNET_KEY=Fernet.generate_key().decode())
    with pytest.raises(crypto.ColumnDecryptError, match="does not match"):
        db_session.scalars(select(ProfileVersion)).first()
    db_session.rollback()

    application = api.app
    bad = TestClient(application, raise_server_exceptions=False, headers={"X-RT-Client": "t"})
    response = bad.get(f"/profiles/{ids['profile_id']}")
    assert response.status_code == 500
    assert "could not be decrypted" in response.json()["detail"]
    assert "RT_FERNET_KEY" in response.json()["detail"]

    # DELETE /me never needs to decrypt, so it still works with the wrong key.
    assert bad.delete("/me").status_code == 204
    assert bad.get("/profiles").json() == []


def test_missing_key_file_with_encrypted_db_values_is_refused_real_db(
    api: TestClient,
    db_session: Session,
    sample_profile_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    isolated_storage: Path,
) -> None:
    ids = _populate(api, sample_profile_data)
    for upload in (isolated_storage / "uploads").glob("*.bin"):
        upload.unlink()  # only the database holds encrypted data now
    # The test's rows are uncommitted, so run the real check on its connection.
    monkeypatch.setattr(
        crypto, "_db_has_encrypted_data", lambda: has_encrypted_values(db_session.connection())
    )
    (isolated_storage.parent / "config" / "fernet.key").unlink()
    with pytest.raises(crypto.FernetConfigError, match="encrypted data exists"):
        crypto.get_fernets()
    assert ids["profile_id"]


def test_none_stays_sql_null_and_sql_comparisons_are_refused(db_session: Session) -> None:
    with pytest.raises(NotImplementedError, match="encrypted column"):
        select(Job).where(Job.jd_text == "x")
    with pytest.raises(NotImplementedError):
        select(Application).where(Application.notes.like("%Dana%"))
    select(Job).where(Job.analysis.is_not(None))  # allowed


def test_rotation_reencrypts_columns(
    api: TestClient,
    db_session: Session,
    sample_profile_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    _set(monkeypatch, FERNET_KEY=old)
    ids = _populate(api, sample_profile_data)
    db_session.flush()
    _set(monkeypatch, FERNET_KEY=new, FERNET_OLD_KEYS=old)
    script = _rotate_module()
    conn = db_session.connection()
    tables = script.encrypted_columns()

    before = _raw_values(db_session)
    dry = script.ColumnRotationReport()
    for table, cols in tables.items():
        script.rotate_table(conn, table, cols, dry, dry_run=True)
    assert dry.rotated > 0 and dry.already_current == 0 and dry.failed == 0
    assert _raw_values(db_session) == before  # dry run changes nothing

    report = script.ColumnRotationReport()
    for table, cols in tables.items():
        script.rotate_table(conn, table, cols, report)
    assert (report.rotated, report.already_current, report.failed) == (dry.rotated, 0, 0)
    assert "profile_versions.data" in report.per_column

    # Everything now opens with the new key alone; immutability triggers are back on.
    for values in _raw_values(db_session).values():
        for value in values:
            if value is not None:
                Fernet(new.encode()).decrypt(value.encode("ascii"))
    _set(monkeypatch, FERNET_OLD_KEYS="")
    db_session.expire_all()
    current = api.get(f"/profiles/{ids['profile_id']}").json()["current_version"]
    assert current["data"]["basics"]["name"] == "Alex Rivera"
    triggers = conn.execute(
        text("SELECT tgenabled FROM pg_trigger WHERE tgname LIKE '%\\_immutable'")
    ).scalars()
    assert set(triggers) == {"O"}

    again = script.ColumnRotationReport()
    for table, cols in tables.items():
        script.rotate_table(conn, table, cols, again)
    assert (again.rotated, again.already_current, again.failed) == (0, report.rotated, 0)

    # A value no configured key opens is reported, not changed.
    _set(monkeypatch, FERNET_KEY=Fernet.generate_key().decode())
    failing = script.ColumnRotationReport()
    for table, cols in tables.items():
        script.rotate_table(conn, table, cols, failing)
    assert failing.failed == report.rotated and failing.rotated == 0


def test_rotation_refuses_to_overwrite_a_concurrently_changed_row(
    api: TestClient,
    db_session: Session,
    sample_profile_data: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    _set(monkeypatch, FERNET_KEY=old)
    _populate(api, sample_profile_data)
    db_session.flush()
    _set(monkeypatch, FERNET_KEY=new, FERNET_OLD_KEYS=old)
    script = _rotate_module()
    conn = db_session.connection()
    real = script._rotate_token

    def racing(token: str, *args: Any) -> str | None:
        result = real(token, *args)
        # Simulates a writer that changes the row after it was read (same tx, so no lock wait).
        conn.execute(text("UPDATE applications SET notes = notes"))
        conn.execute(text("UPDATE applications SET notes = 'changed'"))
        return result

    monkeypatch.setattr(script, "_rotate_token", racing)
    with pytest.raises(RuntimeError, match="changed during rotation"):
        script.rotate_table(conn, "applications", ["notes"], script.ColumnRotationReport())


def test_rotation_script_main_covers_db(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], migrated_db: None
) -> None:
    _set(monkeypatch, FERNET_KEY=Fernet.generate_key().decode())
    script = _rotate_module()
    assert script.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "files: would rotate: 0" in out and "db columns: would rotate: 0" in out


def test_upgrade_encrypts_existing_rows(
    migrated_db: None, sample_profile_data: dict[str, Any], tmp_path: Path
) -> None:
    """Seed plaintext rows at 0009, upgrade, read back through the app; then downgrade."""
    from alembic.config import Config

    from alembic import command
    from app.db.session import engine

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    user = "00000000-0000-0000-0000-000000000001"
    data = json.dumps(sample_profile_data)
    try:
        command.downgrade(cfg, "0009_llm_run_cost")
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO profiles (id, user_id, name) VALUES ('p1', :u, 'Alex Rivera')"),
                {"u": user},
            )
            conn.execute(
                text(
                    "INSERT INTO profile_versions (id, user_id, profile_id, version_number, data,"
                    " note) VALUES ('v1', :u, 'p1', 1, CAST(:d AS jsonb), 'first')"
                ),
                {"u": user, "d": data},
            )
            conn.execute(text("UPDATE profiles SET current_version_id = 'v1' WHERE id = 'p1'"))
            conn.execute(
                text(
                    "INSERT INTO jobs (id, user_id, jd_text, jd_hash, analysis) VALUES"
                    " ('j1', :u, :jd, 'h', 'null'::jsonb), ('j2', :u, :jd, 'h', NULL)"
                ),
                {"u": user, "jd": JD},
            )
            conn.execute(
                text(
                    "INSERT INTO applications (id, user_id, job_id, notes) VALUES"
                    " ('a1', :u, 'j1', :n)"
                ),
                {"u": user, "n": NOTE},
            )
            conn.execute(
                text(
                    "INSERT INTO tailored_resumes (id, user_id, job_id, profile_version_id, data)"
                    " VALUES ('t1', :u, 'j1', 'v1', '{}'::jsonb)"
                ),
                {"u": user},
            )
            conn.execute(
                text(
                    "INSERT INTO tailored_edits (user_id, tailored_resume_id, target_id, text)"
                    " VALUES (:u, 't1', 'b1', :e), (:u, 't1', 'b1', NULL)"
                ),
                {"u": user, "e": EDIT_TEXT},
            )
        command.upgrade(cfg, "head")

        with engine.connect() as conn:
            raw_edits = conn.execute(text("SELECT text FROM tailored_edits ORDER BY id")).scalars()
            enc, null = list(raw_edits)
            assert null is None and "pricing model" not in enc
            raw = conn.execute(text("SELECT data FROM profile_versions")).scalar_one()
            assert "alex.rivera" not in raw
            assert conn.execute(text("SELECT analysis FROM jobs")).scalars().all() == [None, None]
        with Session(engine) as session:
            version = session.get(ProfileVersion, "v1")
            assert version is not None and version.data == sample_profile_data
            assert version.note == "first"
            app_row = session.get(Application, "a1")
            assert app_row is not None and app_row.notes == NOTE
            stored = session.scalars(select(TailoredEdit).order_by(TailoredEdit.id)).all()
            assert [e.text for e in stored] == [EDIT_TEXT, None]
        with TestClient(create_app(), headers={"X-RT-Client": "t"}) as client:
            body = client.get("/profiles/p1").json()
            assert body["current_version"]["data"]["basics"]["email"] == "alex.rivera@example.com"
            assert body["name"] == "Alex Rivera"

        # Downgrade decrypts back to the original JSONB/text values.
        command.downgrade(cfg, "0009_llm_run_cost")
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT data->'basics'->>'email' FROM profile_versions")
            ).scalar_one() == ("alex.rivera@example.com")
            assert conn.execute(text("SELECT notes FROM applications")).scalar_one() == NOTE
            assert conn.execute(
                text("SELECT text FROM tailored_edits ORDER BY id")
            ).scalars().all() == [
                EDIT_TEXT,
                None,
            ]
            assert conn.execute(text("SELECT name FROM profiles")).scalar_one() == "Alex Rivera"
    finally:
        with engine.begin() as conn:
            conn.execute(text("UPDATE profiles SET current_version_id = NULL"))
            for table in ("applications", "jobs", "profile_versions", "profiles"):
                conn.execute(text(f"DELETE FROM {table} WHERE user_id = :u"), {"u": user})
        command.upgrade(cfg, "head")
