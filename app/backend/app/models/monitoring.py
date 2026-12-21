"""Independent Monitoring records; no foreign keys to other modules."""
import uuid
from datetime import datetime
from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base

class MonitoringTarget(Base):
    __tablename__ = 'monitoring_servers'
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    owner: Mapped[str] = mapped_column(String(255), nullable=False, default='')
    group_name: Mapped[str] = mapped_column(String(100), nullable=False, default='')
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=22)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    password_encrypted: Mapped[str | None] = mapped_column(Text)
    host_key: Mapped[str] = mapped_column(Text, default='', nullable=False)
    file_path: Mapped[str] = mapped_column(String(512), nullable=False, default='/pam/gui/netright/netright.properties')
    notes: Mapped[str] = mapped_column(Text, nullable=False, default='')
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSONB)
    changes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    samples: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
