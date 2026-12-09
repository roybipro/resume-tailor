"""Profile repository/service: versioned master profiles for the local user.

Versions are append-only. Saving never mutates an old row; it validates, keeps every existing
entry/bullet ID, gives new rows a fresh ``new_id`` and writes ``version_number + 1``.
IDs: creation assigns deterministic content-hash IDs (``assign_missing_ids``); edits assign
random IDs (``new_id``) to new rows; existing IDs never change.
Functions flush but never commit: the caller (API layer) owns the transaction.
"""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import (
    LOCAL_USER_ID,
    Application,
    CoverLetter,
    JdDraft,
    Job,
    LlmRun,
    Profile,
    ProfileVersion,
    TailoredDecision,
    TailoredEdit,
    TailoredResume,
    Upload,
)
from app.grounding.ids import (
    PREFIX_BULLET,
    PREFIX_EDUCATION,
    PREFIX_EXPERIENCE,
    PREFIX_PROJECT,
    PREFIX_PUBLICATION,
    PREFIX_SKILL_GROUP,
    assign_missing_ids,
    new_id,
)
from app.parsing import storage
from app.schemas.api import ProfileOp
from app.schemas.profile import MasterProfile
from app.services.profile_ops import apply_ops

DEFAULT_PROFILE_NAME = "Master profile"


class ProfileNotFoundError(Exception):
    """No profile with that ID."""


class VersionNotFoundError(Exception):
    """No such version for that profile."""


class UploadMissingError(Exception):
    """``upload_id`` does not refer to a stored upload."""


def _finalize(profile: MasterProfile | Mapping[str, Any]) -> MasterProfile:
    """Validate and make every ID present and unique, keeping IDs that already exist."""
    parsed = (
        profile if isinstance(profile, MasterProfile) else MasterProfile.model_validate(profile)
    )
    data = parsed.model_dump(mode="python")
    used = {i for _, e in parsed.iter_entries() if (i := e.id)} | set(parsed.bullet_index())
    section_prefix = {
        "experience": PREFIX_EXPERIENCE,
        "projects": PREFIX_PROJECT,
        "skills": PREFIX_SKILL_GROUP,
        "education": PREFIX_EDUCATION,
        "publications": PREFIX_PUBLICATION,
    }

    def fill(item: dict[str, Any], prefix: str) -> None:
        if item.get("id"):
            return
        candidate = new_id(prefix)
        while candidate in used:
            candidate = new_id(prefix)
        used.add(candidate)
        item["id"] = candidate

    for section, prefix in section_prefix.items():
        for entry in data[section]:
            fill(entry, prefix)
            for bullet in entry.get("bullets", []):
                fill(bullet, PREFIX_BULLET)
    return assign_missing_ids(data)


def _dump(profile: MasterProfile) -> dict[str, Any]:
    return profile.model_dump(mode="json")


def create_profile(
    db: Session,
    profile: MasterProfile,
    name: str | None = None,
    note: str = "Initial version",
    user_id: str = LOCAL_USER_ID,
    upload_id: str | None = None,
) -> tuple[Profile, ProfileVersion]:
    """Create a profile with version 1 from ``profile`` (missing IDs are assigned)."""
    # Parser output uses deterministic content IDs, so use assign_missing_ids directly.
    final = assign_missing_ids(profile)
    row = Profile(
        user_id=user_id,
        name=name or profile.basics.name or DEFAULT_PROFILE_NAME,
        upload_id=upload_id,
    )
    db.add(row)
    db.flush()
    version = ProfileVersion(
        user_id=user_id,
        profile_id=row.id,
        version_number=1,
        data=_dump(final),
        note=note,
    )
    db.add(version)
    db.flush()
    row.current_version_id = version.id
    db.flush()
    return row, version


def record_upload(
    db: Session,
    upload_id: str,
    filename: str = "",
    content_type: str = "",
    user_id: str = LOCAL_USER_ID,
) -> Upload:
    """Remember a stored upload (idempotent). Raises :class:`UploadMissingError` if unknown."""
    try:
        size = storage.upload_size(upload_id)  # stored (encrypted) size; no decryption needed
    except storage.UploadNotFoundError as exc:
        raise UploadMissingError(upload_id) from exc
    existing = db.get(Upload, upload_id)
    if existing is not None:
        return existing
    upload = Upload(
        id=upload_id, user_id=user_id, filename=filename, content_type=content_type, size=size
    )
    db.add(upload)
    db.flush()
    return upload


def get_profile(db: Session, profile_id: str, *, for_update: bool = False) -> Profile:
    stmt = select(Profile).where(Profile.id == profile_id, Profile.user_id == LOCAL_USER_ID)
    if for_update:
        stmt = stmt.with_for_update()
    row = db.execute(stmt).scalar_one_or_none()
    if row is None:
        raise ProfileNotFoundError(profile_id)
    return row


def get_current(db: Session, profile_id: str) -> tuple[Profile, ProfileVersion]:
    row = get_profile(db, profile_id)
    version = db.get(ProfileVersion, row.current_version_id) if row.current_version_id else None
    if version is None:  # cannot happen through this service; fail loudly
        raise VersionNotFoundError(profile_id)
    return row, version


def count_profiles(db: Session) -> int:
    return (
        db.scalar(select(func.count()).select_from(Profile).where(Profile.user_id == LOCAL_USER_ID))
        or 0
    )


def list_profiles(
    db: Session, *, limit: int | None = None, offset: int = 0
) -> list[tuple[Profile, int | None]]:
    """Profiles (newest first) with their current version number."""
    stmt = (
        select(Profile, ProfileVersion.version_number)
        .outerjoin(ProfileVersion, Profile.current_version_id == ProfileVersion.id)
        .where(Profile.user_id == LOCAL_USER_ID)
        .order_by(Profile.created_at.desc(), Profile.id)
        .offset(offset)
        .limit(limit)
    )
    return [(p, n) for p, n in db.execute(stmt).all()]


def list_versions(db: Session, profile_id: str) -> list[ProfileVersion]:
    """All versions of a profile, newest first."""
    get_profile(db, profile_id)
    stmt = (
        select(ProfileVersion)
        .where(ProfileVersion.profile_id == profile_id)
        .order_by(ProfileVersion.version_number.desc())
    )
    return list(db.execute(stmt).scalars())


def get_version(db: Session, profile_id: str, version_number: int) -> ProfileVersion:
    get_profile(db, profile_id)
    stmt = select(ProfileVersion).where(
        ProfileVersion.profile_id == profile_id, ProfileVersion.version_number == version_number
    )
    version = db.execute(stmt).scalar_one_or_none()
    if version is None:
        raise VersionNotFoundError(f"{profile_id}@{version_number}")
    return version


def _append_version(db: Session, row: Profile, data: MasterProfile, note: str) -> ProfileVersion:
    latest = db.execute(
        select(func.max(ProfileVersion.version_number)).where(ProfileVersion.profile_id == row.id)
    ).scalar_one()
    version = ProfileVersion(
        user_id=row.user_id,
        profile_id=row.id,
        version_number=(latest or 0) + 1,
        data=_dump(data),
        note=note,
    )
    db.add(version)
    db.flush()
    row.current_version_id = version.id
    row.updated_at = func.now()
    db.flush()
    return version


def save_new_version(
    db: Session, profile_id: str, data: MasterProfile | Mapping[str, Any], note: str = ""
) -> ProfileVersion:
    """Validate ``data`` and store it as the next version (old versions are never touched).

    Existing IDs are preserved; blank IDs get a random ``new_id``. Raises
    ``pydantic.ValidationError`` for invalid data (including duplicate IDs).
    """
    final = _finalize(data)
    row = get_profile(db, profile_id, for_update=True)  # serialises concurrent saves
    return _append_version(db, row, final, note)


def apply_profile_ops(
    db: Session, profile_id: str, ops: list[ProfileOp], note: str = ""
) -> ProfileVersion:
    """Apply ``ops`` to the current version atomically, creating exactly one new version."""
    row = get_profile(db, profile_id, for_update=True)
    current = db.get(ProfileVersion, row.current_version_id) if row.current_version_id else None
    if current is None:
        raise VersionNotFoundError(profile_id)
    updated = apply_ops(MasterProfile.model_validate(current.data), ops)
    return _append_version(db, row, _finalize(updated), note)


def delete_profile(db: Session, profile_id: str) -> str | None:
    """Delete a profile and its dependants; return the upload ID whose file must be removed.

    The caller deletes the stored file (``storage.delete_upload``) only after the transaction
    commits, so a failed commit never loses it. ``None`` means no file is left orphaned (no
    upload, or another profile still uses it).
    """
    row = get_profile(db, profile_id)
    upload_id = row.upload_id
    # Versions and the tailored resumes built from them cascade in the DB, but
    # ``applications.tailored_resume_id`` is ON DELETE SET NULL, so delete those applications
    # explicitly first (they would otherwise survive pointing at nothing).
    resume_ids = (
        select(TailoredResume.id)
        .join(ProfileVersion, TailoredResume.profile_version_id == ProfileVersion.id)
        .where(ProfileVersion.profile_id == row.id)
    )
    db.execute(delete(Application).where(Application.tailored_resume_id.in_(resume_ids)))
    db.execute(delete(Profile).where(Profile.id == row.id))
    orphaned: str | None = None
    if upload_id is not None:
        still_used = db.execute(
            select(func.count()).select_from(Profile).where(Profile.upload_id == upload_id)
        ).scalar_one()
        if not still_used:
            db.execute(delete(Upload).where(Upload.id == upload_id))
            orphaned = upload_id
    db.expire_all()
    return orphaned


def delete_all_user_data(db: Session, user_id: str = LOCAL_USER_ID) -> list[str]:
    """Remove every row owned by the user (the user row stays); return their upload IDs.

    Stored upload files are not touched here: the caller must pass the returned IDs to
    ``storage.delete_uploads()`` only after the transaction commits, so a failed commit never
    loses files and no file without one of the user's ``Upload`` rows is ever deleted.
    """
    upload_ids = list(db.scalars(select(Upload.id).where(Upload.user_id == user_id)))
    for model in (
        Application,
        CoverLetter,
        TailoredDecision,
        TailoredEdit,
        TailoredResume,
        LlmRun,
        JdDraft,
        Job,
        Profile,
        Upload,
    ):
        db.execute(delete(model).where(model.user_id == user_id))
    db.flush()
    db.expire_all()
    return upload_ids
