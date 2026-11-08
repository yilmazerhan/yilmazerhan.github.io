import io
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from sqlalchemy import select, or_, func as sa_func, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.inventory import InventoryItem, InventoryEmailSchedule, InventoryGroup
from app.core.security import encrypt_field, decrypt_field
from app.core.exceptions import NotFoundError, ValidationError, ConflictError
from app.config import settings
from app.services.report_schedule_service import compute_next_run

logger = logging.getLogger(__name__)


# Mapping: plaintext field name → (encrypted column name, settings key attr)
_ENCRYPTED_FIELDS = {
    "password": "password_encrypted",
    "ssh_key": "ssh_key_encrypted",
    "access_key_id": "access_key_id_encrypted",
    "secret_access_key": "secret_access_key_encrypted",
}

_TYPE_ORDER = ["server", "database", "email_account", "cloud_account", "generic"]

_TYPE_TITLE = {
    "server": "Sunucular",
    "database": "Veritabanları",
    "email_account": "E-posta Hesapları",
    "cloud_account": "Bulut Hesapları",
    "generic": "Genel",
}

_TYPE_COLOR = {
    "server": "2563EB",
    "database": "7C3AED",
    "email_account": "D97706",
    "cloud_account": "EA580C",
    "generic": "4B5563",
}

_COMMON_TAIL_HEADERS = ["Sahip", "Grup", "Etiketler", "Notlar", "Aktif", "Oluşturulma"]

_TYPE_HEADERS: dict[str, list[str]] = {
    "server": [
        "ID", "Ad", "Açıklama", "Hostname", "IP Adresi", "Port",
        "Kullanıcı Adı", "Şifre", "SSH Anahtarı", "İşletim Sistemi",
    ] + _COMMON_TAIL_HEADERS,
    "database": [
        "ID", "Ad", "Açıklama", "Hostname", "IP Adresi", "Port",
        "Kullanıcı Adı", "Şifre", "Veritabanı Adı", "Veritabanı Türü",
    ] + _COMMON_TAIL_HEADERS,
    "email_account": [
        "ID", "Ad", "Açıklama", "E-posta Adresi", "Kullanıcı Adı", "Şifre",
        "SMTP Sunucusu", "SMTP Port", "IMAP Sunucusu", "IMAP Port",
    ] + _COMMON_TAIL_HEADERS,
    "cloud_account": [
        "ID", "Ad", "Açıklama", "Sağlayıcı", "Hesap ID", "Erişim Anahtarı", "Bölge",
    ] + _COMMON_TAIL_HEADERS,
    "generic": [
        "ID", "Ad", "Açıklama", "URL",
    ] + _COMMON_TAIL_HEADERS,
}


class InventoryService:
    def __init__(self, db: AsyncSession):
        self.db = db

    # ─── Item CRUD ────────────────────────────────────────────────────────────

    async def list_items(
        self,
        *,
        item_type: Optional[str] = None,
        search: Optional[str] = None,
        tags: Optional[list[str]] = None,
        is_active: Optional[bool] = None,
        group_id: Optional[uuid.UUID] = None,
        skip: int = 0,
        limit: int = 200,
    ) -> list[InventoryItem]:
        q = select(InventoryItem).options(selectinload(InventoryItem.group))

        if item_type:
            q = q.where(InventoryItem.item_type == item_type)
        if search:
            _safe = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            term = f"%{_safe}%"
            q = q.where(
                or_(
                    InventoryItem.display_name.ilike(term),
                    InventoryItem.hostname.ilike(term),
                    InventoryItem.ip_address.ilike(term),
                    InventoryItem.email_address.ilike(term),
                    InventoryItem.description.ilike(term),
                    InventoryItem.owner.ilike(term),
                )
            )
        if tags:
            for tag in tags:
                q = q.where(InventoryItem.tags.contains([tag]))
        if is_active is not None:
            q = q.where(InventoryItem.is_active == is_active)
        if group_id is not None:
            q = q.where(InventoryItem.group_id == group_id)

        q = q.order_by(InventoryItem.display_name).offset(skip).limit(limit)
        result = await self.db.execute(q)
        return list(result.scalars().all())

    async def get_item(self, item_id: uuid.UUID) -> InventoryItem:
        result = await self.db.execute(
            select(InventoryItem)
            .options(selectinload(InventoryItem.group))
            .where(InventoryItem.id == item_id)
        )
        item = result.scalar_one_or_none()
        if not item:
            raise NotFoundError("Envanter öğesi")
        return item

    async def create_item(
        self, data: dict, created_by: uuid.UUID
    ) -> InventoryItem:
        """Create an inventory item, encrypting sensitive fields."""
        kwargs = {k: v for k, v in data.items() if k not in _ENCRYPTED_FIELDS and v is not None}
        kwargs["created_by"] = created_by
        kwargs["updated_by"] = created_by

        item = InventoryItem(**kwargs)

        key = settings.INVENTORY_ENCRYPTION_KEY
        for plain_field, enc_col in _ENCRYPTED_FIELDS.items():
            plaintext = data.get(plain_field)
            if plaintext:
                if not key:
                    raise ValidationError("INVENTORY_ENCRYPTION_KEY yapılandırılmamış.")
                setattr(item, enc_col, encrypt_field(plaintext, key))

        self.db.add(item)
        await self.db.flush()
        # Re-query to load the group relationship via selectinload.
        return await self.get_item(item.id)

    async def update_item(
        self, item_id: uuid.UUID, data: dict, updated_by: uuid.UUID
    ) -> InventoryItem:
        item = await self.get_item(item_id)

        key = settings.INVENTORY_ENCRYPTION_KEY
        for field, value in data.items():
            if field == "group_id":
                # Allow explicit None to remove item from its group.
                setattr(item, "group_id", value)
                continue
            if value is None:
                continue
            if field in _ENCRYPTED_FIELDS:
                if not key:
                    raise ValidationError("INVENTORY_ENCRYPTION_KEY yapılandırılmamış.")
                setattr(item, _ENCRYPTED_FIELDS[field], encrypt_field(value, key))
            else:
                setattr(item, field, value)

        item.updated_by = updated_by
        await self.db.flush()
        return await self.get_item(item_id)

    # ─── Group CRUD ───────────────────────────────────────────────────────────

    async def list_groups(self) -> list[dict]:
        groups_result = await self.db.execute(
            select(InventoryGroup).order_by(InventoryGroup.name)
        )
        groups = list(groups_result.scalars().all())

        # Fetch item counts in a single query
        counts_result = await self.db.execute(
            select(InventoryItem.group_id, sa_func.count(InventoryItem.id).label("cnt"))
            .where(InventoryItem.group_id.isnot(None))
            .group_by(InventoryItem.group_id)
        )
        count_map: dict[uuid.UUID, int] = {row.group_id: row.cnt for row in counts_result}

        return [
            {
                "id": g.id,
                "name": g.name,
                "description": g.description,
                "group_type": g.group_type,
                "color": g.color,
                "item_count": count_map.get(g.id, 0),
                "created_at": g.created_at,
                "updated_at": g.updated_at,
            }
            for g in groups
        ]

    async def get_group(self, group_id: uuid.UUID) -> InventoryGroup:
        result = await self.db.execute(
            select(InventoryGroup).where(InventoryGroup.id == group_id)
        )
        group = result.scalar_one_or_none()
        if not group:
            raise NotFoundError("Grup")
        return group

    async def create_group(
        self, data: "InventoryGroupCreate", created_by: uuid.UUID
    ) -> dict:
        existing = await self.db.execute(
            select(InventoryGroup).where(InventoryGroup.name == data.name)
        )
        if existing.scalar_one_or_none():
            raise ConflictError("Bu isimde bir grup zaten mevcut.")

        group = InventoryGroup(
            name=data.name,
            description=data.description,
            group_type=data.group_type,
            color=data.color,
            created_by=created_by,
        )
        self.db.add(group)
        await self.db.flush()
        await self.db.refresh(group)
        return {"id": group.id, "name": group.name, "description": group.description,
                "group_type": group.group_type, "color": group.color, "item_count": 0,
                "created_at": group.created_at, "updated_at": group.updated_at}

    async def update_group(
        self, group_id: uuid.UUID, data: "InventoryGroupUpdate"
    ) -> dict:
        group = await self.get_group(group_id)

        if data.name is not None and data.name != group.name:
            existing = await self.db.execute(
                select(InventoryGroup).where(InventoryGroup.name == data.name)
            )
            if existing.scalar_one_or_none():
                raise ConflictError("Bu isimde bir grup zaten mevcut.")
            group.name = data.name
        if data.description is not None:
            group.description = data.description
        if data.group_type is not None:
            group.group_type = data.group_type
        if data.color is not None:
            group.color = data.color

        await self.db.flush()
        await self.db.refresh(group)

        count_result = await self.db.execute(
            select(sa_func.count(InventoryItem.id)).where(InventoryItem.group_id == group_id)
        )
        item_count = count_result.scalar_one()
        return {"id": group.id, "name": group.name, "description": group.description,
                "group_type": group.group_type, "color": group.color, "item_count": item_count,
                "created_at": group.created_at, "updated_at": group.updated_at}

    async def delete_group(self, group_id: uuid.UUID) -> None:
        group = await self.get_group(group_id)
        await self.db.delete(group)
        await self.db.flush()

    async def assign_items_to_group(
        self, group_id: Optional[uuid.UUID], item_ids: list[uuid.UUID]
    ) -> int:
        if group_id is not None:
            await self.get_group(group_id)  # raises NotFoundError if missing

        result = await self.db.execute(
            sa_update(InventoryItem)
            .where(InventoryItem.id.in_(item_ids))
            .values(group_id=group_id)
        )
        await self.db.flush()
        return result.rowcount

    async def delete_item(self, item_id: uuid.UUID) -> None:
        item = await self.get_item(item_id)
        await self.db.delete(item)
        await self.db.flush()

    async def reveal_field(self, item_id: uuid.UUID, field_name: str) -> str:
        """Decrypt and return a single sensitive field value."""
        if field_name not in _ENCRYPTED_FIELDS:
            raise ValidationError(f"Geçersiz alan: {field_name}")

        item = await self.get_item(item_id)
        enc_col = _ENCRYPTED_FIELDS[field_name]
        encrypted = getattr(item, enc_col)
        if not encrypted:
            raise ValidationError("Bu alan için kayıtlı veri bulunamadı.")

        key = settings.INVENTORY_ENCRYPTION_KEY
        if not key:
            raise ValidationError("INVENTORY_ENCRYPTION_KEY yapılandırılmamış.")
        return decrypt_field(encrypted, key)

    # ─── Export ───────────────────────────────────────────────────────────────

    async def export_excel(self, item_type: Optional[str] = None) -> bytes:
        """Generate a grouped Excel file — one sheet per item type + summary sheet."""
        from collections import defaultdict
        items = await self.list_items(item_type=item_type, limit=10000)

        by_type: dict[str, list] = defaultdict(list)
        for item in items:
            by_type[item.item_type].append(item)

        wb = openpyxl.Workbook()
        wb.remove(wb.active)  # remove default empty sheet

        # ── Summary sheet ────────────────────────────────────────────────────
        ws_sum = wb.create_sheet("Özet")
        ws_sum["A1"] = "Envanter Özeti"
        ws_sum["A1"].font = Font(bold=True, size=14, color="1E293B")
        ws_sum.merge_cells("A1:E1")

        ws_sum["A2"] = f"Oluşturulma: {datetime.now(timezone.utc).strftime('%d.%m.%Y %H:%M')} UTC"
        ws_sum["A2"].font = Font(italic=True, color="6B7280", size=10)
        ws_sum.merge_cells("A2:E2")

        dark_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        dark_font = Font(color="FFFFFF", bold=True)
        center = Alignment(horizontal="center")

        for col_idx, hdr in enumerate(["Tür", "Toplam", "Aktif", "Pasif", "Sayfa Adı"], start=1):
            cell = ws_sum.cell(row=4, column=col_idx, value=hdr)
            cell.fill = dark_fill
            cell.font = dark_font
            cell.alignment = center

        grand = [0, 0, 0]
        types_written = [tp for tp in _TYPE_ORDER if by_type.get(tp) and (item_type is None or tp == item_type)]

        for row_offset, tp in enumerate(types_written, start=1):
            type_items = by_type[tp]
            active = sum(1 for i in type_items if i.is_active)
            inactive = len(type_items) - active
            grand[0] += len(type_items); grand[1] += active; grand[2] += inactive

            tp_fill = PatternFill(start_color=_TYPE_COLOR[tp], end_color=_TYPE_COLOR[tp], fill_type="solid")
            r = 4 + row_offset
            c1 = ws_sum.cell(row=r, column=1, value=_TYPE_TITLE[tp])
            c1.fill = tp_fill; c1.font = Font(color="FFFFFF", bold=True)
            ws_sum.cell(row=r, column=2, value=len(type_items)).alignment = center
            ws_sum.cell(row=r, column=3, value=active).font = Font(color="16A34A", bold=True)
            c4 = ws_sum.cell(row=r, column=4, value=inactive)
            c4.font = Font(color="DC2626", bold=True) if inactive else Font(color="6B7280")
            ws_sum.cell(row=r, column=5, value=_TYPE_TITLE[tp]).alignment = center

        total_row = 4 + len(types_written) + 2
        ws_sum.cell(row=total_row, column=1, value="TOPLAM").font = Font(bold=True, size=11)
        ws_sum.cell(row=total_row, column=2, value=grand[0]).font = Font(bold=True, size=11)
        c3 = ws_sum.cell(row=total_row, column=3, value=grand[1])
        c3.font = Font(bold=True, color="16A34A", size=11)
        c4 = ws_sum.cell(row=total_row, column=4, value=grand[2])
        c4.font = Font(bold=True, color="DC2626" if grand[2] else "6B7280", size=11)

        ws_sum.column_dimensions["A"].width = 26
        for col in "BCDE":
            ws_sum.column_dimensions[col].width = 14

        # ── Per-type sheets ──────────────────────────────────────────────────
        for tp in _TYPE_ORDER:
            type_items = by_type.get(tp, [])
            if not type_items or (item_type and tp != item_type):
                continue

            ws = wb.create_sheet(_TYPE_TITLE[tp])
            try:
                ws.sheet_properties.tabColor = _TYPE_COLOR[tp]
            except Exception:
                pass

            tp_fill = PatternFill(start_color=_TYPE_COLOR[tp], end_color=_TYPE_COLOR[tp], fill_type="solid")
            hdr_font = Font(color="FFFFFF", bold=True)

            for col_idx, hdr in enumerate(_TYPE_HEADERS[tp], start=1):
                cell = ws.cell(row=1, column=col_idx, value=hdr)
                cell.fill = tp_fill
                cell.font = hdr_font
                cell.alignment = center

            for row_idx, item in enumerate(type_items, start=2):
                for col_idx, value in enumerate(_item_to_typed_row(item), start=1):
                    ws.cell(row=row_idx, column=col_idx, value=value)

            for col in ws.columns:
                max_len = max(len(str(cell.value or "")) for cell in col)
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 50)

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf.read()

    async def export_csv(self, item_type: Optional[str] = None) -> str:
        """Generate grouped CSV — each item type has its own header row, sections separated by blank lines."""
        import csv as _csv
        from collections import defaultdict
        items = await self.list_items(item_type=item_type, limit=10000)

        by_type: dict[str, list] = defaultdict(list)
        for item in items:
            by_type[item.item_type].append(item)

        output = io.StringIO()
        writer = _csv.writer(output)

        types_to_write = [
            tp for tp in _TYPE_ORDER
            if by_type.get(tp) and (item_type is None or tp == item_type)
        ]

        for section_idx, tp in enumerate(types_to_write):
            type_items = by_type[tp]
            if section_idx > 0:
                writer.writerow([])  # blank line between sections

            writer.writerow([f"=== {_TYPE_TITLE[tp]} ({len(type_items)}) ==="])
            writer.writerow(_TYPE_HEADERS[tp])
            for item in type_items:
                writer.writerow(_item_to_typed_row(item))

        return output.getvalue()

    async def export_excel_visible(self, item_type: Optional[str] = None) -> bytes:
        """Export only the visible table columns as a single-sheet Excel file."""
        items = await self.list_items(item_type=item_type, limit=10000)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Envanter"

        dark_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        dark_font = Font(color="FFFFFF", bold=True)
        center = Alignment(horizontal="center")

        for col_idx, hdr in enumerate(_VISIBLE_HEADERS, start=1):
            cell = ws.cell(row=1, column=col_idx, value=hdr)
            cell.fill = dark_fill
            cell.font = dark_font
            cell.alignment = center

        for row_idx, item in enumerate(items, start=2):
            for col_idx, value in enumerate(_item_to_visible_row(item), start=1):
                ws.cell(row=row_idx, column=col_idx, value=value)

        for col in ws.columns:
            max_len = max(len(str(cell.value or "")) for cell in col)
            ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 50)

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf.read()

    async def export_csv_visible(self, item_type: Optional[str] = None) -> str:
        """Export only the visible table columns as CSV."""
        import csv as _csv
        items = await self.list_items(item_type=item_type, limit=10000)

        output = io.StringIO()
        writer = _csv.writer(output)
        writer.writerow(_VISIBLE_HEADERS)
        for item in items:
            writer.writerow(_item_to_visible_row(item))
        return output.getvalue()

    # ─── Email Schedules ─────────────────────────────────────────────────────

    async def list_schedules(self) -> list[InventoryEmailSchedule]:
        result = await self.db.execute(
            select(InventoryEmailSchedule).order_by(InventoryEmailSchedule.created_at)
        )
        return list(result.scalars().all())

    async def get_schedule(self, schedule_id: uuid.UUID) -> InventoryEmailSchedule:
        result = await self.db.execute(
            select(InventoryEmailSchedule).where(InventoryEmailSchedule.id == schedule_id)
        )
        sch = result.scalar_one_or_none()
        if not sch:
            raise NotFoundError("Zamanlama")
        return sch

    async def create_schedule(
        self, data: dict, created_by: uuid.UUID
    ) -> InventoryEmailSchedule:
        sch = InventoryEmailSchedule(
            **data,
            created_by=created_by,
            next_run_at=compute_next_run(
                data["frequency"],
                data.get("day_of_week"),
                data.get("day_of_month"),
                data.get("hour", 8),
            ),
        )
        self.db.add(sch)
        await self.db.flush()
        await self.db.refresh(sch)
        return sch

    async def update_schedule(
        self, schedule_id: uuid.UUID, data: dict
    ) -> InventoryEmailSchedule:
        sch = await self.get_schedule(schedule_id)
        for field, value in data.items():
            setattr(sch, field, value)
        # Recompute next run
        sch.next_run_at = compute_next_run(
            sch.frequency, sch.day_of_week, sch.day_of_month, sch.hour
        )
        await self.db.flush()
        await self.db.refresh(sch)
        return sch

    async def delete_schedule(self, schedule_id: uuid.UUID) -> None:
        sch = await self.get_schedule(schedule_id)
        await self.db.delete(sch)
        await self.db.flush()

    async def send_now(self, schedule_id: uuid.UUID) -> int:
        """Manually trigger an inventory email schedule."""
        # Row lock: the scheduler claims due rows with SKIP LOCKED, so it cannot
        # send this schedule at the same moment.
        await self.db.execute(
            select(InventoryEmailSchedule.id).where(InventoryEmailSchedule.id == schedule_id).with_for_update()
        )
        sch = await self.get_schedule(schedule_id)
        sch.last_run_at = datetime.now(timezone.utc)
        sch.next_run_at = compute_next_run(
            sch.frequency, sch.day_of_week, sch.day_of_month, sch.hour
        )
        await self.db.flush()
        return await _send_inventory_email(self.db, sch)


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _item_to_visible_row(item: InventoryItem) -> list:
    """Return the 'visible columns' row — matches what the UI table shows."""
    group_name = item.group.name if item.group else ""
    tags = ", ".join(item.tags) if item.tags else ""

    t = item.item_type
    if t == "server" or t == "database":
        host_account = item.hostname or item.ip_address or ""
    elif t == "email_account":
        host_account = item.email_address or ""
    elif t == "cloud_account":
        host_account = f"{item.provider or ''} / {item.account_id or ''}"
    else:
        host_account = item.url or ""

    return [
        item.display_name,
        t,
        host_account,
        item.username or "",
        item.owner or "",
        tags,
        group_name,
        item.notes or "",
        "Evet" if item.is_active else "Hayır",
    ]


_VISIBLE_HEADERS = ["Ad", "Tür", "Host / Hesap", "Kullanıcı Adı", "Sahip", "Etiketler", "Grup", "Notlar", "Aktif"]


def _item_to_typed_row(item: InventoryItem) -> list:
    """Return a type-specific row matching _TYPE_HEADERS[item.item_type]."""
    group_name = item.group.name if item.group else ""
    tags = ", ".join(item.tags) if item.tags else ""
    tail = [item.owner or "", group_name, tags, item.notes or "", "Evet" if item.is_active else "Hayır",
            item.created_at.strftime("%Y-%m-%d %H:%M") if item.created_at else ""]

    t = item.item_type
    if t == "server":
        return [
            str(item.id), item.display_name, item.description or "",
            item.hostname or "", item.ip_address or "", item.port or "",
            item.username or "",
            "Var" if item.password_encrypted else "Yok",
            "Var" if item.ssh_key_encrypted else "Yok",
            item.operating_system or "",
        ] + tail
    elif t == "database":
        return [
            str(item.id), item.display_name, item.description or "",
            item.hostname or "", item.ip_address or "", item.port or "",
            item.username or "",
            "Var" if item.password_encrypted else "Yok",
            item.database_name or "", item.database_type or "",
        ] + tail
    elif t == "email_account":
        return [
            str(item.id), item.display_name, item.description or "",
            item.email_address or "", item.username or "",
            "Var" if item.password_encrypted else "Yok",
            item.smtp_host or "", item.smtp_port or "",
            item.imap_host or "", item.imap_port or "",
        ] + tail
    elif t == "cloud_account":
        return [
            str(item.id), item.display_name, item.description or "",
            item.provider or "", item.account_id or "",
            "Var" if item.access_key_id_encrypted else "Yok",
            item.region or "",
        ] + tail
    else:  # generic
        return [
            str(item.id), item.display_name, item.description or "",
            item.url or "",
        ] + tail


_TEAMS_LABELS = {
    "server": "Sunucular",
    "database": "Veritabanları",
    "email_account": "E-posta Hesapları",
    "cloud_account": "Bulut Hesapları",
    "generic": "Genel",
}

_TEAMS_ICONS = {
    "server": "🖥️",
    "database": "💾",
    "email_account": "📧",
    "cloud_account": "☁️",
    "generic": "📦",
}


def _item_detail_text(item: InventoryItem) -> str:
    """Return display_name plus the most useful identifying fields for an item."""
    parts: list[str] = [item.display_name]
    t = item.item_type
    if t == "server":
        if item.hostname:
            parts.append(item.hostname)
        if item.ip_address:
            parts.append(item.ip_address)
        if item.operating_system:
            parts.append(item.operating_system)
    elif t == "database":
        if item.database_type:
            parts.append(item.database_type)
        if item.hostname:
            parts.append(item.hostname)
        if item.database_name:
            parts.append(item.database_name)
    elif t == "email_account":
        if item.email_address and item.email_address != item.display_name:
            parts.append(item.email_address)
        if item.smtp_host:
            parts.append(item.smtp_host)
    elif t == "cloud_account":
        if item.provider:
            parts.append(item.provider)
        if item.region:
            parts.append(item.region)
    elif t == "generic":
        if item.url:
            parts.append(item.url[:80])
    return " | ".join(parts)


def _build_teams_inventory_card(
    title: str,
    today_str: str,
    by_type: dict,
    total: int,
) -> dict:
    """Return a rich Adaptive Card payload for the inventory report."""
    body: list[dict] = []

    # ── Header ──────────────────────────────────────────────────────────────
    body.append({
        "type": "TextBlock",
        "text": title,
        "size": "Large",
        "weight": "Bolder",
        "color": "Accent",
        "wrap": True,
    })
    body.append({
        "type": "TextBlock",
        "text": f"🗓️ {today_str}",
        "size": "Small",
        "isSubtle": True,
        "spacing": "None",
    })

    # ── Summary FactSet ──────────────────────────────────────────────────────
    facts: list[dict] = []
    for t in _TYPE_ORDER:
        items_of_type = by_type.get(t, [])
        if items_of_type:
            facts.append({
                "title": f"{_TEAMS_ICONS[t]} {_TEAMS_LABELS[t]}",
                "value": str(len(items_of_type)),
            })
    facts.append({"title": "📊 Toplam", "value": str(total)})
    body.append({
        "type": "FactSet",
        "facts": facts,
        "separator": True,
        "spacing": "Medium",
    })

    # ── Per-type item sections ───────────────────────────────────────────────
    for t in _TYPE_ORDER:
        items_of_type = by_type.get(t, [])
        if not items_of_type:
            continue

        body.append({
            "type": "TextBlock",
            "text": f"{_TEAMS_ICONS[t]} {_TEAMS_LABELS[t]} ({len(items_of_type)})",
            "weight": "Bolder",
            "size": "Small",
            "separator": True,
            "spacing": "Medium",
            "wrap": True,
        })

        item_lines = [f"• {_item_detail_text(item)}" for item in items_of_type[:50]]
        if len(items_of_type) > 50:
            item_lines.append(f"… ve {len(items_of_type) - 50} öğe daha")

        body.append({
            "type": "TextBlock",
            "text": "\n".join(item_lines),
            "wrap": True,
            "size": "Small",
            "spacing": "Small",
            "isSubtle": False,
        })

    return {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "contentUrl": None,
            "content": {
                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "type": "AdaptiveCard",
                "version": "1.4",
                "body": body,
            },
        }],
    }


async def _send_inventory_email(db: AsyncSession, schedule: InventoryEmailSchedule) -> int:
    """Generate Excel and send to all schedule recipients. Returns count of sent emails."""
    import logging as _logging
    _logger = _logging.getLogger(__name__)

    sent = 0

    # ── Email sending ────────────────────────────────────────────────────────
    if schedule.recipient_emails:
        from app.models.email_config import SmtpConfig

        smtp_result = await db.execute(
            select(SmtpConfig).where(SmtpConfig.is_active == True)
            .order_by(SmtpConfig.updated_at.desc())
            .limit(1)
        )
        smtp = smtp_result.scalar_one_or_none()

        if not smtp:
            _logger.warning("inventory email: no active SMTP config — skipping email for schedule '%s'", schedule.name)
        else:
            svc = InventoryService(db)
            excel_bytes = await svc.export_excel()

            try:
                import asyncio
                import smtplib
                from email.mime.multipart import MIMEMultipart
                from email.mime.text import MIMEText
                from email.mime.base import MIMEBase
                from email import encoders
                from app.core.security import decrypt_field as _dec
                from app.config import settings as _s

                smtp_password = _dec(smtp.password_encrypted, _s.SMTP_ENCRYPTION_KEY)
                host, port = smtp.host, smtp.port
                use_tls, use_ssl = bool(smtp.use_tls), bool(getattr(smtp, "use_ssl", False))
                username, from_email, from_name = smtp.username, smtp.from_email, smtp.from_name
                today_str_file = datetime.now(timezone.utc).strftime("%Y%m%d")

                def _send_one(recipient: str) -> None:
                    import ssl as _ssl
                    msg = MIMEMultipart()
                    msg["From"] = f"{from_name} <{from_email}>"
                    msg["To"] = recipient
                    msg["Subject"] = f"Envanter Raporu — {schedule.name}"
                    msg.attach(MIMEText("Ekte envanter raporu yer almaktadır.\n", "plain", "utf-8"))
                    part = MIMEBase("application", "octet-stream")
                    part.set_payload(excel_bytes)
                    encoders.encode_base64(part)
                    part.add_header(
                        "Content-Disposition",
                        f'attachment; filename="inventory_{today_str_file}.xlsx"',
                    )
                    msg.attach(part)
                    _ctx = _ssl.create_default_context()
                    if use_ssl:
                        server = smtplib.SMTP_SSL(host, port, context=_ctx, timeout=15)
                    elif use_tls:
                        server = smtplib.SMTP(host, port, timeout=15)
                        server.ehlo()
                        server.starttls(context=_ctx)
                        server.ehlo()
                    else:
                        server = smtplib.SMTP(host, port, timeout=15)
                        server.ehlo()
                    try:
                        server.login(username, smtp_password)
                        server.sendmail(from_email, recipient, msg.as_string())
                    finally:
                        server.quit()

                for recipient in schedule.recipient_emails:
                    try:
                        await asyncio.to_thread(_send_one, recipient)
                        sent += 1
                    except Exception as _e:
                        _logger.error("inventory email: failed to send to %s: %s", recipient, _e)
            except Exception as _e:
                _logger.error("inventory email: unexpected error for schedule '%s': %s", schedule.name, _e, exc_info=True)

    # ── Teams message with actual inventory content ──────────────────────────
    if schedule.teams_webhook_id:
        try:
            from app.services.teams_service import TeamsService
            teams_svc = TeamsService(db)
            today_str = datetime.now(timezone.utc).strftime("%d.%m.%Y")

            inv_svc = InventoryService(db)
            items = await inv_svc.list_items(is_active=True, limit=10000)
            by_type: dict[str, list] = {t: [] for t in _TYPE_ORDER}
            for _item in items:
                if _item.item_type in by_type:
                    by_type[_item.item_type].append(_item)
            total = sum(len(v) for v in by_type.values())

            payload = _build_teams_inventory_card(
                title=f"Envanter Raporu — {schedule.name}",
                today_str=today_str,
                by_type=by_type,
                total=total,
            )
            await teams_svc.send_payload(schedule.teams_webhook_id, payload)
        except Exception as _te:
            _logger.error("inventory Teams message failed for schedule '%s': %s", schedule.name, _te)

    return sent


async def run_due_inventory_schedules(db: AsyncSession) -> None:
    """Send emails for any inventory schedules whose next_run_at has passed.

    Called by the in-process scheduler loop (and the Celery Beat task).  Each
    due row is claimed with FOR UPDATE SKIP LOCKED so two concurrent runners
    (uvicorn worker + Celery) never send the same schedule twice.
    """
    from datetime import timezone as _tz
    now = datetime.now(_tz.utc)
    result = await db.execute(
        select(InventoryEmailSchedule)
        .where(
            InventoryEmailSchedule.is_active == True,
            InventoryEmailSchedule.next_run_at.isnot(None),
            InventoryEmailSchedule.next_run_at <= now,
        )
        .with_for_update(skip_locked=True)
    )
    schedules = list(result.scalars().all())

    for sch in schedules:
        # Advance the schedule first so a send failure cannot cause a resend
        # storm on the next tick.
        sch.last_run_at = now
        sch.next_run_at = compute_next_run(
            sch.frequency, sch.day_of_week, sch.day_of_month, sch.hour
        )
        await db.flush()
        try:
            # Its own savepoint: a database error while building one mail used to
            # roll back every advance in the batch after the mails had gone out,
            # so they were sent again on the next tick.
            async with db.begin_nested():
                await _send_inventory_email(db, sch)
        except Exception as exc:
            logger.error("Inventory schedule '%s' failed: %s", sch.name, exc)

    if schedules:
        await db.flush()
