"""
Backup service: create pg_dump snapshots, store metadata, restore, and prune old backups.
"""
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, unquote
from zoneinfo import ZoneInfo

_ISTANBUL = ZoneInfo("Europe/Istanbul")

from fastapi import HTTPException
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.backup_record import BackupRecord

logger = logging.getLogger(__name__)

BACKUP_DIR = "/app/backups"
_BACKUP_TYPE_MANUAL = "manual"
_BACKUP_TYPE_SCHEDULED = "scheduled"

_CHECK_LOG_KEY = "backup_check_log"
_CHECK_LOG_MAX = 30  # keep at most 30 entries
_HEARTBEAT_KEY = "backup_celery_heartbeat"

# Postgres advisory-lock key shared by every backup-check runner (the in-process
# scheduler loop in main.py AND the Celery task). Both must acquire this lock in
# their transaction before running the check, otherwise two runners that fire in
# the same minute both pass the dedup query and create duplicate backups.
BACKUP_LOCK_KEY = 943_100_001


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_db_url():
    raw = settings.DATABASE_URL.replace("+asyncpg", "")
    p = urlparse(raw)
    # urlparse does NOT percent-decode username/password — apply unquote so that
    # passwords containing URL-special characters (e.g. %40 → @) are passed
    # correctly to PGPASSWORD and pg_dump connects successfully.
    return {
        "host": p.hostname or "localhost",
        "port": str(p.port or 5432),
        "user": unquote(p.username) if p.username else "postgres",
        "password": unquote(p.password) if p.password else "",
        "dbname": (p.path or "").lstrip("/"),
    }


def _pg_env():
    conn = _parse_db_url()
    env = dict(os.environ)
    env["PGPASSWORD"] = conn["password"]
    return env, conn


async def _run(cmd: list[str], env: dict, stdin: bytes | None = None) -> tuple[bytes, bytes, int]:
    import asyncio
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    stdout, stderr = await proc.communicate(input=stdin)
    return stdout, stderr, proc.returncode


def _ensure_backup_dir():
    os.makedirs(BACKUP_DIR, exist_ok=True)


def _safe_filename(record_id: str, display_name: str) -> str:
    """Build a stable, injection-safe on-disk filename."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"backup_{ts}_{record_id[:8]}.sql"


def _file_path(filename: str) -> str:
    """Resolve and guard against path traversal."""
    base = os.path.realpath(BACKUP_DIR)
    full = os.path.realpath(os.path.join(base, filename))
    if not full.startswith(base + os.sep):
        raise HTTPException(status_code=400, detail="Geçersiz dosya adı.")
    return full


# ── Public API ────────────────────────────────────────────────────────────────

_UPLOAD_MAX_BYTES = 500 * 1024 * 1024   # 500 MB hard ceiling
_UPLOAD_MIN_BYTES = 50                   # trivially empty files rejected

# Core tables that every valid app dump must reference.
_EXPECTED_TABLES = ["users", "teams", "tasks", "work_logs"]


async def _append_check_log(
    db: AsyncSession,
    result: str,
    reason: str | None = None,
    detail: str | None = None,
) -> None:
    """Persist a backup check result to the rolling app_setting log (max 30 entries)."""
    import json
    from app.models.app_setting import AppSetting

    entry: dict = {"ts": datetime.now(timezone.utc).isoformat(), "result": result}
    if reason:
        entry["reason"] = reason
    if detail:
        entry["detail"] = detail

    row_result = await db.execute(select(AppSetting).where(AppSetting.key == _CHECK_LOG_KEY))
    row = row_result.scalar_one_or_none()
    if row:
        try:
            log_list = json.loads(row.value or "[]")
        except Exception:
            log_list = []
        log_list.insert(0, entry)
        row.value = json.dumps(log_list[:_CHECK_LOG_MAX], ensure_ascii=False)
    else:
        db.add(AppSetting(key=_CHECK_LOG_KEY, value=json.dumps([entry], ensure_ascii=False)))


async def get_check_log(db: AsyncSession) -> list:
    """Return the stored backup check log entries (newest first)."""
    import json
    from app.models.app_setting import AppSetting

    row_result = await db.execute(select(AppSetting).where(AppSetting.key == _CHECK_LOG_KEY))
    row = row_result.scalar_one_or_none()
    if not row or not row.value:
        return []
    try:
        return json.loads(row.value)
    except Exception:
        return []


async def update_heartbeat(db: AsyncSession) -> None:
    """Record that the Celery backup check task just ran."""
    from app.models.app_setting import AppSetting
    ts = datetime.now(timezone.utc).isoformat()
    row_result = await db.execute(select(AppSetting).where(AppSetting.key == _HEARTBEAT_KEY))
    row = row_result.scalar_one_or_none()
    if row:
        row.value = ts
    else:
        db.add(AppSetting(key=_HEARTBEAT_KEY, value=ts))


async def force_backup_now(db: AsyncSession) -> dict:
    """Immediately create a backup (recorded as "manual"), bypassing the
    time/dedup check. Used from the UI to test that the backup pipeline works
    independently of Celery; requires the schedule to be enabled.
    """
    schedule = await get_schedule(db)
    if schedule.get("backup_enabled", "false").lower() != "true":
        return {"result": "disabled", "message": "Otomatik yedekleme devre dışı. Önce etkinleştirin."}

    record = await create_backup(db, backup_type="manual", notes="Manuel tetikleme ile oluşturulan yedek")
    size_str = (
        f"{record.file_size / (1024 * 1024):.1f} MB"
        if record.file_size >= 1024 * 1024
        else f"{record.file_size / 1024:.0f} KB"
    )
    await _append_check_log(
        db, "success",
        detail=f"Manuel tetikleme: Yedek oluşturuldu ({size_str})."
    )
    return {"result": "success", "message": f"Yedek oluşturuldu ({size_str})."}


def validate_sql_backup(content: bytes) -> dict:
    """
    Inspect raw bytes to confirm they are a valid PostgreSQL plain-SQL dump
    that matches this application's schema.

    Returns {"valid": True} on success or {"valid": False, "error": "<reason>"}.
    All checks are defensive reads — the file is never executed.
    """
    if len(content) < _UPLOAD_MIN_BYTES:
        return {"valid": False, "error": "Dosya boş veya çok küçük."}

    if len(content) > _UPLOAD_MAX_BYTES:
        return {
            "valid": False,
            "error": f"Dosya boyutu {_UPLOAD_MAX_BYTES // (1024 * 1024)} MB sınırını aşıyor.",
        }

    # pg_dump --format=custom starts with the magic bytes "PGDMP"
    if content[:5] == b"PGDMP":
        return {
            "valid": False,
            "error": (
                "Binary (custom) pg_dump formatı desteklenmiyor. "
                "Lütfen pg_dump --format=plain ile üretilmiş .sql dosyası yükleyin."
            ),
        }

    # Plain-SQL dumps are UTF-8 text — reject binary blobs early
    try:
        # Inspect only the first 8 KB for the header check
        header = content[:8192].decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return {"valid": False, "error": "Dosya UTF-8 metin formatında değil; geçerli bir SQL dosyası olmalıdır."}

    # pg_dump always writes this comment in the first few lines
    if "PostgreSQL database dump" not in header:
        return {
            "valid": False,
            "error": (
                "Geçerli bir pg_dump çıktısı değil. "
                "Dosya başlığında 'PostgreSQL database dump' ifadesi bulunamadı."
            ),
        }

    # Scan a broader portion of the file for application-specific table names.
    # Use lowercase comparison; pg_dump quotes identifiers so we search both forms.
    scan = content[:200_000].decode("utf-8", errors="replace").lower()
    missing = [t for t in _EXPECTED_TABLES if t not in scan]
    if missing:
        return {
            "valid": False,
            "error": (
                f"Uygulama şemasıyla uyumsuz: şu tablolar bulunamadı: "
                f"{', '.join(missing)}. "
                f"Bu uygulama yedeği değil ya da farklı bir sürüme ait."
            ),
        }

    return {"valid": True}


async def save_uploaded_backup(
    db: AsyncSession,
    content: bytes,
    original_filename: str,
) -> BackupRecord:
    """Persist an already-validated upload to disk and create a BackupRecord."""
    _ensure_backup_dir()

    record_id = str(uuid.uuid4())
    filename = _safe_filename(record_id, "upload")
    file_path = os.path.join(BACKUP_DIR, filename)

    # Sanitise original filename for the display name (no path components)
    safe_orig = os.path.basename(original_filename)[:80]
    display_name = (
        f"upload_{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} ({safe_orig})"
    )

    with open(file_path, "wb") as f:
        f.write(content)

    record = BackupRecord(
        filename=filename,
        display_name=display_name,
        file_size=len(content),
        backup_type="uploaded",
        status="completed",
        notes=f"Yüklenen harici yedek: {safe_orig}",
    )
    db.add(record)
    await db.flush()
    await db.refresh(record)

    logger.info("Uploaded backup saved: %s (%.1f KB)", filename, len(content) / 1024)
    return record


async def create_backup(
    db: AsyncSession,
    backup_type: str = _BACKUP_TYPE_MANUAL,
    notes: str | None = None,
) -> BackupRecord:
    """Run pg_dump, persist the file, and write a BackupRecord."""
    _ensure_backup_dir()
    env, conn = _pg_env()

    record_id = str(uuid.uuid4())
    filename = _safe_filename(record_id, backup_type)
    file_path = os.path.join(BACKUP_DIR, filename)
    display_name = f"backup_{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} ({backup_type})"

    # pg_dump with --clean --if-exists so the .sql is self-contained for restore
    cmd = [
        "pg_dump",
        "-h", conn["host"], "-p", conn["port"], "-U", conn["user"], "-d", conn["dbname"],
        "--no-password", "--format=plain", "--no-owner", "--no-privileges",
        "--clean", "--if-exists",
    ]

    try:
        stdout, stderr, rc = await _run(cmd, env)
    except FileNotFoundError:
        raise HTTPException(status_code=501, detail="pg_dump binary not found in this environment.")

    if rc != 0:
        # Log stderr internally so operators can diagnose failures (not exposed to API).
        err_preview = stderr.decode("utf-8", errors="replace")[:500]
        logger.error("pg_dump failed (rc=%d): %s", rc, err_preview)
        raise HTTPException(status_code=500, detail="Veritabanı yedeği alınamadı.")

    # Write to disk
    with open(file_path, "wb") as f:
        f.write(stdout)

    file_size = len(stdout)

    record = BackupRecord(
        filename=filename,
        display_name=display_name,
        file_size=file_size,
        backup_type=backup_type,
        status="completed",
        notes=notes,
    )
    db.add(record)
    await db.flush()
    await db.refresh(record)

    # Prune old backups (keep last N per type or overall)
    await _prune_old_backups(db)

    logger.info("Backup created: %s (%.1f KB)", filename, file_size / 1024)
    return record


async def list_backups(db: AsyncSession) -> list[BackupRecord]:
    result = await db.execute(
        select(BackupRecord).order_by(BackupRecord.created_at.desc())
    )
    records = list(result.scalars().all())
    # Annotate with exists-on-disk status
    for r in records:
        try:
            fp = _file_path(r.filename)
            r._file_exists = os.path.exists(fp)  # type: ignore[attr-defined]
        except Exception:
            r._file_exists = False  # type: ignore[attr-defined]
    return records


async def get_backup_file(db: AsyncSession, backup_id: uuid.UUID) -> tuple[str, BackupRecord]:
    """Return (file_path, record). Raises 404 if not found."""
    result = await db.execute(select(BackupRecord).where(BackupRecord.id == backup_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="Yedek kaydı bulunamadı.")
    fp = _file_path(record.filename)
    if not os.path.exists(fp):
        raise HTTPException(status_code=404, detail="Yedek dosyası bulunamadı (disk'te mevcut değil).")
    return fp, record


async def restore_backup(db: AsyncSession, backup_id: uuid.UUID) -> dict:
    """Restore the database from a previously stored backup using psql."""
    fp, record = await get_backup_file(db, backup_id)
    env, conn = _pg_env()

    # Snapshot the info we need before closing the session
    display_name = record.display_name
    filename = record.filename

    # Check psql binary
    import shutil
    if not shutil.which("psql"):
        raise HTTPException(status_code=501, detail="psql binary not found in this environment.")

    # Read the backup SQL file
    with open(fp, "rb") as f:
        sql_bytes = f.read()

    # IMPORTANT: Commit and close the current session BEFORE running psql.
    # The pg_dump backup contains ALTER TABLE / DROP CONSTRAINT statements that
    # require exclusive locks. If our session stays open in a transaction it
    # will deadlock with those lock requests.
    await db.flush()
    await db.close()

    cmd = [
        "psql",
        "-h", conn["host"], "-p", conn["port"],
        "-U", conn["user"], "-d", conn["dbname"],
        "--no-password",
        "-v", "ON_ERROR_STOP=1",   # stop on first error
        "--single-transaction",     # atomic: all-or-nothing
    ]

    stdout, stderr, rc = await _run(cmd, env, stdin=sql_bytes)

    if rc != 0:
        err_preview = stderr.decode("utf-8", errors="replace")[:400]
        logger.error("psql restore failed (rc=%d): %s", rc, err_preview)
        raise HTTPException(
            status_code=500,
            detail="Restore başarısız oldu. Veritabanı değiştirilmedi (transaction rollback).",
        )

    logger.info("Database restored from backup: %s", filename)
    return {
        "message": f"'{display_name}' yedeğinden başarıyla geri yüklendi.",
        "backup_id": str(backup_id),
        "filename": filename,
    }


async def delete_backup(db: AsyncSession, backup_id: uuid.UUID) -> None:
    result = await db.execute(select(BackupRecord).where(BackupRecord.id == backup_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="Yedek kaydı bulunamadı.")

    # Delete file safely
    try:
        fp = _file_path(record.filename)
        if os.path.exists(fp):
            os.remove(fp)
    except Exception as exc:
        logger.warning("Could not delete backup file %s: %s", record.filename, exc)

    await db.delete(record)
    await db.flush()


async def _prune_old_backups(db: AsyncSession) -> None:
    """Delete oldest backup records (and files) beyond the retention count."""
    from app.models.app_setting import AppSetting
    result = await db.execute(
        select(AppSetting).where(AppSetting.key == "backup_retention_count")
    )
    setting = result.scalar_one_or_none()
    retention = int(setting.value) if setting and setting.value.isdigit() else 10

    # Retention counts usable backups only. Failed attempts used to count too,
    # so a pg_dump outage (one failed row per minute) could push every good
    # backup out on the next success. Failed rows are kept separately, capped.
    all_result = await db.execute(
        select(BackupRecord).order_by(BackupRecord.created_at.desc())
    )
    all_records = list(all_result.scalars().all())
    completed = [r for r in all_records if r.status == "completed"]
    failed = [r for r in all_records if r.status != "completed"]

    to_delete = completed[retention:] + failed[_FAILED_RECORDS_KEPT:]
    for rec in to_delete:
        try:
            fp = _file_path(rec.filename)
            if os.path.exists(fp):
                os.remove(fp)
        except Exception as exc:
            logger.warning("Prune: could not remove file %s: %s", rec.filename, exc)
        await db.delete(rec)

    if to_delete:
        logger.info("Pruned %d old backup(s)", len(to_delete))


# ── Schedule settings ─────────────────────────────────────────────────────────

_FAILED_RECORDS_KEPT = 20
_RETRY_AFTER_FAILURE = timedelta(minutes=15)


async def record_scheduled_backup_failure(session_factory, error_msg: str) -> None:
    """Record a failed scheduled run: a "failed" BackupRecord and a check-log
    entry. Both schedulers (in-process loop and Celery) call this after their
    transaction rolled back, so it opens its own session."""
    ts = datetime.now(timezone.utc)
    notes = "Zamanlanmış yedekleme başarısız oldu."
    if error_msg:
        notes += f" Hata: {error_msg[:400]}"
    try:
        async with session_factory() as db:
            db.add(BackupRecord(
                filename=f"failed_{ts.strftime('%Y%m%d_%H%M%S')}.sql",
                display_name=f"backup_{ts.strftime('%Y-%m-%d %H:%M')} (scheduled)",
                file_size=0,
                backup_type="scheduled",
                status="failed",
                notes=notes,
            ))
            await _append_check_log(db, "error", detail=f"Hata: {error_msg[:300]}")
            await db.commit()
    except Exception as save_exc:
        logger.warning("Could not record the failed scheduled backup: %s", save_exc)

SCHEDULE_KEYS = {
    "backup_enabled": "false",
    "backup_frequency": "daily",   # daily | weekly
    "backup_hour": "2",            # 0-23
    "backup_minute": "0",          # 0-59
    "backup_day_of_week": "0",     # 0=Mon … 6=Sun (for weekly)
    "backup_retention_count": "10",
}


async def get_schedule(db: AsyncSession) -> dict:
    from app.models.app_setting import AppSetting
    result = await db.execute(
        select(AppSetting).where(AppSetting.key.in_(SCHEDULE_KEYS.keys()))
    )
    rows = {r.key: r.value for r in result.scalars().all()}
    # Prefer the stored value when it is a non-empty string; fall back to the
    # module default if the DB row is missing OR if its value is NULL / empty.
    return {k: (rows.get(k) or v) for k, v in SCHEDULE_KEYS.items()}


async def get_next_run_info(db: AsyncSession) -> dict:
    """Return countdown to next scheduled backup and last attempt details."""
    from datetime import timedelta

    schedule = await get_schedule(db)
    is_enabled = schedule.get("backup_enabled", "false").lower() == "true"

    now = datetime.now(timezone.utc)
    now_local = now.astimezone(_ISTANBUL)

    backup_hour = int(schedule.get("backup_hour", "2"))
    backup_minute = int(schedule.get("backup_minute", "0"))
    frequency = schedule.get("backup_frequency", "daily")

    today_run = now_local.replace(hour=backup_hour, minute=backup_minute, second=0, microsecond=0)
    if today_run > now_local:
        next_run_local = today_run
    else:
        next_run_local = today_run + timedelta(days=1)

    if frequency == "weekly":
        backup_dow = int(schedule.get("backup_day_of_week", "0"))
        days_ahead = (backup_dow - now_local.weekday()) % 7
        candidate = now_local.replace(hour=backup_hour, minute=backup_minute, second=0, microsecond=0)
        if days_ahead == 0:
            next_run_local = candidate if candidate > now_local else candidate + timedelta(days=7)
        else:
            next_run_local = (now_local + timedelta(days=days_ahead)).replace(
                hour=backup_hour, minute=backup_minute, second=0, microsecond=0
            )

    seconds_until = max(0, int((next_run_local - now_local).total_seconds()))

    result = await db.execute(
        select(BackupRecord)
        .where(BackupRecord.backup_type == "scheduled")
        .order_by(BackupRecord.created_at.desc())
        .limit(1)
    )
    last = result.scalar_one_or_none()

    # Celery heartbeat — tells the UI if the Celery worker is alive
    from app.models.app_setting import AppSetting
    hb_result = await db.execute(select(AppSetting).where(AppSetting.key == _HEARTBEAT_KEY))
    hb_row = hb_result.scalar_one_or_none()

    return {
        "is_enabled": is_enabled,
        "next_run_at": next_run_local.isoformat() if is_enabled else None,
        "seconds_until_next": seconds_until if is_enabled else None,
        "last_backup_at": last.created_at.isoformat() if last else None,
        "last_backup_status": last.status if last else None,
        "last_backup_notes": last.notes if last else None,
        "last_celery_heartbeat": hb_row.value if hb_row else None,
    }


async def save_schedule(db: AsyncSession, data: dict) -> dict:
    from app.models.app_setting import AppSetting
    allowed = set(SCHEDULE_KEYS.keys())
    for key, value in data.items():
        if key not in allowed:
            continue
        result = await db.execute(select(AppSetting).where(AppSetting.key == key))
        row = result.scalar_one_or_none()
        if row:
            row.value = str(value)
        else:
            db.add(AppSetting(key=key, value=str(value)))
    await db.flush()
    return await get_schedule(db)


async def run_scheduled_backup_check(db: AsyncSession, now: datetime | None = None) -> bool:
    """
    Evaluate whether it is time to take a scheduled backup and, if so, take it.

    Returns True when a backup was created, False when skipped.
    The caller is responsible for committing the session afterwards.
    """
    schedule = await get_schedule(db)
    if schedule.get("backup_enabled", "false").lower() != "true":
        logger.info("Scheduled backup: disabled — skipping.")
        return False

    if now is None:
        now = datetime.now(timezone.utc)

    # Compare in Istanbul time so users configure hours in their local timezone
    now_local = now.astimezone(_ISTANBUL)
    backup_hour = int(schedule.get("backup_hour", "2"))
    backup_minute = int(schedule.get("backup_minute", "0"))
    frequency = schedule.get("backup_frequency", "daily")

    if not (0 <= backup_hour <= 23) or not (0 <= backup_minute <= 59):
        logger.warning(
            "Scheduled backup: invalid configured time %s:%s — skipping.",
            backup_hour, backup_minute,
        )
        return False

    # Run if the scheduled time has already passed today (catch-up: handles API restarts after configured time)
    today_run = now_local.replace(hour=backup_hour, minute=backup_minute, second=0, microsecond=0)
    if now_local < today_run:
        logger.info(
            "Scheduled backup: configured time %02d:%02d not yet reached (Istanbul time %02d:%02d) — skipping.",
            backup_hour, backup_minute, now_local.hour, now_local.minute,
        )
        return False

    _DOW_TR = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]

    if frequency == "weekly":
        backup_dow = int(schedule.get("backup_day_of_week", "0"))
        if now_local.weekday() != backup_dow:
            logger.info(
                "Scheduled backup: today Istanbul weekday %d ≠ configured weekday %d — skipping.",
                now_local.weekday(), backup_dow,
            )
            return False

    # Deduplication: skip only if a scheduled backup was already created today at or after
    # today's configured run time. This allows the scheduled run to proceed even when a
    # manual backup was taken earlier the same day.
    today_run_utc = today_run.astimezone(timezone.utc)
    result = await db.execute(
        select(BackupRecord)
        .where(BackupRecord.backup_type == "scheduled")
        .where(BackupRecord.status == "completed")
        .where(BackupRecord.created_at >= today_run_utc)
        .limit(1)
    )
    if result.scalar_one_or_none() is not None:
        logger.info("Scheduled backup: already ran today at or after the configured time — skipping.")
        return False

    # After a failure, wait before trying again instead of failing every minute.
    recent_failure = await db.execute(
        select(BackupRecord.id)
        .where(BackupRecord.backup_type == "scheduled")
        .where(BackupRecord.status == "failed")
        .where(BackupRecord.created_at >= now - _RETRY_AFTER_FAILURE)
        .limit(1)
    )
    if recent_failure.scalar_one_or_none() is not None:
        logger.info("Scheduled backup: last attempt failed less than %s ago — waiting.", _RETRY_AFTER_FAILURE)
        return False

    logger.info(
        "Running scheduled backup (frequency=%s, Istanbul hour=%d)…", frequency, backup_hour
    )
    record = await create_backup(db, backup_type="scheduled", notes="Otomatik zamanlı yedek")
    size_str = (
        f"{record.file_size / (1024 * 1024):.1f} MB"
        if record.file_size >= 1024 * 1024
        else f"{record.file_size / 1024:.0f} KB"
    )
    await _append_check_log(
        db, "success",
        detail=f"Yedek başarıyla oluşturuldu ({size_str})."
    )
    return True
