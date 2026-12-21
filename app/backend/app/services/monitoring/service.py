import asyncio
import base64
import hashlib
import logging
from datetime import datetime, timezone, timedelta
from sqlalchemy import select, text, func
from app.config import settings
from app.core.security import decrypt_field
from app.database import AsyncSessionLocal
from app.models.monitoring import MonitoringTarget
from .probe import probe

logger = logging.getLogger(__name__)
_slots = asyncio.Semaphore(3)

def encryption_key():
    # Stable domain-separated key, independent of the inventory configuration.
    if len(settings.SECRET_KEY) < 64:
        raise ValueError('Strong SECRET_KEY required for monitoring credentials')
    return base64.urlsafe_b64encode(hashlib.sha256(('monitoring-v2:'+settings.SECRET_KEY).encode()).digest()).decode()

def serialize(t):
    return {'id':str(t.id), 'name':t.name, 'owner':t.owner, 'group_name':t.group_name,
            'active':True, 'host':t.host, 'port':t.port, 'username':t.username,
            'has_password':bool(t.password_encrypted), 'host_key':t.host_key,
            'file_path':t.file_path, 'notes':t.notes, 'enabled':t.enabled,
            'interval_minutes':t.interval_minutes, 'configured':bool(t.host_key and t.password_encrypted),
            'checked_at':t.checked_at.isoformat() if t.checked_at else None,
            'result':t.result, 'changes':t.changes or [], 'samples':t.samples or []}

async def lock_target(db, server_id):
    key = int.from_bytes(server_id.bytes[:4], 'big', signed=True)
    return bool((await db.execute(text('SELECT pg_try_advisory_xact_lock(943101003, :k)'), {'k':key})).scalar())

async def run_target(db, target):
    try:
        password = decrypt_field(target.password_encrypted, encryption_key()) if target.password_encrypted else None
    except Exception:
        result = {'status':'error','error':'credential_decryption'}
    else:
        async with _slots:
            try:
                result = await asyncio.to_thread(probe, target.host, target.port, target.username, password, None, target.host_key, target.file_path)
            except Exception:
                logger.warning('Monitoring probe failed for server %s', target.id)
                result = {'status':'error','error':'internal_probe_error'}
    now = datetime.now(timezone.utc)
    if result.get('history_status') == 'ok':
        changes = list(target.changes or [])
        if not changes or changes[0]['history'] != result['history']:
            target.changes = [{'observed_at':now.isoformat(),'history':result['history']}] + changes[:19]
    target.samples = ([{'at':now.isoformat(), **{k:result.get(k) for k in ('status','cpu','ram','disk','swap','error')}}] + list(target.samples or []))[:288]
    previous = target.result or {}
    if result.get('status') == 'online':
        result['last_success_at'] = now.isoformat()
    else:
        # Keep the last successful snapshot without recursive nesting or treating it as current.
        if previous.get('status') == 'online':
            result['last_success'] = {k:v for k,v in previous.items() if k not in ('last_success','last_success_at')}
            result['last_success_at'] = previous.get('last_success_at') or (target.checked_at.isoformat() if target.checked_at else None)
        elif previous.get('last_success'):
            result['last_success'] = previous['last_success']
            result['last_success_at'] = previous.get('last_success_at')
    target.result, target.checked_at = result, now
    await db.flush()
    return serialize(target)

async def _scheduled_one(server_id):
    try:
        async with AsyncSessionLocal() as db:
            if not await lock_target(db, server_id): return
            target = await db.get(MonitoringTarget, server_id)
            if not target or not target.enabled or not target.host_key or not target.password_encrypted: return
            if target.checked_at and target.checked_at > datetime.now(timezone.utc)-timedelta(minutes=target.interval_minutes): return
            await run_target(db, target)
            await db.commit()
    except Exception:
        logger.warning('Scheduled monitoring failed for server %s', server_id)

async def scheduler_loop():
    await asyncio.sleep(20)
    while True:
        try:
            async with AsyncSessionLocal() as gate:
                if (await gate.execute(text('SELECT pg_try_advisory_xact_lock(943101004)'))).scalar():
                    due = await gate.execute(select(MonitoringTarget.id).where(MonitoringTarget.enabled.is_(True), MonitoringTarget.host_key != '', MonitoringTarget.password_encrypted.is_not(None), (MonitoringTarget.checked_at.is_(None)) | (MonitoringTarget.checked_at + MonitoringTarget.interval_minutes * text("interval '1 minute'") <= func.now())).order_by(MonitoringTarget.checked_at.asc().nulls_first()).limit(9))
                    ids = list(due.scalars())
                    for start in range(0,len(ids),3):
                        await asyncio.gather(*(_scheduled_one(i) for i in ids[start:start+3]))
        except Exception:
            logger.warning('Monitoring scheduler batch failed')
        await asyncio.sleep(30)
