import copy
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    LOCAL_USER_ID,
    Application,
    Job,
    Profile,
    ProfileVersion,
    TailoredResume,
    Upload,
    User,
)
from app.parsing import storage
from app.schemas.api import AddBulletOp, DeleteBulletOp, MoveBulletOp, UpdateBulletOp
from app.schemas.profile import Bullet, MasterProfile
from app.services import profiles as service
from app.services.profile_ops import ProfileOpError, apply_ops

pytestmark = pytest.mark.db


def _first_bullet(profile: MasterProfile) -> tuple[str, str]:
    entry = profile.experience[0]
    return entry.id, entry.bullets[0].id


def test_local_user_exists(db_session: Session) -> None:
    assert db_session.get(User, LOCAL_USER_ID) is not None


def test_create_profile_is_version_one_with_ids(
    db_session: Session, sample_profile: MasterProfile
) -> None:
    row, version = service.create_profile(db_session, sample_profile)
    assert version.version_number == 1
    assert row.current_version_id == version.id
    assert row.name == "Alex Rivera"
    saved = MasterProfile.model_validate(version.data)
    assert saved.missing_ids() == []
    assert saved.experience[0].id == sample_profile.experience[0].id


def test_edit_bullet_makes_version_two_keeping_id(
    db_session: Session, sample_profile: MasterProfile
) -> None:
    row, v1 = service.create_profile(db_session, sample_profile)
    _, bullet_id = _first_bullet(sample_profile)
    v1_data_before = copy.deepcopy(v1.data)
    edited = sample_profile.model_copy(deep=True)
    edited.experience[0].bullets[0].text = "Rewrote the pipeline in a clearer way"
    v2 = service.save_new_version(db_session, row.id, edited, note="edit")
    assert v2.version_number == 2
    assert v2.note == "edit"
    assert row.current_version_id == v2.id
    assert v2.data["experience"][0]["bullets"][0]["id"] == bullet_id
    assert v2.data["experience"][0]["bullets"][0]["text"].startswith("Rewrote")
    db_session.refresh(v1)
    assert v1.data == v1_data_before
    assert v1.version_number == 1


def test_new_bullet_gets_unique_new_id(db_session: Session, sample_profile: MasterProfile) -> None:
    row, _ = service.create_profile(db_session, sample_profile)
    edited = sample_profile.model_copy(deep=True)
    edited.experience[0].bullets.append(Bullet(text="Brand new bullet"))
    edited.experience[1].bullets.append(Bullet(text="Another new bullet"))
    v2 = service.save_new_version(db_session, row.id, edited)
    saved = MasterProfile.model_validate(v2.data)
    ids = [b.id for _, _, b in saved.iter_bullets()]
    assert all(ids) and len(ids) == len(set(ids))
    old_ids = {b.id for _, _, b in sample_profile.iter_bullets()}
    assert len(set(ids) - old_ids) == 2


def test_duplicate_ids_rejected(db_session: Session, sample_profile_data: dict[str, Any]) -> None:
    profile = MasterProfile.model_validate(sample_profile_data)
    row, _ = service.create_profile(db_session, profile)
    bad = sample_profile_data
    bad["experience"][1]["id"] = bad["experience"][0]["id"]
    with pytest.raises(ValidationError):
        service.save_new_version(db_session, row.id, bad)
    assert len(service.list_versions(db_session, row.id)) == 1


def test_unknown_profile_raises(db_session: Session, sample_profile: MasterProfile) -> None:
    with pytest.raises(service.ProfileNotFoundError):
        service.save_new_version(db_session, "nope", sample_profile)


def test_versions_are_immutable_in_db(db_session: Session, sample_profile: MasterProfile) -> None:
    from sqlalchemy.exc import DBAPIError

    _, v1 = service.create_profile(db_session, sample_profile)
    v1.note = "tamper"
    with pytest.raises(DBAPIError):
        db_session.flush()
    db_session.rollback()


def test_ops_atomic_and_stable_ids(db_session: Session, sample_profile: MasterProfile) -> None:
    row, _ = service.create_profile(db_session, sample_profile)
    entry_id, bullet_id = _first_bullet(sample_profile)
    v2 = service.apply_profile_ops(
        db_session,
        row.id,
        [
            UpdateBulletOp(op="update_bullet", bullet_id=bullet_id, fields={"text": "Changed"}),
            AddBulletOp(op="add_bullet", entry_id=entry_id, bullet=Bullet(text="Added"), index=0),
        ],
    )
    assert v2.version_number == 2
    bullets = v2.data["experience"][0]["bullets"]
    assert bullets[0]["text"] == "Added" and bullets[0]["id"] != bullet_id
    assert any(b["id"] == bullet_id and b["text"] == "Changed" for b in bullets)

    with pytest.raises(ProfileOpError) as info:
        service.apply_profile_ops(
            db_session,
            row.id,
            [
                DeleteBulletOp(op="delete_bullet", bullet_id=bullet_id),
                DeleteBulletOp(op="delete_bullet", bullet_id="missing"),
            ],
        )
    assert info.value.index == 1
    assert len(service.list_versions(db_session, row.id)) == 2


def test_apply_ops_does_not_mutate_input(sample_profile: MasterProfile) -> None:
    before = sample_profile.model_dump()
    _, bullet_id = _first_bullet(sample_profile)
    result = apply_ops(
        sample_profile, [MoveBulletOp(op="move_bullet", bullet_id=bullet_id, to_index=1)]
    )
    assert sample_profile.model_dump() == before
    assert result.experience[0].bullets[1].id == bullet_id


def test_delete_profile_cascades(db_session: Session, sample_profile: MasterProfile) -> None:
    row, _ = service.create_profile(db_session, sample_profile)
    service.save_new_version(db_session, row.id, sample_profile)
    service.delete_profile(db_session, row.id)
    assert db_session.scalar(select(func.count()).select_from(ProfileVersion)) == 0
    with pytest.raises(service.ProfileNotFoundError):
        service.get_profile(db_session, row.id)


def test_delete_profile_deletes_its_applications(
    db_session: Session, sample_profile: MasterProfile
) -> None:
    row, version = service.create_profile(db_session, sample_profile)
    other, other_version = service.create_profile(db_session, sample_profile, name="Other")
    job = Job(user_id=LOCAL_USER_ID, jd_text="jd", jd_hash="h")
    db_session.add(job)
    db_session.flush()
    mine = TailoredResume(
        user_id=LOCAL_USER_ID, job_id=job.id, profile_version_id=version.id, data={}
    )
    theirs = TailoredResume(
        user_id=LOCAL_USER_ID, job_id=job.id, profile_version_id=other_version.id, data={}
    )
    db_session.add_all([mine, theirs])
    db_session.flush()
    db_session.add_all(
        [
            Application(user_id=LOCAL_USER_ID, job_id=job.id, tailored_resume_id=mine.id),
            Application(user_id=LOCAL_USER_ID, job_id=job.id, tailored_resume_id=theirs.id),
        ]
    )
    db_session.flush()
    service.delete_profile(db_session, row.id)
    remaining = db_session.scalars(select(Application)).all()
    assert [a.tailored_resume_id for a in remaining] == [theirs.id]
    assert other.id


def test_delete_all_user_data_wipes_rows_and_uploads(
    db_session: Session, sample_profile: MasterProfile
) -> None:
    upload_id = storage.save_upload(b"%PDF- fake")
    service.record_upload(db_session, upload_id, "r.pdf", "application/pdf")
    service.create_profile(db_session, sample_profile)
    service.create_profile(db_session, sample_profile, name="Second")
    stray = storage.save_upload(b"no row references me")
    assert service.delete_all_user_data(db_session) == [upload_id]
    for model in (Profile, ProfileVersion, Upload):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0
    assert db_session.get(User, LOCAL_USER_ID) is not None
    # Files are removed by the API layer after commit, not by the service.
    assert storage.load_upload(upload_id) == b"%PDF- fake"
    assert storage.delete_uploads([upload_id]) == 1
    with pytest.raises(storage.UploadNotFoundError):
        storage.load_upload(upload_id)
    assert storage.load_upload(stray) == b"no row references me"  # no matching row: survives


def test_record_upload_unknown(db_session: Session) -> None:
    with pytest.raises(service.UploadMissingError):
        service.record_upload(db_session, "0" * 32)
