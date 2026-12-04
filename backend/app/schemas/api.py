"""Request/response models for the profiles API (FR-4)."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field

from app.schemas.common import NonEmptyShortText, RequiredId, StrictModel
from app.schemas.profile import Bullet, MasterProfile, SectionName

MAX_OPS_PER_REQUEST = 100
Note = Annotated[str, Field(max_length=500)]


class ProfileCreate(StrictModel):
    """Create from a parse result: ``POST /profiles/parse`` gives ``upload_id`` + ``profile``."""

    profile: MasterProfile
    name: NonEmptyShortText | None = None
    upload_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")] | None = None
    filename: Annotated[str, Field(max_length=255)] = ""
    content_type: Annotated[str, Field(max_length=100)] = ""


class VersionOut(StrictModel):
    id: str
    version_number: int
    data: MasterProfile
    note: str
    created_at: datetime


class VersionSummary(StrictModel):
    id: str
    version_number: int
    note: str
    created_at: datetime


class ProfileOut(StrictModel):
    id: str
    name: str
    current_version: VersionOut
    created_at: datetime
    updated_at: datetime


class ProfileSummary(StrictModel):
    id: str
    name: str
    current_version_number: int | None
    created_at: datetime
    updated_at: datetime


# ---- granular ops -------------------------------------------------------------------------


class AddEntryOp(StrictModel):
    op: Literal["add_entry"]
    section: SectionName
    entry: dict[str, Any]
    index: Annotated[int, Field(ge=0)] | None = None
    """Insert position within the section; ``None`` appends."""


class UpdateEntryOp(StrictModel):
    op: Literal["update_entry"]
    entry_id: RequiredId
    fields: dict[str, Any]
    """Partial entry fields to overwrite. ``id`` and ``bullets`` cannot be changed here."""


class DeleteEntryOp(StrictModel):
    op: Literal["delete_entry"]
    entry_id: RequiredId


class AddBulletOp(StrictModel):
    op: Literal["add_bullet"]
    entry_id: RequiredId
    bullet: Bullet
    index: Annotated[int, Field(ge=0)] | None = None


class UpdateBulletOp(StrictModel):
    op: Literal["update_bullet"]
    bullet_id: RequiredId
    fields: dict[str, Any]
    """Partial bullet fields to overwrite (e.g. ``text``). ``id`` cannot be changed."""


class DeleteBulletOp(StrictModel):
    op: Literal["delete_bullet"]
    bullet_id: RequiredId


class MoveEntryOp(StrictModel):
    op: Literal["move_entry"]
    entry_id: RequiredId
    to_index: Annotated[int, Field(ge=0)]
    """New position within the entry's section."""


class MoveBulletOp(StrictModel):
    op: Literal["move_bullet"]
    bullet_id: RequiredId
    to_index: Annotated[int, Field(ge=0)]
    """New position within the bullet's entry."""


ProfileOp = Annotated[
    AddEntryOp
    | UpdateEntryOp
    | DeleteEntryOp
    | AddBulletOp
    | UpdateBulletOp
    | DeleteBulletOp
    | MoveEntryOp
    | MoveBulletOp,
    Field(discriminator="op"),
]


class OpsRequest(StrictModel):
    ops: Annotated[list[ProfileOp], Field(min_length=1, max_length=MAX_OPS_PER_REQUEST)]
    note: Note = ""
