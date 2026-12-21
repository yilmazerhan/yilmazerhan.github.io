"""Bounded, read-only Linux SSH probe. No credentials in arguments or responses."""
import base64
import ipaddress
import hashlib
import os
import re
import shlex
import signal
import socket
import subprocess
import tempfile
from pathlib import Path

DEFAULT_PATH = '/pam/gui/netright/netright.properties'
VERSION = r'[A-Za-z0-9][A-Za-z0-9._+-]{0,127}'
DATE = r'\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2}(?::\d{2})?)?'
PATCH = re.compile(rf'^#\s*Patch applied:\s*({VERSION})\s*\(({DATE})\)\s*$')
PACKAGE = re.compile(rf'^#+\s*({VERSION})\s+package (?:has been|is|was) applied on\s+({DATE})\s*#*\s*$')
LEGACY = re.compile(rf'^#{{3,}}\s*({VERSION})\s*#{{3,}}\s*$')


def parse_history(text: str) -> list[dict]:
    entries = []
    for line in text.splitlines()[:100]:
        line = line.strip()
        for pattern, kind in ((PATCH, 'patch'), (PACKAGE, 'package'), (LEGACY, 'legacy')):
            match = pattern.fullmatch(line)
            if match:
                entry = {'kind': kind, 'version': match[1], 'installed_at': match[2] if kind != 'legacy' else None}
                if entry not in entries:
                    entries.append(entry)
                break
    return entries


def validate_path(path: str) -> str:
    if not re.fullmatch(r'/[A-Za-z0-9_./-]{1,510}/netright\.properties', path) or '..' in path.split('/'):
        raise ValueError('Use an absolute path ending in /netright.properties without ..')
    return path


def validate_host(host: str) -> str:
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        if not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]{0,253}[A-Za-z0-9])?', host):
            raise ValueError('Invalid host')
        return host


def _blocked(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved
            or ip in ipaddress.ip_network('0.0.0.0/8'))


def resolve_target(host: str) -> str:
    """Resolve once and return the address to connect to.

    Loopback (the app's own container), link-local (cloud metadata
    169.254.169.254), unspecified, multicast and reserved addresses are
    refused. Callers connect to the returned IP, not the name, so a DNS answer
    cannot change between this check and the connection.
    """
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise LookupError('Host could not be resolved') from None
    ips = [ipaddress.ip_address(info[4][0].split('%')[0]) for info in infos]
    if not ips:
        raise LookupError('Host could not be resolved')
    if any(_blocked(ip) for ip in ips):
        raise ValueError('This address is not allowed for monitoring')
    return str(ips[0])


def normalize_key(key: str) -> str:
    if not key.strip():
        return ''
    fields = key.strip().split()
    if len(fields) != 2 or fields[0] not in ('ssh-ed25519', 'ecdsa-sha2-nistp256', 'ecdsa-sha2-nistp384', 'ecdsa-sha2-nistp521', 'ssh-rsa'):
        raise ValueError('Enter SSH public host key as TYPE BASE64 (not a fingerprint)')
    raw = base64.b64decode(fields[1], validate=True)
    if len(raw) < 4 or len(raw) > 8192:
        raise ValueError('Invalid host key')
    n = int.from_bytes(raw[:4], 'big')
    if raw[4:4+n] != fields[0].encode():
        raise ValueError('Host key type mismatch')
    return ' '.join(fields)


def discover_host_key(host: str, port: int) -> dict:
    """Fetch a candidate public key without authenticating. Caller must confirm it."""
    host = validate_host(host)
    if not 1 <= port <= 65535:
        raise ValueError('Invalid port')
    try:
        host = resolve_target(host)
    except LookupError:
        raise ValueError('SSH host key could not be retrieved; check VPN, host and port') from None
    # Explicit host validation prevents command-option injection. No credentials are sent.
    try:
        with tempfile.TemporaryFile() as output:
            subprocess.run(['sh', '-c', 'ulimit -f 64; exec "$@"', 'monitoring',
                'ssh-keyscan', '-T', '5', '-p', str(port), '-t', 'ed25519,ecdsa,rsa', host],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, timeout=12)
            output.seek(0)
            data = output.read(32768).decode('ascii', errors='replace')
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError('SSH host key could not be retrieved; check VPN, host and port') from None
    candidates = []
    for line in data.splitlines():
        fields = line.split()
        if len(fields) != 3 or line.startswith('#'):
            continue
        try:
            key = normalize_key(' '.join(fields[1:]))
            if key:
                candidates.append(key)
        except ValueError:
            continue
    if not candidates:
        raise ValueError('SSH host key could not be retrieved; check VPN, host and port')
    key = min(candidates, key=lambda k: (0 if k.startswith('ssh-ed25519 ') else 1 if k.startswith('ecdsa-') else 2, k))
    fingerprint = base64.b64encode(hashlib.sha256(base64.b64decode(key.split()[1])).digest()).decode().rstrip('=')
    return {'host_key': key, 'fingerprint': 'SHA256:' + fingerprint, 'algorithm': key.split()[0]}


def remote_command(path: str) -> str:
    path = shlex.quote(validate_path(path))
    # CPU utilization from two aggregate samples; guest fields already counted in user/nice.
    return '''LC_ALL=C; export LC_ALL
printf 'MONITOR_OK\\n'
printf 'HOSTNAME '; hostname
printf 'CORES '; getconf _NPROCESSORS_ONLN 2>/dev/null || true
awk '/^cpu / {print; exit}' /proc/stat
sleep 1
awk '/^cpu / {print; exit}' /proc/stat
awk '/^MemTotal:|^MemAvailable:|^SwapTotal:|^SwapFree:/ {print}' /proc/meminfo
df -Pk / | awk 'NR==2 {printf "DISK %s\\nDISK_KIB %s %s %s\\n", $5, $2, $3, $4}'
printf 'UPTIME '; awk '{print int($1)}' /proc/uptime
printf 'KERNEL '; uname -r
printf 'OS '; awk -F= '/^PRETTY_NAME=/ {gsub(/"/,"",$2); print $2; exit}' /etc/os-release 2>/dev/null || true
printf 'PROCESSES_BEGIN\\n'; ps -eo pid,comm,pcpu,pmem,rss --sort=-pcpu | head -n 6; printf 'PROCESSES_END\\n'
printf 'RUNTIMES_BEGIN\\n'
# Podman may provide a docker compatibility wrapper; query it only once.
for engine in docker podman; do
  if ! command -v "$engine" >/dev/null 2>&1; then
    printf 'RUNTIME %s not_installed\\n' "$engine"
    continue
  fi
  if [ "$engine" = docker ] && command -v podman >/dev/null 2>&1; then
    engine_version=$(timeout 2 docker --version 2>/dev/null || true)
    case "$engine_version" in *[Pp]odman*) printf 'RUNTIME docker alias\\n'; continue;; esac
  fi
  if engine_rows=$(timeout 3 "$engine" ps -a --format '{{.Names}}|{{.Status}}' 2>/dev/null); then
    printf 'RUNTIME %s ok\\n' "$engine"
    printf '%s\\n' "$engine_rows" | awk -F'|' 'NF>=2 {total++; state=tolower($2); if (state ~ /^(up|running)( |$)/ && state !~ /paused|restarting/) up++} END {printf "RUNTIME_COUNTS %d %d %d\\n", total, up, total-up}'
    printf '%s\\n' "$engine_rows" | awk -F'|' 'NF>=2 && !(tolower($2) ~ /^(up|running)( |$)/ && tolower($2) !~ /paused|restarting/) {print}' | head -n 30 | cut -c 1-200
    printf '%s\\n' "$engine_rows" | awk -F'|' 'NF>=2 && tolower($2) ~ /^(up|running)( |$)/ && tolower($2) !~ /paused|restarting/ {print}' | head -n 30 | cut -c 1-200
  else
    printf 'RUNTIME %s unavailable\\n' "$engine"
  fi
  printf 'RUNTIME_END\\n'
done
printf 'RUNTIMES_END\\n'
if [ -r ''' + path + ''' ]; then
  printf 'HISTORY_OK\\n'
  head -n 100 ''' + path + ''' | cut -c 1-512 | grep -E '^#+[[:space:]]*(Patch applied:|[0-9][A-Za-z0-9._+-]*[[:space:]]+package (has been|is|was) applied on|[0-9][A-Za-z0-9._+-]*[[:space:]]*#{3,}[[:space:]]*$)' || true
else
  printf 'HISTORY_UNAVAILABLE\\n'
fi
'''


def parse_probe(text: str) -> dict:
    lines = text.splitlines()
    if 'MONITOR_OK' not in lines:
        return {'status': 'error', 'error': 'unexpected_response'}
    lines = lines[lines.index('MONITOR_OK')+1:]
    cpu = ram = None
    try:
        samples = [list(map(int, line.split()[1:9])) for line in lines if line.startswith('cpu ')][:2]
        if len(samples) == 2 and all(len(s) >= 5 for s in samples):
            delta = [b-a for a, b in zip(*samples)]
            total = sum(delta)
            if total > 0 and all(x >= 0 for x in delta):
                cpu = round(100 * (total-delta[3]-delta[4])/total, 1)
        mem = {line.split(':')[0]: int(line.split()[1]) for line in lines if line.startswith(('MemTotal:', 'MemAvailable:', 'SwapTotal:', 'SwapFree:'))}
        if mem['MemTotal'] > 0 and 0 <= mem['MemAvailable'] <= mem['MemTotal']:
            ram = round(100 * (1-mem['MemAvailable']/mem['MemTotal']), 1)
    except (ValueError, KeyError, IndexError):
        pass
    extra = {}
    if 'MemTotal' in locals().get('mem', {}):
        extra['memory_kib'] = mem['MemTotal']
    for line in lines:
        if line.startswith('DISK_KIB '):
            try:
                total, used, available = map(int, line.split()[1:])
                if total > 0 and 0 <= used <= total and 0 <= available <= total:
                    extra.update(disk_total_kib=total, disk_used_kib=used, disk_available_kib=available)
            except ValueError:
                pass
        for prefix, key in [('DISK ', 'disk'), ('UPTIME ', 'uptime'), ('KERNEL ', 'kernel'), ('OS ', 'os'), ('HOSTNAME ', 'hostname'), ('CORES ', 'cores')]:
            if line.startswith(prefix):
                value = line[len(prefix):].strip()
                if key in ('disk', 'uptime', 'cores'):
                    try:
                        n = int(value.rstrip('%'))
                        if n >= 0 and (key != 'disk' or n <= 100): extra[key] = n
                    except ValueError: pass
                else: extra[key] = value[:200]
    try:
        if mem.get('SwapTotal', 0) > 0 and 0 <= mem['SwapFree'] <= mem['SwapTotal']:
            extra['swap'] = round(100*(1-mem['SwapFree']/mem['SwapTotal']),1)
    except (NameError, KeyError): pass
    for start,end,key in [('PROCESSES_BEGIN','PROCESSES_END','processes'),('DOCKER_BEGIN','DOCKER_END','containers')]:
        if start in lines and end in lines and lines.index(end)>lines.index(start):
            extra[key] = [v[:200] for v in lines[lines.index(start)+1:lines.index(end)][:30] if v.strip()]
    if 'DOCKER_UNAVAILABLE' in lines or 'DOCKER_NOT_INSTALLED' in lines:
        extra.pop('containers', None)
        extra['docker_status'] = 'unavailable' if 'DOCKER_UNAVAILABLE' in lines else 'not_installed'
    elif 'containers' in extra:
        extra['docker_status'] = 'ok'
    if 'RUNTIMES_BEGIN' in lines and 'RUNTIMES_END' in lines:
        begin, end = lines.index('RUNTIMES_BEGIN'), lines.index('RUNTIMES_END')
        runtimes = {}
        current = None
        for line in lines[begin+1:end]:
            match = re.fullmatch(r'RUNTIME (docker|podman) (ok|unavailable|not_installed|alias)', line)
            if match:
                name, state = match.groups()
                runtimes[name] = {'status': state, 'containers': []}
                current = name if state == 'ok' else None
            elif line == 'RUNTIME_END':
                current = None
            elif current and line.startswith('RUNTIME_COUNTS '):
                try:
                    total, up, down = map(int, line.split()[1:])
                    if 0 <= up <= total and 0 <= down <= total and up + down == total:
                        runtimes[current].update(total=total, up=up, down=down)
                except ValueError:
                    pass
            elif current and '|' in line and len(runtimes[current]['containers']) < 60:
                runtimes[current]['containers'].append(line[:200])
        extra['runtimes'] = runtimes
    history_ok = 'HISTORY_OK' in lines
    history = parse_history('\n'.join(lines[lines.index('HISTORY_OK')+1:])) if history_ok else []
    return {**extra, 'status': 'online', 'cpu': cpu, 'ram': ram, 'history_status': 'ok' if history_ok else 'unavailable', 'history': history,
            'package': next((x for x in history if x['kind'] == 'package'), None), 'patch': next((x for x in history if x['kind'] == 'patch'), None)}


def probe(host: str, port: int, username: str, password: str | None, private_key: str | None, host_key: str, path: str) -> dict:
    try:
        host = validate_host(host)
        host_key = normalize_key(host_key)
        if not host_key or not re.fullmatch(r'[A-Za-z0-9_.@\\-]{1,255}', username) or username.startswith('-') or not 1 <= port <= 65535:
            return {'status': 'error', 'error': 'configuration'}
        command = remote_command(path)
    except ValueError:
        return {'status': 'error', 'error': 'configuration'}
    if not password and not private_key:
        return {'status': 'error', 'error': 'credentials_missing'}
    if password and ('\n' in password or '\r' in password or len(password.encode()) > 2048):
        return {'status': 'error', 'error': 'configuration'}
    try:
        host = resolve_target(host)
    except LookupError:
        return {'status': 'unreachable', 'error': 'network'}
    except ValueError:
        return {'status': 'error', 'error': 'address_not_allowed'}
    with tempfile.TemporaryDirectory(prefix='monitoring-') as tmp:
        known = Path(tmp)/'known_hosts'
        known.write_text((host if port == 22 else f'[{host}]:{port}')+' '+host_key+'\n', encoding='ascii')
        args = ['ssh', '-F', '/dev/null', '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile='+str(known), '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'UpdateHostKeys=no', '-o', 'CheckHostIP=no', '-o', 'ConnectTimeout=6', '-o', 'ConnectionAttempts=1', '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=1', '-o', 'IdentitiesOnly=yes', '-o', 'IdentityAgent=none', '-o', 'ClearAllForwardings=yes', '-o', 'ForwardAgent=no', '-o', 'NumberOfPasswordPrompts=1', '-T', '-p', str(port), '-l', username]
        if private_key:
            identity = Path(tmp)/'identity'
            identity.write_text(private_key.rstrip()+'\n', encoding='utf-8')
            identity.chmod(0o600)
            args += ['-i', str(identity)]
        if not password:
            args += ['-o', 'BatchMode=yes', '-o', 'PreferredAuthentications=publickey']
        else:
            args += ['-o', 'PreferredAuthentications=publickey,password,keyboard-interactive' if private_key else 'PreferredAuthentications=password,keyboard-interactive']
        args += ['--', host, command]
        env = os.environ.copy()
        if password:
            # OpenSSH's forced askpass works without a TTY or sshpass's PTY/FD handling.
            # The secret is never in argv or an environment value. Private temp dir is removed on exit.
            secret = Path(tmp)/'password'
            secret.write_bytes(password.encode()+b'\n')
            secret.chmod(0o600)
            helper = Path(tmp)/'askpass'
            helper.write_text('#!/bin/sh\ncase "$1" in *[Pp]assword*) exec cat "$MONITORING_PASSWORD_FILE";; *) exit 1;; esac\n', encoding='ascii')
            helper.chmod(0o700)
            env.update(SSH_ASKPASS=str(helper), SSH_ASKPASS_REQUIRE='force', DISPLAY='monitoring:0', MONITORING_PASSWORD_FILE=str(secret))
            if not private_key:
                args[1:1] = ['-o', 'PubkeyAuthentication=no']
        try:
            with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
                wrapped = ['sh', '-c', 'ulimit -f 256; exec "$@"', 'monitoring'] + args
                with subprocess.Popen(wrapped, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                      start_new_session=True, env=env) as child:
                    try:
                        returncode = child.wait(timeout=25)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(child.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        child.wait()
                        raise
                out.seek(0)
                result = parse_probe(out.read(65536).decode(errors='replace'))
                if result['status'] == 'online':
                    if returncode: result['partial'] = True
                    return result
                if returncode:
                    err.seek(0)
                    return classify_ssh_error(err.read(8192).decode(errors='replace'), returncode)
                return result
        except subprocess.TimeoutExpired:
            return {'status': 'unreachable', 'error': 'timeout'}
        except OSError:
            return {'status': 'error', 'error': 'local_ssh_error'}


def classify_ssh_error(stderr: str, code: int) -> dict:
    # Only fixed error codes leave the backend: never return raw server output.
    message = stderr.lower()
    for terms, status, error in [
        (('host key verification failed', 'host identification has changed', 'no matching host key is known'), 'error', 'host_key_mismatch'),
        (('permission denied', 'authentication failed', 'too many authentication failures'), 'error', 'authentication'),
        (('connection timed out', 'operation timed out'), 'unreachable', 'timeout'),
        (('connection refused', 'no route to host', 'network is unreachable', 'could not resolve hostname'), 'unreachable', 'network'),
        (('no matching', 'unable to negotiate'), 'error', 'ssh_negotiation'),
        (('connection reset', 'connection closed', 'broken pipe', 'kex_exchange_identification'), 'error', 'ssh_disconnected'),
        (('exec request failed', 'administratively prohibited', 'shell request failed'), 'error', 'remote_command_denied'),
        (('askpass', 'not found', 'bad configuration option', 'no argument after keyword'), 'error', 'local_ssh_error'),
    ]:
        if any(term in message for term in terms):
            return {'status':status, 'error':error, 'exit_code':code}
    return {'status':'error', 'error':'ssh_transport' if code == 255 else 'remote_command_failed', 'exit_code':code}
