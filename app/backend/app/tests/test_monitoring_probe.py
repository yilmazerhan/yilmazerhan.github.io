"""Pure parser tests; run with unittest independently of app/DB fixtures."""
import unittest
import base64
import hashlib
import subprocess
import tempfile
import os
from pathlib import Path
from unittest.mock import patch
from app.services.monitoring.probe import parse_history, parse_probe, normalize_key, validate_path, validate_host, remote_command, probe, discover_host_key, classify_ssh_error

SAMPLE = '''# Patch applied: 3.9.0-se-20261210-patch1 (2026-12-10 14:49)
#### 3.9.0-a9 package has been applied on 2026-11-30 16:51:09 ####
# Patch applied: 3.8.1-se-20260727 (2026-07-28 08:36)
# Patch applied: 3.8.1-se-20260721 (2026-07-22 07:27)
# Patch applied: 3.8.1-se-20260711 (2026-07-21 19:36)
# Patch applied: 3.8.1-patch3 (2026-07-21 19:03)
#### 3.8.1 package has been applied on 2026-05-31 14:14:23 ####
###3.8.0-patch1###
secret=do-not-return
#main configuration file for Netright Platform
'''


class MonitoringProbeTests(unittest.TestCase):
    def test_history_from_screenshot(self):
        rows = parse_history(SAMPLE)
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0]['version'], '3.9.0-se-20261210-patch1')
        self.assertEqual(rows[1]['installed_at'], '2026-11-30 16:51:09')
        self.assertEqual(rows[-1]['kind'], 'legacy')
        self.assertNotIn('secret', str(rows))

    def test_metrics(self):
        result = parse_probe('MONITOR_OK\ncpu 10 0 10 80 0 0 0 0\ncpu 30 0 20 150 0 0 0 0\nMemTotal: 1000 kB\nMemAvailable: 250 kB\nHISTORY_OK\n'+SAMPLE)
        self.assertEqual(result['cpu'], 30.0)
        self.assertEqual(result['ram'], 75.0)
        self.assertEqual(result['package']['version'], '3.9.0-a9')
        self.assertEqual(result['patch']['version'], '3.9.0-se-20261210-patch1')

    def test_missing_file_and_metrics(self):
        result = parse_probe('MONITOR_OK\nHISTORY_UNAVAILABLE\n')
        self.assertEqual(result['status'], 'online')
        self.assertIsNone(result['ram'])
        self.assertEqual(result['history_status'], 'unavailable')

    def test_no_marker(self):
        self.assertEqual(parse_probe('arbitrary banner')['status'], 'error')

    def test_input_validation(self):
        for bad in ['/etc/passwd','/pam/../etc/netright.properties','/pam/a;id/netright.properties']:
            with self.assertRaises(ValueError): validate_path(bad)
        with self.assertRaises(ValueError): validate_host('-oProxyCommand=evil')
        with self.assertRaises(ValueError): normalize_key('ssh-ed25519 invalid')
        self.assertIn('head -n 100', remote_command('/pam/gui/netright/netright.properties'))

    def test_refuses_unverified_host_before_connection(self):
        with patch('subprocess.Popen') as run:
            self.assertEqual(probe('10.0.0.1',22,'pamuser','pw',None,'','/pam/gui/netright/netright.properties')['error'], 'configuration')
            run.assert_not_called()

    def test_no_credentials(self):
        key = b'ssh-ed25519'
        wire = len(key).to_bytes(4,'big')+key+(32).to_bytes(4,'big')+bytes(32)
        pub = 'ssh-ed25519 '+base64.b64encode(wire).decode()
        self.assertEqual(normalize_key(pub),pub)
        self.assertEqual(probe('10.0.0.1',22,'pamuser',None,None,pub,'/pam/gui/netright/netright.properties')['error'],'credentials_missing')

    def test_deduplicates_and_caps_lines(self):
        self.assertEqual(len(parse_history(SAMPLE.splitlines()[0]+'\n'+SAMPLE)),8)
        self.assertEqual(parse_history('\n'*100+SAMPLE),[])

    def test_extended_metrics(self):
        result = parse_probe('MONITOR_OK\nMemTotal: 1000 kB\nMemAvailable: 250 kB\nSwapTotal: 100 kB\nSwapFree: 80 kB\nDISK 42%\nUPTIME 3600\nKERNEL 5.14\nOS Rocky Linux\nPROCESSES_BEGIN\njava 12 5\nPROCESSES_END\nDOCKER_BEGIN\nbackend|Up 5 min\nDOCKER_END\nHISTORY_UNAVAILABLE\n')
        self.assertEqual(result['disk'], 42)
        self.assertEqual(result['swap'], 20.0)
        self.assertEqual(result['uptime'], 3600)
        self.assertEqual(result['containers'], ['backend|Up 5 min'])
        self.assertEqual(result['processes'], ['java 12 5'])

    def test_discovery_returns_fingerprint_without_authentication(self):
        kind = b'ssh-ed25519'
        wire = len(kind).to_bytes(4,'big')+kind+(32).to_bytes(4,'big')+bytes(32)
        key = 'ssh-ed25519 '+base64.b64encode(wire).decode()
        def fake_run(args, **kwargs):
            self.assertIn('ssh-keyscan', args)
            self.assertEqual(args[-1], '10.0.0.1')
            self.assertNotIn('sshpass', args)
            kwargs['stdout'].write(('10.0.0.1 '+key+'\n').encode())
            return subprocess.CompletedProcess(args, 0)
        with patch('subprocess.run', side_effect=fake_run):
            discovered = discover_host_key('10.0.0.1',22)
        self.assertEqual(discovered['host_key'],key)
        self.assertEqual(discovered['fingerprint'],'SHA256:'+base64.b64encode(hashlib.sha256(wire).digest()).decode().rstrip('='))

    def test_discovery_rejects_invalid_host(self):
        with patch('subprocess.run') as run:
            with self.assertRaises(ValueError): discover_host_key('-oProxyCommand=bad',22)
            run.assert_not_called()

    def test_discovery_handles_timeout(self):
        with patch('subprocess.run',side_effect=subprocess.TimeoutExpired('ssh-keyscan',12)):
            with self.assertRaises(ValueError): discover_host_key('10.0.0.1',22)

    def test_old_package_format_from_real_output(self):
        entries = parse_history('#### 3.6.0 package is applied on 2024-12-11 ####\n#### 3.5.0 package is applied on 2024-05-09 ####')
        self.assertEqual([(e['version'],e['installed_at']) for e in entries], [('3.6.0','2024-12-11'),('3.5.0','2024-05-09')])

    def test_error_classification_no_raw_output(self):
        for message,code,error in [('Permission denied',255,'authentication'),('Host key verification failed',255,'host_key_mismatch'),('Connection timed out',255,'timeout'),('Unable to negotiate',255,'ssh_negotiation'),('Connection closed',255,'ssh_disconnected'),('exec request failed',255,'remote_command_denied'),('something secret',255,'ssh_transport')]:
            result=classify_ssh_error(message,code)
            self.assertEqual(result['error'],error)
            self.assertNotIn('something secret',str(result))

    def test_password_askpass_without_tty(self):
        # Real local subprocess exercises helper, quoting, no tty and output handling.
        # Fake ssh is not a real network connection.
        kind=b'ssh-ed25519'
        wire=len(kind).to_bytes(4,'big')+kind+(32).to_bytes(4,'big')+bytes(32)
        pub='ssh-ed25519 '+base64.b64encode(wire).decode()
        with tempfile.TemporaryDirectory() as tmp:
            fake=Path(tmp)/'ssh'
            fake.write_text("""#!/bin/sh
[ "$SSH_ASKPASS_REQUIRE" = force ] || exit 41
[ "$("$SSH_ASKPASS" 'pamuser password:')" = 'example!$pw' ] || exit 42
if "$SSH_ASKPASS" 'One-time token:' >/dev/null; then exit 43; fi
found=0
for a in "$@"; do
  [ "$a" = 'PreferredAuthentications=password,keyboard-interactive' ] && found=1
  case "$a" in
    UserKnownHostsFile=*) grep -q '^10.0.0.1 ssh-ed25519 ' "${a#*=}" || exit 44 ;;
  esac
done
[ "$found" = 1 ] || exit 45
printf 'MONITOR_OK\\nHOSTNAME test-server\\nHISTORY_OK\\n#### 3.6.0 package is applied on 2024-12-11 ####\\n'
""")
            fake.chmod(0o700)
            with patch.dict(os.environ,{'PATH':tmp+os.pathsep+os.environ.get('PATH','')}):
                result=probe('10.0.0.1',22,'pamuser','example!$pw',None,pub,'/pam/gui/netright/netright.properties')
            self.assertEqual(result['status'],'online',result)
            self.assertEqual(result['hostname'],'test-server')
            self.assertEqual(result['package']['version'],'3.6.0')
            self.assertNotIn('example!$pw',str(result))

    def test_remote_command_with_local_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'netright.properties'
            p.write_text(SAMPLE+'#### 3.6.0 package is applied on 2024-12-11 ####\n')
            out=subprocess.run(['sh','-c',remote_command(str(p))],capture_output=True,text=True,timeout=10,check=True)
            self.assertNotIn('secret=do-not-return',out.stdout)
            result=parse_probe(out.stdout)
            self.assertEqual(result['status'],'online')
            self.assertEqual(len(result['history']),9)
            self.assertIsNotNone(result['hostname'])
            self.assertIsNotNone(result['ram'])

    def test_partial_docker_failure_keeps_other_metrics(self):
        result=parse_probe('MONITOR_OK\nHOSTNAME test\nMemTotal: 1000 kB\nMemAvailable: 500 kB\nDOCKER_BEGIN\nDOCKER_UNAVAILABLE\nDOCKER_END\nHISTORY_OK\n#### 3.6.0 package is applied on 2024-12-11 ####\n')
        self.assertEqual(result['status'],'online')
        self.assertEqual(result['docker_status'],'unavailable')
        self.assertEqual(result['ram'],50)
        self.assertEqual(result['package']['version'],'3.6.0')

    def test_runtime_parser(self):
        result=parse_probe('MONITOR_OK\nRUNTIMES_BEGIN\nRUNTIME docker ok\nweb|Up 2 minutes\nRUNTIME_END\nRUNTIME podman ok\napi|Exited (1)\nRUNTIME_END\nRUNTIMES_END\nHISTORY_UNAVAILABLE\n')
        self.assertEqual(result['runtimes']['docker'],{'status':'ok','containers':['web|Up 2 minutes']})
        self.assertEqual(result['runtimes']['podman'],{'status':'ok','containers':['api|Exited (1)']})

    def test_runtime_states(self):
        for docker,podman in [('alias','ok'),('unavailable','ok'),('not_installed','not_installed'),('ok','unavailable')]:
            result=parse_probe(f'MONITOR_OK\nRUNTIMES_BEGIN\nRUNTIME docker {docker}\nRUNTIME_END\nRUNTIME podman {podman}\nRUNTIME_END\nRUNTIMES_END\nHISTORY_UNAVAILABLE\n')
            self.assertEqual(result['status'],'online')
            self.assertEqual(result['runtimes']['docker']['status'],docker)
            self.assertEqual(result['runtimes']['podman']['status'],podman)

    def test_runtime_commands_local_fakes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'netright.properties'; path.write_text(SAMPLE)
            for engine in ('docker','podman'):
                exe=Path(tmp)/engine
                exe.write_text(f"#!/bin/sh\ncase \"$1\" in --version) echo '{engine} version 1.0';; ps) printf '{engine}-test|Up 1 min\\n';; *) exit 1;; esac\n")
                exe.chmod(0o700)
            env={**os.environ,'PATH':tmp+os.pathsep+os.environ.get('PATH','')}
            def run():
                return parse_probe(subprocess.run(['sh','-c',remote_command(str(path))],env=env,capture_output=True,text=True,timeout=12,check=True).stdout)
            result=run()
            self.assertEqual(result['runtimes']['docker']['containers'],['docker-test|Up 1 min'])
            self.assertEqual(result['runtimes']['podman']['containers'],['podman-test|Up 1 min'])
            (Path(tmp)/'docker').write_text('#!/bin/sh\necho podman version 5\n')
            self.assertEqual(run()['runtimes']['docker']['status'],'alias')
            (Path(tmp)/'docker').write_text('#!/bin/sh\nexit 1\n')
            result=run()
            self.assertEqual(result['runtimes']['docker']['status'],'unavailable')
            self.assertEqual(result['runtimes']['podman']['status'],'ok')
            self.assertEqual(result['package']['version'],'3.9.0-a9')


    def test_disk_capacity_and_runtime_counts(self):
        result = parse_probe('MONITOR_OK\nDISK 36%\nDISK_KIB 1000000 350000 600000\nRUNTIMES_BEGIN\nRUNTIME podman ok\nRUNTIME_COUNTS 80 75 5\nworker|Exited (1)\nweb|Up 2 hours\nRUNTIME_END\nRUNTIMES_END\nHISTORY_UNAVAILABLE\n')
        self.assertEqual((result['disk_total_kib'],result['disk_used_kib'],result['disk_available_kib']), (1000000,350000,600000))
        self.assertEqual(result['runtimes']['podman']['total'],80)
        self.assertEqual(result['runtimes']['podman']['up'],75)
        self.assertEqual(result['runtimes']['podman']['down'],5)

    def test_bad_capacity_and_counts_ignored(self):
        result = parse_probe('MONITOR_OK\nDISK_KIB 100 99 -1\nRUNTIMES_BEGIN\nRUNTIME docker ok\nRUNTIME_COUNTS 10 7 2\nRUNTIME_END\nRUNTIMES_END\nHISTORY_UNAVAILABLE\n')
        self.assertNotIn('disk_available_kib',result)
        self.assertNotIn('total',result['runtimes']['docker'])

    def test_many_containers_counted_and_down_names_prioritized(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'netright.properties'; path.write_text(SAMPLE)
            exe=Path(tmp)/'podman'
            exe.write_text("#!/bin/sh\ncase \"$1\" in --version) echo 'podman version 5';; ps) i=0; while [ $i -lt 40 ]; do echo \"web$i|Up 1 min\"; i=$((i+1)); done; echo 'worker|Exited (1)'; echo 'pause|Up 1 min (Paused)'; echo 'restart|Restarting (1)';; *) exit 1;; esac\n".replace('\\"','"'))
            exe.chmod(0o700)
            env={**os.environ,'PATH':tmp+os.pathsep+os.environ.get('PATH','')}
            result=parse_probe(subprocess.run(['sh','-c',remote_command(str(path))],env=env,capture_output=True,text=True,timeout=12,check=True).stdout)
            runtime=result['runtimes']['podman']
            self.assertEqual((runtime['total'],runtime['up'],runtime['down']),(43,40,3))
            self.assertEqual(runtime['containers'][0],'worker|Exited (1)')
            self.assertEqual(len(runtime['containers']),33)
            self.assertGreater(result['disk_total_kib'],0)
