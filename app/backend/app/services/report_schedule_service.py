import calendar
import logging
from datetime import datetime, date, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload

_ISTANBUL = ZoneInfo("Europe/Istanbul")
logger = logging.getLogger(__name__)


def _at_istanbul_hour(d: date, h: int) -> datetime:
    """Return a UTC-aware datetime representing date d at hour h in Istanbul time."""
    naive = datetime(d.year, d.month, d.day, h, 0, 0)
    return naive.replace(tzinfo=_ISTANBUL).astimezone(timezone.utc)


def compute_next_run(
    frequency: str,
    day_of_week: Optional[int],
    day_of_month: Optional[int],
    hour: int,
) -> Optional[datetime]:
    """Compute next run datetime (UTC-aware) for a schedule whose hour is in Istanbul time."""
    now = datetime.now(timezone.utc)
    now_local = now.astimezone(_ISTANBUL)
    today = now_local.date()

    if frequency == "daily":
        candidate = _at_istanbul_hour(today, hour)
        if now < candidate:
            return candidate
        return _at_istanbul_hour(today + timedelta(days=1), hour)

    elif frequency == "weekly":
        dow = day_of_week if day_of_week is not None else 0  # 0=Monday
        days_ahead = (dow - today.weekday()) % 7
        candidate = _at_istanbul_hour(today + timedelta(days=days_ahead), hour)
        if candidate <= now:
            candidate = _at_istanbul_hour(today + timedelta(days=days_ahead + 7), hour)
        return candidate

    elif frequency == "monthly":
        dom = day_of_month if day_of_month is not None else 1

        def in_month(year: int, month: int) -> datetime:
            # Day 29-31 in a shorter month means its last day (31 → Feb 28,
            # Nov 30), not the 1st of the month after or a skipped month.
            return _at_istanbul_hour(date(year, month, min(dom, calendar.monthrange(year, month)[1])), hour)

        candidate = in_month(today.year, today.month)
        if candidate > now:
            return candidate
        year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        return in_month(year, month)

    return None


async def generate_and_send_report(db: AsyncSession, schedule) -> int:
    """Generate work log CSV report and send to recipients. Returns count of emails attempted."""
    from app.models.worklog import WorkLog
    import csv
    import io

    end_date = date.today()
    start_date = end_date - timedelta(days=schedule.date_range_days)

    # Build query
    q = (
        select(WorkLog)
        .options(
            selectinload(WorkLog.work_type),
            selectinload(WorkLog.user),
        )
        .where(
            WorkLog.log_date >= start_date,
            WorkLog.log_date <= end_date,
        )
        .order_by(WorkLog.log_date.desc())
    )

    if schedule.user_id:
        q = q.where(WorkLog.user_id == schedule.user_id)
    elif schedule.team_id:
        # Filter by team members via the user_teams junction table (authoritative).
        # users.team_id is only a "primary team" pointer and diverges from real
        # membership, so a multi-team user's worklogs were mailed to one team's
        # recipient list and silently omitted from the other's.
        from app.models.user_team import user_teams
        team_members = await db.execute(
            select(user_teams.c.user_id).where(user_teams.c.team_id == schedule.team_id)
        )
        member_ids = [r[0] for r in team_members.all()]
        if member_ids:
            q = q.where(WorkLog.user_id.in_(member_ids))

    result = await db.execute(q)
    logs = result.scalars().all()

    # Generate CSV
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Date", "User", "Work Type", "Duration (h)", "Description"])
    for log in logs:
        writer.writerow([
            log.log_date.isoformat(),
            log.user.full_name if log.user else "",
            log.work_type.name if log.work_type else "",
            float(log.duration_hours),
            log.description,
        ])
    csv_content = output.getvalue()

    # The same SMTP configuration every other sender uses (newest active one).
    from app.services.email_service import EmailService
    smtp = await EmailService(db).get_smtp_config()

    if not smtp or not schedule.recipient_emails:
        return 0

    sent = 0
    try:
        import asyncio
        import smtplib
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email.mime.base import MIMEBase
        from email import encoders
        from app.core.security import decrypt_field
        from app.config import settings

        password = decrypt_field(smtp.password_encrypted, settings.SMTP_ENCRYPTION_KEY)

        # Capture connection primitives so the blocking send can run in a worker
        # thread without touching the async session.
        host, port = smtp.host, smtp.port
        use_tls, use_ssl = bool(smtp.use_tls), bool(getattr(smtp, "use_ssl", False))
        username, from_email = smtp.username, smtp.from_email

        def _send_one(recipient: str) -> None:
            import ssl as _ssl
            msg = MIMEMultipart()
            msg['From'] = f"{smtp.from_name} <{from_email}>"
            msg['To'] = recipient
            msg['Subject'] = f"Work Log Report: {start_date} - {end_date} ({schedule.name})"

            body = f"Attached is the work log report for {start_date} to {end_date}.\n\nTotal entries: {len(logs)}"
            msg.attach(MIMEText(body, 'plain'))

            attachment = MIMEBase('application', 'octet-stream')
            attachment.set_payload(csv_content.encode('utf-8'))
            encoders.encode_base64(attachment)
            filename = f"report_{start_date}_{end_date}.csv"
            attachment.add_header('Content-Disposition', f'attachment; filename="{filename}"')
            msg.attach(attachment)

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
                server.login(username, password)
                server.sendmail(from_email, recipient, msg.as_string())
            finally:
                server.quit()

        for recipient in schedule.recipient_emails:
            try:
                await asyncio.to_thread(_send_one, recipient)
                sent += 1
            except Exception as exc:
                logger.warning("Report '%s' to %s failed: %s", schedule.name, recipient, exc)
    except Exception as exc:
        logger.warning("Report '%s' could not be prepared for sending: %s", schedule.name, exc)

    return sent


async def run_due_report_schedules(db: AsyncSession) -> None:
    """Send any report schedules whose next_run_at has passed.

    Called by the in-process scheduler loop (and could be wired to Celery Beat).
    Each due row is claimed with FOR UPDATE SKIP LOCKED so two concurrent
    runners (e.g. uvicorn worker + Celery) never send the same report twice.
    """
    from app.models.report_schedule import ReportSchedule

    now = datetime.now(timezone.utc)
    result = await db.execute(
        select(ReportSchedule)
        .where(
            ReportSchedule.is_active == True,
            ReportSchedule.next_run_at.isnot(None),
            ReportSchedule.next_run_at <= now,
        )
        .with_for_update(skip_locked=True)
    )
    schedules = list(result.scalars().all())

    for sch in schedules:
        # Advance the schedule first so a delivery failure does not cause a
        # tight resend loop on the next tick.
        sch.last_run_at = now
        try:
            sch.next_run_at = compute_next_run(
                sch.frequency, sch.day_of_week, sch.day_of_month, sch.hour
            )
        except Exception as exc:
            # A stored value the computation rejects (e.g. hour 24 from before the
            # API validated it) parks this schedule instead of aborting the batch:
            # an exception here used to roll back every advance in the batch while
            # the reports before it had already been mailed — resent every tick.
            logger.error("Report schedule '%s' has an invalid timing and was paused: %s", sch.name, exc)
            sch.next_run_at = None
            continue
        await db.flush()
        try:
            # Its own savepoint: a database error while building one report must
            # not undo the advances of the others.
            async with db.begin_nested():
                await generate_and_send_report(db, sch)
        except Exception as exc:
            logger.error("Report schedule '%s' failed: %s", sch.name, exc)

    if schedules:
        await db.flush()
