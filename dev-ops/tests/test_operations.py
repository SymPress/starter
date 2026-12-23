import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('operations', Path(__file__).parents[1] / 'operations.py')
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)


class OperationsTest(unittest.TestCase):
    @unittest.skipUnless((Path(__file__).parents[2] / 'vendor/autoload.php').exists(),
                         'Native Monolog formatting requires Composer dependencies.')
    def test_native_monolog_structured_locations_are_distinct_and_messages_do_not_change_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'app.log'
            state = root / 'state.json'
            log.touch()
            settings = {'health_url': 'https://target.test/health', 'log_file': str(log),
                        'state_file': str(state), 'alert_recipient': 'ops@example.invalid'}
            class Response(io.BytesIO):
                status = 200
            code = 'require $argv[1]; $formatter = new Monolog\\Formatter\\LineFormatter();' \
                + '$record = new Monolog\\LogRecord(new DateTimeImmutable(), "production", Monolog\\Level::Error, $argv[4],' \
                + '["exception" => ["file" => "/srv/releases/old.1/".$argv[3], "line" => 42, "message" => "private-secret"]]);' \
                + 'file_put_contents($argv[2], $formatter->format($record), FILE_APPEND);'
            with patch.object(ops, 'open_health', side_effect=lambda *a, **kw: Response(b'{"status":"ok"}')):
                self.assertEqual(ops.monitor(settings), 0)
                for filename, message, expected in [('Plugin.php', 'private-first', 1),
                        ('Other.php', 'private-second', 1), ('Plugin.php', 'uncaught private-secret', 0)]:
                    result = subprocess.run(['php', '-r', code,
                        str(Path(__file__).parents[2] / 'vendor/autoload.php'), str(log), filename, message],
                        text=True, capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    with patch.object(ops.subprocess, 'run') as send:
                        send.return_value.returncode = 0
                        self.assertEqual(ops.monitor(settings), expected)
                persisted = state.read_text()
                self.assertEqual(len(json.loads(persisted)['log_error_seen']), 2)
                self.assertNotIn('private-', persisted)
                self.assertNotIn('Plugin.php', persisted)

    def test_monitor_configuration_needs_no_runtime_or_database_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'monitor.json'
            value = {'health_url': 'https://example.test/health', 'alert_recipient': 'ops@example.invalid'}
            path.write_text(json.dumps(value))
            self.assertEqual(ops.config(path, monitoring=True), value)

    def test_confirmation_fails_before_import(self):
        with patch.object(ops, 'wp', side_effect=[b'https://target.test', b'staging']) as wp:
            with self.assertRaisesRegex(ValueError, 'Confirmation'):
                ops.restore({}, '/missing', '/missing', 'https://wrong.test')
            self.assertEqual(wp.call_count, 2)

    def test_sync_requires_staging_and_scrub(self):
        for environment, scrub in [('production', '/private/scrub.php'), ('staging', None)]:
            with patch.object(ops, 'wp', side_effect=[b'https://target.test', environment.encode()]):
                with self.assertRaisesRegex(ValueError, 'staging target'):
                    ops.restore({}, '/missing', '/missing', 'https://target.test', staging=True, scrub_script=scrub)

    def test_production_restore_needs_private_explicit_policy(self):
        with patch.object(ops, 'wp', side_effect=[b'https://target.test', b'production']):
            with self.assertRaisesRegex(ValueError, 'Production restore'):
                ops.restore({}, '/missing', '/missing', 'https://target.test')

    def test_staging_sync_rejects_missing_mail_guard_before_decryption_or_mutation(self):
        with patch.object(ops, 'wp', side_effect=[b'https://target.test', b'staging', b'enabled']) as wp, patch.object(ops, 'command') as command:
            with self.assertRaisesRegex(ValueError, 'active staging mail guard'):
                ops.restore({}, '/missing', '/missing', 'https://target.test', staging=True, scrub_script='/private/scrub.php')
            self.assertEqual(wp.call_count, 3)
            command.assert_not_called()

    def test_untrusted_archive_link_rejected_before_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            archive = tmp / 'source.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                member = tarfile.TarInfo('uploads/escape');member.type = tarfile.SYMTYPE;member.linkname = '/etc/passwd'
                tar.addfile(member)
            identity = tmp / 'key';identity.write_text('test')
            def decrypt(argv):
                import shutil
                shutil.copyfile(archive, argv[argv.index('--output') + 1])
            with patch.object(ops, 'wp', side_effect=[b'https://target.test', b'staging']) as wp, patch.object(ops, 'command', side_effect=decrypt):
                with self.assertRaisesRegex(ValueError, 'regular files'):
                    ops.restore({}, archive, identity, 'https://target.test')
                self.assertEqual(wp.call_count, 2)

    def test_database_digest_failure_precedes_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            archive = tmp / 'source.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                for name, data in [('database.sql', b'SELECT 1;'), ('manifest.json', b'{"version":1,"database_sha256":"invalid"}')]:
                    member = tarfile.TarInfo(name);member.size = len(data);tar.addfile(member, io.BytesIO(data))
                member = tarfile.TarInfo('uploads');member.type = tarfile.DIRTYPE;tar.addfile(member)
            identity = tmp / 'key';identity.write_text('test')
            def decrypt(argv):
                import shutil
                shutil.copyfile(archive, argv[argv.index('--output') + 1])
            with patch.object(ops, 'wp', side_effect=[b'https://target.test', b'staging']) as wp, patch.object(ops, 'command', side_effect=decrypt):
                with self.assertRaisesRegex(ValueError, 'database backup manifest'):
                    ops.restore({}, archive, identity, 'https://target.test')
                self.assertEqual(wp.call_count, 2)

    def test_restored_uploads_adopt_group_and_mode_of_replaced_uploads(self):
        # A group other than the primary one shows adoption; native fixtures must not skip.
        group = 1 if os.geteuid() == 0 else next((gid for gid in os.getgroups() if gid != os.getgid()), os.getgid())
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            sql = b'SELECT 1;'
            manifest = json.dumps({'version': 1, 'home': 'https://source.test', 'database_sha256': ops.hashlib.sha256(sql).hexdigest()}).encode()
            archive = tmp / 'source.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                for name, mode in [('uploads', 0o700), ('uploads/2026', 0o700)]:
                    member = tarfile.TarInfo(name);member.type = tarfile.DIRTYPE;member.mode = mode;tar.addfile(member)
                for name, data in [('database.sql', sql), ('manifest.json', manifest), ('uploads/2026/a.jpg', b'jpg')]:
                    member = tarfile.TarInfo(name);member.size = len(data);member.mode = 0o600;tar.addfile(member, io.BytesIO(data))
            identity = tmp / 'key';identity.write_text('test')
            uploads = tmp / 'shared/uploads';uploads.mkdir(parents=True)
            (tmp / 'public/wp').mkdir(parents=True)
            os.chown(uploads, -1, group);uploads.chmod(0o2770)
            def decrypt(argv):
                import shutil
                shutil.copyfile(archive, argv[argv.index('--output') + 1])
            previous_umask = os.umask(0o077)  # main() runs restore under a private umask.
            try:
                with patch.object(ops, 'wp', side_effect=[b'https://target.test', b'staging'] + [b''] * 10), \
                        patch.object(ops, 'command', side_effect=decrypt):
                    ops.restore({'project': tmp, 'uploads': uploads}, archive, identity, 'https://target.test')
            finally:
                os.umask(previous_umask)
            for path, mode in [(uploads, 0o2770), (uploads / '2026', 0o2770), (uploads / '2026/a.jpg', 0o660)]:
                with self.subTest(path=path.name):
                    self.assertEqual(oct(path.stat().st_mode & 0o7777), oct(mode))
                    self.assertEqual(path.stat().st_gid, group)

    def assertMaintenance(self, path, active, message=None):
        # The condition of wp_is_maintenance_mode(), evaluated by the PHP that serves the site.
        code = 'require $argv[1]; echo (time() - $upgrading) >= 600 ? "over" : "active", is_int($upgrading) ? " int" : "";'
        result = subprocess.run(['php', '-r', code, str(path)], text=True, capture_output=True, timeout=10)
        self.assertEqual(result.stdout, 'active' if active else 'over', message or result.stderr)

    def run_backup(self, project, wp=None, encrypt=None):
        uploads = project / 'uploads'
        if not uploads.exists():
            (project / 'public/wp').mkdir(parents=True)
            (uploads / '2026').mkdir(parents=True)
            (uploads / '2026/a.jpg').write_bytes(b'jpg')
        def export(settings, *args):
            if args[:2] == ('db', 'export'):
                Path(args[2]).write_text('SELECT 1;')
            if wp:
                wp()
            return b'https://source.test\n'
        def age(argv, *, stdin=None):
            if encrypt:
                encrypt()
            Path(argv[argv.index('--output') + 1]).write_bytes(stdin.read())
        output = project / 'out/snapshot.age'
        output.unlink(missing_ok=True)
        with patch.object(ops, 'wp', side_effect=export), patch.object(ops, 'command', side_effect=age):
            ops.backup({'project': project, 'uploads': uploads, 'age_recipient': 'age1test'}, output)
        return output

    def test_backup_blocks_writes_only_until_the_copy_is_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            lock = project / 'public/wp/.maintenance'
            seen = []
            def exporting():
                self.assertMaintenance(lock, True)
                self.assertEqual(lock.stat().st_mode & 0o777, 0o644, 'PHP-FPM must be able to read the file.')
                seen.append('export')
            def encrypting():
                self.assertFalse(lock.exists(), 'Compression and encryption must not keep the site in maintenance.')
                seen.append('encrypt')
            previous_umask = os.umask(0o077)
            try:
                output = self.run_backup(project, exporting, encrypting)
            finally:
                os.umask(previous_umask)
            self.assertEqual((seen[0], seen[-1]), ('export', 'encrypt'))
            with tarfile.open(output, 'r:gz') as tar:
                self.assertEqual(sorted(tar.getnames()), ['database.sql', 'manifest.json', 'uploads', 'uploads/2026', 'uploads/2026/a.jpg'])
                manifest = json.load(tar.extractfile('manifest.json'))
                self.assertEqual(manifest['home'], 'https://source.test')
                self.assertEqual(manifest['database_sha256'], ops.hashlib.sha256(tar.extractfile('database.sql').read()).hexdigest())

    def test_backup_lock_is_renewed_but_ends_after_a_killed_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            lock = project / 'public/wp/.maintenance'
            def expire():
                os.utime(lock, (1, 1))
                deadline = ops.time.monotonic() + 5
                while lock.stat().st_mtime == 1 and ops.time.monotonic() < deadline:
                    ops.time.sleep(0.01)
                self.assertMaintenance(lock, True, 'A long backup must renew its lock.')
            with patch.object(ops, 'RENEW_SECONDS', 0.05):
                self.run_backup(project, expire)
            lock.write_text(ops.BACKUP_LOCK)
            os.utime(lock, (1, 1))
            self.assertMaintenance(lock, False)
            self.run_backup(project)
            self.assertFalse(lock.exists(), 'The leftover of a killed backup is no intended maintenance.')

    def test_backup_keeps_maintenance_it_did_not_enable(self):
        for prior in ['<?php $upgrading = 1766480000; ?>', ops.RESTORE_LOCK]:
            with self.subTest(prior=prior), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp).resolve()
                lock = project / 'public/wp/.maintenance'
                lock.parent.mkdir(parents=True)
                (project / 'uploads').mkdir()
                lock.write_text(prior)
                self.run_backup(project, lambda: self.assertMaintenance(lock, True))
                self.assertEqual(lock.read_text(), prior)

    def test_failed_backup_releases_the_site_and_leaves_no_partial_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            for step in ('wp', 'encrypt'):
                def fail():
                    if step == 'encrypt':
                        (project / 'out/snapshot.age').write_bytes(b'partial')
                    raise RuntimeError('failed')
                with self.subTest(step=step), self.assertRaises(RuntimeError):
                    self.run_backup(project, **{step: fail})
                self.assertFalse((project / 'public/wp/.maintenance').exists())
                self.assertFalse((project / 'out/snapshot.age').exists())

    def test_failed_staging_sync_stays_locked_without_expiry_until_a_sync_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            source = self.run_backup(project)
            identity = project / 'key';identity.write_text('test')
            scrub = project / 'scrub.php';scrub.write_text('<?php')
            lock = project / 'public/wp/.maintenance'
            def decrypt(argv):
                Path(argv[argv.index('--output') + 1]).write_bytes(source.read_bytes())
            for fails in (True, False):
                def wp(settings, *args):
                    if args[:3] == ('option', 'get', 'home'):
                        return b'https://target.test'
                    if args[0] == 'eval':
                        return b'staging' if 'environment' in args[1] else b'blocked'
                    self.assertMaintenance(lock, True)
                    os.utime(lock, (1, 1))
                    if args[0] == 'eval-file' and fails:
                        raise RuntimeError('scrub failed')
                    return b''
                with self.subTest(fails=fails), patch.object(ops, 'wp', side_effect=wp), patch.object(ops, 'command', side_effect=decrypt):
                    arguments = ({'project': project, 'uploads': project / 'uploads'}, source, identity, 'https://target.test')
                    if fails:
                        with self.assertRaisesRegex(RuntimeError, 'remains in maintenance'):
                            ops.restore(*arguments, staging=True, scrub_script=scrub)
                        self.assertMaintenance(lock, True, 'Unscrubbed data must never come online by itself.')
                    else:
                        ops.restore(*arguments, staging=True, scrub_script=scrub)
                        self.assertFalse(lock.exists())

    def test_log_monitor_uses_cursor_and_sends_only_generic_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            log = tmp / 'app.log';log.write_text('INFO startup\n')
            settings = {'health_url':'https://target.test/health','log_file':str(log),'state_file':str(tmp / 'state.json'),'alert_recipient':'ops@example.invalid','sendmail':'/no/real/message'}
            class Response(io.BytesIO):
                status = 200
            with patch.object(ops, 'open_health', side_effect=lambda *a, **kw:Response(b'{"status":"ok"}')):
                self.assertEqual(ops.monitor(settings), 0)
                with log.open('a') as stream:stream.write('PHP Fatal password=private_secret\n')
                with patch.object(ops.subprocess, 'run') as send:
                    send.return_value.returncode = 0
                    self.assertEqual(ops.monitor(settings), 1)
                    self.assertNotIn(b'private_secret', send.call_args.kwargs['input'])
                    with log.open('a') as stream:
                        stream.write('PHP Fatal password=another_private_secret\n')
                    self.assertEqual(ops.monitor(settings), 0)
                    self.assertEqual(send.call_count, 1)
                self.assertEqual(ops.monitor(settings), 0)
                log.write_text('Uncaught fresh\n')
                with patch.object(ops.subprocess, 'run') as send:
                    send.return_value.returncode = 0
                    self.assertEqual(ops.monitor(settings), 1)

    def test_failed_alert_is_retried_after_log_rotation_and_then_acknowledged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'app.log'
            state = root / 'state.json'
            log.write_text('INFO baseline\n')
            settings = {'health_url': 'https://target.test/health', 'log_file': str(log),
                        'state_file': str(state), 'alert_recipient': 'ops@example.invalid'}
            class Response(io.BytesIO):
                status = 200
            with patch.object(ops, 'open_health', side_effect=lambda *a, **kw: Response(b'{"status":"ok"}')), patch.object(ops.subprocess, 'run') as send:
                self.assertEqual(ops.monitor(settings), 0)
                with log.open('a') as stream:
                    stream.write('PHP Fatal password=private_secret\n')
                send.return_value.returncode = 75
                with self.assertRaisesRegex(RuntimeError, 'Alert delivery failed'):
                    ops.monitor(settings)
                self.assertTrue(json.loads(state.read_text())['pending_alert'])
                self.assertEqual(state.stat().st_mode & 0o777, 0o600)
                self.assertNotIn('private_secret', state.read_text())
                log.rename(root / 'app.log.1')
                log.write_text('INFO rotated and healthy\n')
                send.return_value.returncode = 0
                self.assertEqual(ops.monitor(settings), 1)
                self.assertEqual(send.call_count, 2)
                self.assertFalse(json.loads(state.read_text())['pending_alert'])
                self.assertEqual(ops.monitor(settings), 0)
                self.assertEqual(send.call_count, 2)


    def test_rotating_monolog_logs_allow_a_quiet_day_and_keep_per_file_cursors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = {'health_url': 'https://target.test/health',
                        'log_glob': str(root / 'production-????-??-??.log'),
                        'state_file': str(root / 'cursor.json'),
                        'alert_recipient': 'ops@example.invalid'}
            class Response(io.BytesIO):
                status = 200
            with patch.object(ops, 'open_health', side_effect=lambda *a, **kw: Response(b'{"status":"ok"}')), patch.object(ops.subprocess, 'run') as send:
                send.return_value.returncode = 0
                # RotatingFileHandler creates a file only when it emits a record.
                self.assertEqual(ops.monitor(settings), 0)
                send.assert_not_called()
                yesterday = root / 'production-2026-10-01.log'
                yesterday.write_text('production.ERROR: private_secret\n')
                self.assertEqual(ops.monitor(settings), 1)
                self.assertEqual(ops.monitor(settings), 0)
                today = root / 'production-2026-10-02.log'
                today.write_text('WARNING healthy\n')
                with yesterday.open('a') as stream:
                    stream.write('production.CRITICAL: late error\n')
                self.assertEqual(ops.monitor(settings), 1)
                self.assertEqual(ops.monitor(settings), 0)
                with today.open('a') as stream:
                    stream.write('PHP Fatal fresh\n')
                self.assertEqual(ops.monitor(settings), 1)
                self.assertEqual(ops.monitor(settings), 0)
                self.assertEqual(send.call_count, 3)
                self.assertNotIn(b'private_secret', send.call_args.kwargs['input'])
                self.assertNotIn('private_secret', (root / 'cursor.json').read_text())

    def test_rotating_log_directory_must_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = {'health_url': 'https://target.test/health',
                        'log_glob': str(Path(directory) / 'missing/production-*.log'),
                        'state_file': str(Path(directory) / 'cursor.json'),
                        'alert_recipient': 'ops@example.invalid'}
            class Response(io.BytesIO):
                status = 200
            with patch.object(ops, 'open_health', return_value=Response(b'{"status":"ok"}')), patch.object(ops.subprocess, 'run') as send:
                send.return_value.returncode = 0
                self.assertEqual(ops.monitor(settings), 1)
                send.assert_called_once()

    def test_empty_recipient_never_attempts_delivery(self):
        with patch.object(ops, 'open_health', side_effect=OSError), patch.object(ops.subprocess, 'run') as send:
            with self.assertRaisesRegex(ValueError, 'alert_recipient'):
                ops.monitor({'health_url':'https://target.test/health'})
            send.assert_not_called()

    def test_repeated_locations_alert_again_after_24_hours_without_retaining_messages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'app.log'
            state = root / 'state.json'
            log.write_text('PHP Fatal historic-secret in /srv/releases/old.1/plugin.php:12\n')
            settings = {'health_url': 'https://target.test/health', 'log_file': str(log),
                        'state_file': str(state), 'alert_recipient': 'ops@example.invalid'}
            class Response(io.BytesIO):
                status = 200
            with patch.object(ops, 'open_health', side_effect=lambda *a, **kw: Response(b'{"status":"ok"}')), \
                    patch.object(ops.subprocess, 'run') as send, patch.object(ops.time, 'time') as clock:
                send.return_value.returncode = 0
                clock.return_value = 1700000000
                self.assertEqual(ops.monitor(settings), 0)
                send.assert_not_called()
                for seconds, release, expected in [(10, 'old.1', 1), (80000, 'new.2', 0), (86411, 'new.2', 1)]:
                    clock.return_value = 1700000000 + seconds
                    with log.open('a') as stream:
                        stream.write(f'PHP Fatal changing-private-secret in /srv/releases/{release}/plugin.php:12\n')
                    self.assertEqual(ops.monitor(settings), expected)
                self.assertEqual(send.call_count, 2)
                with log.open('a') as stream:
                    stream.write('production.CRITICAL: private-message in /srv/releases/new.2/plugin.php:12\n')
                    stream.write('PHP Fatal another-secret in /srv/releases/new.2/other.php:42\n')
                self.assertEqual(ops.monitor(settings), 1)
                self.assertEqual(send.call_count, 3)
                persisted = state.read_text()
                self.assertNotIn('secret', persisted)
                self.assertNotIn('plugin.php', persisted)
                self.assertTrue(all(len(key) == 64 for key in json.loads(persisted)['log_error_seen']))


if __name__ == '__main__':
    unittest.main()
