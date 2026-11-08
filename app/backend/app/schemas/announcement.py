import uuid
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.validators import reject_explicit_nulls

_TYPES = {"info", "warning", "error", "success"}
_TARGET_TYPES = {"all", "specific_teams", "specific_users"}


class AnnouncementCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    title_en: Optional[str] = Field(None, max_length=500)
    message: str = Field(..., min_length=1, max_length=10000)
    message_en: Optional[str] = Field(None, max_length=10000)
    type: str = "info"
    target_type: str = "all"
    target_ids: Optional[list[uuid.UUID]] = None
    starts_at: datetime
    ends_at: Optional[datetime] = None
    is_active: bool = True

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        if v not in _TYPES:
            raise ValueError(f"Geçersiz tür. İzin verilenler: {', '.join(sorted(_TYPES))}")
        return v

    @field_validator("target_type")
    @classmethod
    def validate_target_type(cls, v: str) -> str:
        if v not in _TARGET_TYPES:
            raise ValueError("Geçersiz hedef tipi.")
        return v

    @model_validator(mode="after")
    def _ends_after_start(self):
        if self.ends_at is not None and self.ends_at <= self.starts_at:
            raise ValueError("Bitiş zamanı başlangıçtan sonra olmalıdır.")
        return self


class AnnouncementUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=500)
    title_en: Optional[str] = Field(None, max_length=500)
    message: Optional[str] = Field(None, min_length=1, max_length=10000)
    message_en: Optional[str] = Field(None, max_length=10000)
    type: Optional[str] = None
    target_type: Optional[str] = None
    target_ids: Optional[list[uuid.UUID]] = None
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None  # explicit null removes the end date
    is_active: Optional[bool] = None

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in _TYPES:
            raise ValueError(f"Geçersiz tür. İzin verilenler: {', '.join(sorted(_TYPES))}")
        return v

    @field_validator("target_type")
    @classmethod
    def validate_target_type(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in _TARGET_TYPES:
            raise ValueError("Geçersiz hedef tipi.")
        return v

    @model_validator(mode="after")
    def _required_fields_not_null(self):
        return reject_explicit_nulls(
            self, ("title", "message", "type", "target_type", "starts_at", "is_active")
        )


class AnnouncementResponse(BaseModel):
    id: uuid.UUID
    title: str
    title_en: Optional[str]
    message: str
    message_en: Optional[str]
    type: str
    target_type: str
    target_ids: Optional[list]
    starts_at: datetime
    ends_at: Optional[datetime]
    is_active: bool
    created_by: Optional[uuid.UUID]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
