"""Authenticated, standalone monitoring CRUD."""
import uuid
import asyncio
from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.dependencies import get_current_user, get_current_user_with_overrides, require_permission
from app.core.exceptions import ForbiddenError
from app.core.permissions import has_permission
from app.core.rate_limit import limiter
from app.core.security import encrypt_field, decrypt_field
from app.database import get_db
from app.models.monitoring import MonitoringTarget
from app.services.monitoring.probe import DEFAULT_PATH, normalize_key, validate_path, validate_host, discover_host_key, probe
from app.services.monitoring.service import serialize, run_target, lock_target, encryption_key, _slots

router = APIRouter(prefix='/monitoring', tags=['monitoring'], dependencies=[Depends(get_current_user)])
Db = Annotated[AsyncSession, Depends(get_db)]

# The module stores SSH passwords and makes the server connect to hosts it is
# given, so every endpoint is gated by the 'monitoring' permission module
# (team managers and superadmins by default; per-user overrides on the
# Permissions page).
CanView = [Depends(require_permission('monitoring', 'view'))]
CanCreate = [Depends(require_permission('monitoring', 'create'))]
CanEdit = [Depends(require_permission('monitoring', 'edit'))]
CanDelete = [Depends(require_permission('monitoring', 'delete'))]

# Connecting to a caller-chosen host:port must not become a port scanner or an
# SSH password-guessing relay.
PROBE_RATE_LIMIT = '10/minute'


async def require_create_or_edit(user_and_overrides=Depends(get_current_user_with_overrides)):
    user, overrides = user_and_overrides
    if not any(has_permission(user, overrides, 'monitoring', a) for a in ('create', 'edit')):
        raise ForbiddenError("'monitoring' modülünde 'create' veya 'edit' yetkisi yok.")
    return user

class TargetSettings(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    owner: str = Field('', max_length=255)
    group_name: str = Field('', max_length=100)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(22, ge=1, le=65535)
    username: str = Field('pamuser', min_length=1, max_length=255, pattern=r'^[A-Za-z0-9_.@-]+$')
    password: str | None = Field(None, max_length=512)
    clear_password: bool = False
    host_key: str = Field('', max_length=12000)
    file_path: str = Field(DEFAULT_PATH, max_length=512)
    notes: str | None = Field(None, max_length=2000)
    enabled: bool = False
    interval_minutes: int = Field(5, ge=1, le=1440)

async def get_target(db, server_id):
    if not await lock_target(db, server_id):
        raise HTTPException(409, 'Server is being checked; try again shortly')
    target = await db.get(MonitoringTarget, server_id)
    if not target:
        raise HTTPException(404, 'Monitoring server not found')
    return target

def apply_settings(target, body):
    try:
        host = validate_host(body.host.strip())
        key = normalize_key(body.host_key)
        path = validate_path(body.file_path)
        if not body.name.strip() or body.username.startswith('-'):
            raise ValueError('Invalid name or username')
        if body.password and (body.clear_password or '\n' in body.password or '\r' in body.password or len(body.password.encode()) > 2048):
            raise ValueError('Invalid password format')
        cipher = None if body.clear_password else (encrypt_field(body.password, encryption_key()) if body.password else target.password_encrypted)
        if target.password_encrypted and not body.password and not body.clear_password and (target.host, target.port, target.username, target.host_key) != (host, body.port, body.username, key):
            raise ValueError('Re-enter password when changing host, port, username or host key')
        if cipher and not key:
            raise ValueError('Confirm the SSH host fingerprint first')
        if body.enabled and (not key or not cipher):
            raise ValueError('Verified host key and password are required for automatic checks')
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if (target.host, target.port, target.username, target.host_key, target.file_path) != (host, body.port, body.username, key, path):
        target.result, target.checked_at, target.changes, target.samples = None, None, [], []
    elif body.password or body.clear_password:
        target.result, target.checked_at = None, None
    target.name, target.owner, target.group_name = body.name.strip(), body.owner.strip(), body.group_name.strip()
    target.host, target.port, target.username = host, body.port, body.username
    target.host_key, target.file_path = key, path
    if body.notes is not None:
        target.notes = body.notes
    target.enabled, target.interval_minutes, target.password_encrypted = body.enabled, body.interval_minutes, cipher

class HostDiscovery(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(22, ge=1, le=65535)

class ConnectionTest(HostDiscovery):
    username: str = Field('pamuser', min_length=1, max_length=255, pattern=r'^[A-Za-z0-9_.@-]+$')
    password: str | None = Field(None, max_length=512)
    host_key: str = Field(min_length=1, max_length=12000)
    file_path: str = Field(DEFAULT_PATH, max_length=512)
    server_id: uuid.UUID | None = None

@router.post('/discover-host-key', dependencies=[Depends(require_create_or_edit)])
@limiter.limit(PROBE_RATE_LIMIT)
async def discover(request: Request, body: HostDiscovery):
    try:
        async with _slots:
            return await asyncio.to_thread(discover_host_key, body.host.strip(), body.port)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

@router.post('/test-connection', dependencies=[Depends(require_create_or_edit)])
@limiter.limit(PROBE_RATE_LIMIT)
async def test_connection(request: Request, body: ConnectionTest, db: Db):
    try:
        host = validate_host(body.host.strip())
        key = normalize_key(body.host_key)
        path = validate_path(body.file_path)
        password = body.password
        if not password and body.server_id:
            target = await db.get(MonitoringTarget, body.server_id)
            if target and (target.host, target.port, target.username, target.host_key) == (host, body.port, body.username, key) and target.password_encrypted:
                password = decrypt_field(target.password_encrypted, encryption_key())
        if not password or not key:
            raise ValueError('Password and confirmed host fingerprint required')
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    async with _slots:
        result = await asyncio.to_thread(probe, host, body.port, body.username, password, None, key, path)
    # Only status, fixed error code and hostname; no credentials or raw remote output.
    return {'status': result['status'], 'error': result.get('error'), 'exit_code': result.get('exit_code'), 'hostname': result.get('hostname') if result['status'] == 'online' else None}

@router.get('/servers', dependencies=CanView)
async def list_servers(db: Db):
    return [serialize(s) for s in (await db.scalars(select(MonitoringTarget).order_by(MonitoringTarget.name))).all()]

@router.post('/servers', status_code=201, dependencies=CanCreate)
async def create_server(body: TargetSettings, db: Db):
    target = MonitoringTarget(changes=[], samples=[], notes="")
    apply_settings(target, body)
    db.add(target)
    await db.flush()
    return serialize(target)

@router.put('/servers/{server_id}/settings', dependencies=CanEdit)
async def update_settings(server_id: uuid.UUID, body: TargetSettings, db: Db):
    target = await get_target(db, server_id)
    apply_settings(target, body)
    await db.flush()
    return serialize(target)

class ServerNotes(BaseModel):
    notes: str = Field(max_length=2000)

@router.patch('/servers/{server_id}/notes', dependencies=CanEdit)
async def update_notes(server_id: uuid.UUID, body: ServerNotes, db: Db):
    target = await get_target(db, server_id)
    target.notes = body.notes
    await db.flush()
    return serialize(target)

@router.delete('/servers/{server_id}', status_code=204, dependencies=CanDelete)
async def delete_server(server_id: uuid.UUID, db: Db):
    target = await get_target(db, server_id)
    await db.delete(target)

@router.post('/servers/{server_id}/check', dependencies=CanEdit)
async def check_server(server_id: uuid.UUID, db: Db):
    target = await get_target(db, server_id)
    if not target.host_key or not target.password_encrypted:
        raise HTTPException(422, 'Configure a verified SSH host key and password first')
    return await run_target(db, target)
