"""
Celery tasks for periodic background jobs (backup, inventory email).

Previously these ran via APScheduler embedded in the FastAPI lifespan, which
caused every job to fire once per uvicorn worker (--workers N → N executions).
Moving them to Celery Beat ensures a single dedicated scheduler process fires
each task exactly once per interval.

Each async task creates a FRESH SQLAlchemy engine with NullPool so that asyncpg
connections are never shared across asyncio.run() invocations. Each call to
asyncio.run() creates a new event loop; reusing pooled connections from the
previous loop causes asyncpg transport errors that silently kill the task.
NullPool opens and closes one connection per session, completely avoiding the
cross-loop pool problem.
"""
import asyncio
import logging

from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)


def _make_engine():
    """Create a fresh async engine with NullPool for use inside asyncio.run()."""
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool
    from app.config import settings
    return create_async_engine(settings.DATABASE_URL, poolclass=NullPool)


@celery_app.task(name="app.tasks.scheduled_tasks.run_backup_check")
def run_backup_check():
    asyncio.run(_run_backup_check_async())


async def _run_backup_check_async():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.services.backup_service import (
        BACKUP_LOCK_KEY,
        record_scheduled_backup_failure,
        run_scheduled_backup_check,
        update_heartbeat,
    )

    engine = _make_engine()
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    # Write heartbeat first so the UI can confirm Celery is alive, even if
    # the backup check itself fails later.
    try:
        async with SessionLocal.begin() as db:
            await update_heartbeat(db)
    except Exception as hb_exc:
        logger.warning("Could not update Celery heartbeat: %s", hb_exc)

    try:
        async with SessionLocal.begin() as db:
            # Advisory lock shared with the in-process scheduler loop in main.py.
            # Without it, both runners fire in the same minute, both pass the
            # dedup query before either commits, and two backups are created.
            got = await db.execute(
                text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": BACKUP_LOCK_KEY}
            )
            if not bool(got.scalar()):
                logger.info("Backup check: lock held by another process — skipping.")
                return
            await run_scheduled_backup_check(db)
    except Exception as exc:
        error_str = str(exc)
        logger.error("Scheduled backup check failed: %s", exc, exc_info=True)
        # Fresh session — the main transaction was rolled back.
        await record_scheduled_backup_failure(SessionLocal, error_str)
        raise
    finally:
        await engine.dispose()


@celery_app.task(name="app.tasks.scheduled_tasks.run_inventory_email_check")
def run_inventory_email_check():
    asyncio.run(_run_inventory_email_check_async())


async def _run_inventory_email_check_async():
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.services.inventory_service import run_due_inventory_schedules

    engine = _make_engine()
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with SessionLocal.begin() as db:
            await run_due_inventory_schedules(db)
    except Exception as exc:
        logger.error("Inventory email schedule check failed: %s", exc, exc_info=True)
        raise
    finally:
        await engine.dispose()
