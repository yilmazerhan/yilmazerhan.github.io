import uuid
from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.schemas.validators import reject_explicit_nulls


class SslCertificateResponse(BaseModel):
    id: uuid.UUID
    name: str
    expires_at: datetime
    is_active: bool
    uploaded_by: Optional[uuid.UUID]
    created_at: datetime
    model_config = {"from_attributes": True}


class BrandingResponse(BaseModel):
    company_name: str
    company_logo: str
    primary_color: str
    jira_base_url: str
    favicon: str


class BrandingUpdate(BaseModel):
    company_name: Optional[str] = Field(None, min_length=1, max_length=255)
    primary_color: Optional[str] = Field(None, max_length=7)
    jira_base_url: Optional[str] = Field(None, max_length=500)

    @field_validator("primary_color")
    @classmethod
    def validate_color(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and (not v.startswith("#") or len(v) not in (4, 7)):
            raise ValueError("Renk geçerli bir HEX değeri olmalıdır (örn: #3b82f6).")
        return v

    @field_validator("jira_base_url")
    @classmethod
    def validate_jira_base_url(cls, v: Optional[str]) -> Optional[str]:
        # This value is served by the UNAUTHENTICATED /public/branding endpoint and
        # interpolated straight into an <a href> for every Jira ticket link, so a
        # "javascript:" URL would execute in every user's authenticated session
        # (React only warns, it still renders the href).
        if v is not None and v.strip() and not v.strip().lower().startswith(("http://", "https://")):
            raise ValueError("Jira adresi http:// veya https:// ile başlamalıdır.")
        return v


class AuditLogResponse(BaseModel):
    id: uuid.UUID
    user_id: Optional[uuid.UUID]
    username: Optional[str] = None
    action: str
    table_name: str
    record_id: str
    old_data: Optional[dict] = None
    new_data: Optional[dict] = None
    ip_address: Optional[str]
    user_agent: Optional[str]
    created_at: datetime
    model_config = {"from_attributes": True}


class AuditLogListResponse(BaseModel):
    items: list[AuditLogResponse]
    total: int
    skip: int
    limit: int


class DashboardStats(BaseModel):
    total_users: int
    active_users: int
    total_tasks: int
    active_tasks: int
    overdue_tasks: int
    worklogs_this_week: int
    emails_sent_today: int
    emails_failed_today: int


class ReportScheduleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    frequency: Literal["daily", "weekly", "monthly"]
    day_of_week: Optional[int] = Field(None, ge=0, le=6)    # 0 = Monday
    day_of_month: Optional[int] = Field(None, ge=1, le=31)  # 29-31: last day in shorter months
    hour: int = Field(8, ge=0, le=23)                       # Europe/Istanbul
    recipient_emails: list[EmailStr] = []
    team_id: Optional[uuid.UUID] = None
    user_id: Optional[uuid.UUID] = None
    date_range_days: int = Field(7, ge=1, le=366)
    is_active: bool = True

class ReportScheduleUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    frequency: Optional[Literal["daily", "weekly", "monthly"]] = None
    day_of_week: Optional[int] = Field(None, ge=0, le=6)
    day_of_month: Optional[int] = Field(None, ge=1, le=31)
    hour: Optional[int] = Field(None, ge=0, le=23)
    recipient_emails: Optional[list[EmailStr]] = None
    team_id: Optional[uuid.UUID] = None
    user_id: Optional[uuid.UUID] = None
    date_range_days: Optional[int] = Field(None, ge=1, le=366)
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def _required_fields_not_null(self):
        return reject_explicit_nulls(
            self, ("name", "frequency", "hour", "recipient_emails", "date_range_days", "is_active")
        )

class ReportScheduleResponse(BaseModel):
    id: uuid.UUID
    name: str
    frequency: str
    day_of_week: Optional[int]
    day_of_month: Optional[int]
    hour: int
    recipient_emails: list[str]
    team_id: Optional[uuid.UUID]
    user_id: Optional[uuid.UUID]
    date_range_days: int
    is_active: bool
    created_by: Optional[uuid.UUID]
    last_run_at: Optional[datetime]
    next_run_at: Optional[datetime]
    created_at: datetime
    model_config = {"from_attributes": True}
