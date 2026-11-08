import uuid
from datetime import date, datetime
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.validators import reject_explicit_nulls

PatchStatus = Literal["planned", "applied", "failed", "rolled_back"]


class CustomerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)


class CustomerResponse(BaseModel):
    id: uuid.UUID
    name: str
    model_config = ConfigDict(from_attributes=True)


class PatchFile(BaseModel):
    patch_name: str = ""
    md5sum: str = ""


class PatchCreate(BaseModel):
    customers: list[str] = Field(..., min_length=1)
    patch_files: list[PatchFile] = []
    jira_ticket: Optional[str] = None
    app_version: str
    apply_date: date
    environment: Optional[str] = Field(None, max_length=100)
    # Same default as the UI. A record nobody said was applied must not claim it was.
    status: PatchStatus = "planned"
    description: Optional[str] = None


class PatchUpdate(BaseModel):
    customers: Optional[list[str]] = None
    patch_files: Optional[list[PatchFile]] = None
    jira_ticket: Optional[str] = None
    app_version: Optional[str] = None
    apply_date: Optional[date] = None
    environment: Optional[str] = Field(None, max_length=100)
    status: Optional[PatchStatus] = None
    description: Optional[str] = None

    @model_validator(mode="after")
    def _required_fields_not_null(self):
        return reject_explicit_nulls(self, ("customers", "patch_files", "app_version", "apply_date", "status"))


class PatchUserInfo(BaseModel):
    id: uuid.UUID
    full_name: str

    model_config = ConfigDict(from_attributes=True)


class PatchResponse(BaseModel):
    id: uuid.UUID
    customers: list[str] = []
    patch_files: list[PatchFile] = []
    jira_ticket: Optional[str] = None
    app_version: str
    apply_date: date
    environment: Optional[str] = None
    status: str
    description: Optional[str] = None
    created_by: Optional[uuid.UUID] = None
    created_by_user: Optional[PatchUserInfo] = None
    created_at: datetime
    updated_at: datetime
    # Whether the requesting user may edit/delete this record (set on list/get).
    can_edit: Optional[bool] = None

    model_config = ConfigDict(from_attributes=True)


class PatchListResponse(BaseModel):
    items: list[PatchResponse]
    total: int
    skip: int
    limit: int
