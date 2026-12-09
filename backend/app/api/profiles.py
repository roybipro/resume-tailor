"""Profile CRUD with versioning (FR-4) plus ``DELETE /me`` to wipe all local data."""

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.errors import ApiError, validation_error
from app.api.pagination import PageParams, set_total_count
from app.db.models import Profile, ProfileVersion
from app.db.session import get_db
from app.parsing import storage
from app.schemas.api import (
    Note,
    OpsRequest,
    ProfileCreate,
    ProfileOut,
    ProfileSummary,
    VersionOut,
    VersionSummary,
)
from app.schemas.profile import MasterProfile
from app.services import profiles as service
from app.services.profile_ops import ProfileOpError

router = APIRouter(tags=["profiles"])
Db = Annotated[Session, Depends(get_db)]


def _version_out(version: ProfileVersion) -> VersionOut:
    return VersionOut(
        id=version.id,
        version_number=version.version_number,
        data=MasterProfile.model_validate(version.data),
        note=version.note,
        created_at=version.created_at,
    )


def _profile_out(row: Profile, version: ProfileVersion) -> ProfileOut:
    return ProfileOut(
        id=row.id,
        name=row.name,
        current_version=_version_out(version),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _invalid(exc: ValidationError) -> ApiError:
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    return validation_error(errors, subject="profile")


def _not_found(exc: Exception) -> HTTPException:
    if isinstance(exc, service.VersionNotFoundError):
        return HTTPException(status_code=404, detail="Version not found")
    return HTTPException(status_code=404, detail="Profile not found")


def _parse_create(body: dict[str, Any]) -> ProfileCreate:
    """Accept either ``{"profile": {...}, "upload_id"?, "name"?}`` or a flat profile + ``name``."""
    try:
        if "profile" in body:
            return ProfileCreate.model_validate(body)
        flat = dict(body)
        name = flat.pop("name", None)
        return ProfileCreate(profile=MasterProfile.model_validate(flat), name=name)
    except ValidationError as exc:
        raise _invalid(exc) from exc


@router.post("/profiles", status_code=201, response_model=ProfileOut)
def create_profile(db: Db, body: Annotated[dict[str, Any], Body()]) -> ProfileOut:
    request = _parse_create(body)
    try:
        if request.upload_id:
            service.record_upload(db, request.upload_id, request.filename, request.content_type)
        row, version = service.create_profile(
            db, request.profile, name=request.name, upload_id=request.upload_id or None
        )
    except service.UploadMissingError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail="Upload not found") from exc
    db.commit()
    return _profile_out(row, version)


@router.get("/profiles", response_model=list[ProfileSummary])
def list_profiles(db: Db, page: PageParams, response: Response) -> list[ProfileSummary]:
    set_total_count(response, service.count_profiles(db))
    return [
        ProfileSummary(
            id=row.id,
            name=row.name,
            current_version_number=number,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row, number in service.list_profiles(db, limit=page.limit, offset=page.offset)
    ]


@router.get("/profiles/{profile_id}", response_model=ProfileOut)
def get_profile(profile_id: str, db: Db) -> ProfileOut:
    try:
        row, version = service.get_current(db, profile_id)
    except (service.ProfileNotFoundError, service.VersionNotFoundError) as exc:
        raise _not_found(exc) from exc
    return _profile_out(row, version)


@router.put("/profiles/{profile_id}", response_model=ProfileOut)
def replace_profile(profile_id: str, profile: MasterProfile, db: Db, note: Note = "") -> ProfileOut:
    """Full replace: stores ``profile`` as a new version (the old one stays intact)."""
    try:
        service.save_new_version(db, profile_id, profile, note)
        row, version = service.get_current(db, profile_id)
    except (service.ProfileNotFoundError, service.VersionNotFoundError) as exc:
        db.rollback()
        raise _not_found(exc) from exc
    except ValidationError as exc:
        db.rollback()
        raise _invalid(exc) from exc
    db.commit()
    return _profile_out(row, version)


@router.post("/profiles/{profile_id}/ops", response_model=ProfileOut)
def apply_ops(profile_id: str, request: OpsRequest, db: Db) -> ProfileOut:
    """Apply all ops atomically; success creates exactly one new version, failure none."""
    try:
        service.apply_profile_ops(db, profile_id, request.ops, request.note)
        row, version = service.get_current(db, profile_id)
    except (service.ProfileNotFoundError, service.VersionNotFoundError) as exc:
        db.rollback()
        raise _not_found(exc) from exc
    except ProfileOpError as exc:
        db.rollback()
        raise ApiError(
            422,
            f"Operation {exc.index} failed: {exc.message}",
            code="op_error",
            errors=[{"loc": ["body", "ops", exc.index], "msg": exc.message, "type": "op_error"}],
        ) from exc
    except ValidationError as exc:
        db.rollback()
        raise _invalid(exc) from exc
    db.commit()
    return _profile_out(row, version)


@router.get("/profiles/{profile_id}/versions", response_model=list[VersionSummary])
def list_versions(profile_id: str, db: Db) -> list[VersionSummary]:
    try:
        versions = service.list_versions(db, profile_id)
    except service.ProfileNotFoundError as exc:
        raise _not_found(exc) from exc
    return [
        VersionSummary(
            id=v.id, version_number=v.version_number, note=v.note, created_at=v.created_at
        )
        for v in versions
    ]


@router.get("/profiles/{profile_id}/versions/{version_number}", response_model=VersionOut)
def get_version(profile_id: str, version_number: int, db: Db) -> VersionOut:
    try:
        version = service.get_version(db, profile_id, version_number)
    except (service.ProfileNotFoundError, service.VersionNotFoundError) as exc:
        raise _not_found(exc) from exc
    return _version_out(version)


@router.delete("/profiles/{profile_id}", status_code=204)
def delete_profile(profile_id: str, db: Db) -> Response:
    try:
        orphaned_upload = service.delete_profile(db, profile_id)
    except service.ProfileNotFoundError as exc:
        raise _not_found(exc) from exc
    db.commit()
    if orphaned_upload:
        storage.delete_upload(orphaned_upload)  # files go only after the DB commit succeeded
    return Response(status_code=204)


@router.delete("/me", status_code=204)
def delete_me(db: Db) -> Response:
    """Wipe every row and stored upload belonging to the local user."""
    upload_ids = service.delete_all_user_data(db)
    db.commit()
    storage.delete_uploads(upload_ids)  # files go only after the DB commit succeeded
    return Response(status_code=204)
