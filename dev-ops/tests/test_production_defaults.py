import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import importlib.util
import urllib.request
import urllib.parse

spec = importlib.util.spec_from_file_location('operations', Path(__file__).parents[1] / 'operations.py')
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)
NGINX = shutil.which('nginx')
FPM = shutil.which('php-fpm8.5') or shutil.which('php-fpm')
OPENSSL = shutil.which('openssl')


class ProductionDefaultsTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('php'), 'The private WordPress verifier requires PHP.')
    def test_publication_verifier_rejects_failed_stale_malformed_and_oversized_fpm_reports(self):
        helper = Path(__file__).resolve().parents[1] / 'verify-build.php'
        code = r'''
define('WP_CLI', true);
define('SYMPRESS_KERNEL_BUILD_ID', 'release-probe');
class WP_CLI {
    public static function error($message) { fwrite(STDERR, $message); exit(17); }
    public static function success($message) { echo $message; }
}
require $argv[1];
'''
        healthy = json.dumps({'runtime_health': 'ok', 'build_id': 'release-probe'})
        header = 'Content-Type: application/json\r\n\r\n'
        for report, expected in [
            (header + healthy, 0), (header.replace('\r\n', '\n') + healthy, 0),
            ('Status: 503 Service Unavailable\r\n' + header + healthy, 17),
            ('Status: 301 Moved\r\n' + header + healthy, 17),
            (header + json.dumps({'runtime_health': 'ok', 'build_id': 'stale'}), 17),
            (header + json.dumps({'runtime_health': 'error', 'build_id': 'release-probe'}), 17),
            (header + json.dumps({'runtime_health': 'ok', 'build_id': None}), 17),
            (header + json.dumps({'runtime_health': 'ok', 'build_id': '../invalid'}), 17),
            (header + 'not-json', 17), (healthy, 17), ('', 17),
            ((header + healthy).ljust(4096), 0), ((header + healthy).ljust(4097), 17),
            ((header + healthy).ljust(1024 * 1024), 17),
        ]:
            with self.subTest(report=report[:160], length=len(report)):
                result = subprocess.run(['php', '-r', code, str(helper)], input=report,
                                        text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected:
                    self.assertNotIn('Published health matches', result.stdout)

    def test_nginx_and_recipe_use_the_same_default_fpm_socket(self):
        root = Path(__file__).resolve().parents[2]
        recipe = (root / 'deploy.php').read_text()
        default = re.search(r"set\('php_fpm_socket', getenv\('SYMPRESS_FPM_SOCKET'\) \?: '([^']+)'\)", recipe)
        self.assertIsNotNone(default)
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(['python3', str(root / 'dev-ops/render-nginx.py'), '--hostname', 'fixture.invalid',
                            '--root', '/srv/fixture', '--output', directory], check=True, capture_output=True)
            server = (Path(directory) / 'production-server.conf').read_text()
            self.assertIn('fastcgi_pass unix:' + default.group(1) + ';', server)

    def test_hsts_is_explicit_and_shared_headers_cover_all_locations(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            for enabled in (False, True):
                output = Path(directory) / str(enabled)
                command = ['python3', str(root / 'render-nginx.py'), '--hostname', 'fixture.invalid',
                           '--root', '/srv/fixture', '--output', str(output)]
                if enabled:
                    command.append('--hsts')
                subprocess.run(command, check=True, capture_output=True)
                rendered = '\n'.join(p.read_text() for p in output.glob('*.conf'))
                self.assertEqual('Strict-Transport-Security' in rendered, enabled)
                if enabled:
                    self.assertIn('Strict-Transport-Security', (output / 'security-headers.conf').read_text())
                    self.assertNotIn('includeSubDomains', rendered)
                    self.assertNotIn('preload;', rendered)

    @unittest.skipUnless(NGINX and FPM and OPENSSL, 'Isolated nginx/PHP-FPM fixture requires nginx, PHP-FPM and OpenSSL.')
    def test_real_php_responses_include_security_headers_with_optional_hsts(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='sympress_nginx_headers_') as directory:
            fixture = Path(directory)
            fixture.chmod(0o755)
            public = fixture / 'current/public'
            public.mkdir(parents=True)
            (public / 'index.php').write_text('<?php echo "private-header-fixture\\n"; echo json_encode(["query" => $_GET, "uri" => $_SERVER["REQUEST_URI"], "host" => $_SERVER["HTTP_HOST"]]);')
            certificate = fixture / 'certificate.pem'
            key = fixture / 'key.pem'
            subprocess.run([OPENSSL, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                            '-keyout', str(key), '-out', str(certificate), '-days', '1',
                            '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1'],
                           check=True, capture_output=True, timeout=15)
            identity = pwd.getpwnam('www-data') if os.geteuid() == 0 else pwd.getpwuid(os.geteuid())
            pool = fixture / 'fpm.conf'
            pool.write_text('[global]\ndaemonize = no\nerror_log = ' + str(fixture / 'fpm.log')
                            + '\n[fixture]\nuser = ' + identity.pw_name
                            + '\ngroup = ' + str(identity.pw_gid)
                            + '\nlisten = ' + str(fixture / 'fpm.sock')
                            + '\nlisten.mode = 0666\npm = static\npm.max_children = 1\n')
            with subprocess.Popen([FPM, '-F', '-y', str(pool)], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) as fpm:
                self.addCleanup(self.stop_process, fpm)
                deadline = time.monotonic() + 5
                while not (fixture / 'fpm.sock').exists() and fpm.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue((fixture / 'fpm.sock').exists(), 'Fixture FPM socket did not start.')
                try:
                    for enabled in (False, True):
                        with self.subTest(hsts=enabled):
                            self.assert_php_headers(root, fixture, certificate, key, enabled)
                finally:
                    self.stop_process(fpm)

    @unittest.skipUnless(FPM and shutil.which('cgi-fcgi'), 'The release gate fixture requires PHP-FPM and cgi-fcgi.')
    def test_release_gate_rejects_multisite(self):
        # The CVE-2017-14990 audit waiver relies on multisite signup being unavailable.
        gate = Path(__file__).resolve().parents[1] / 'verify-runtime.php'
        with tempfile.TemporaryDirectory(prefix='sympress_release_gate_') as directory:
            fixture = Path(directory)
            fixture.chmod(0o755)
            identity = pwd.getpwnam('www-data') if os.geteuid() == 0 else pwd.getpwuid(os.geteuid())
            pool = fixture / 'fpm.conf'
            pool.write_text('[global]\ndaemonize = no\nerror_log = ' + str(fixture / 'fpm.log')
                            + '\n[fixture]\nuser = ' + identity.pw_name
                            + '\ngroup = ' + str(identity.pw_gid)
                            + '\nlisten = ' + str(fixture / 'fpm.sock')
                            + '\nlisten.mode = 0666\npm = static\npm.max_children = 1\n')
            for multisite in ('false', 'true'):
                wp = fixture / 'releases' / ('multisite-' + multisite) / 'public/wp'
                wp.mkdir(parents=True)
                (wp / 'wp-load.php').write_text(
                    '<?php define("DISALLOW_FILE_MODS", true); define("WP_DEBUG_DISPLAY", false); define("FORCE_SSL_ADMIN", true); '
                    + 'function wp_get_environment_type() { return "production"; } function wp_is_file_mod_allowed($context) { return false; } '
                    + 'function is_multisite() { return ' + multisite + '; } '
                    + '$GLOBALS["wpdb"] = new class { public function get_var($query) { return "1"; } };')
            for path in fixture.rglob('*'):
                path.chmod(0o755)
            with subprocess.Popen([FPM, '-F', '-y', str(pool)], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) as fpm:
                self.addCleanup(self.stop_process, fpm)
                deadline = time.monotonic() + 5
                while not (fixture / 'fpm.sock').exists() and fpm.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue((fixture / 'fpm.sock').exists(), 'Fixture FPM socket did not start.')
                try:
                    for multisite, expected in (('false', 'ok'), ('true', 'error')):
                        with self.subTest(multisite=multisite):
                            response = subprocess.run(
                                [shutil.which('cgi-fcgi'), '-bind', '-connect', str(fixture / 'fpm.sock')],
                                env={'SCRIPT_FILENAME': str(gate), 'REQUEST_METHOD': 'POST',
                                     'SERVER_PROTOCOL': 'HTTP/1.1', 'REDIRECT_STATUS': '200',
                                     'SYMPRESS_RELEASE_PATH': str(fixture / 'releases' / ('multisite-' + multisite))},
                                capture_output=True, text=True, timeout=10, check=True)
                            self.assertIn('"runtime_health":"' + expected + '"', response.stdout)
                finally:
                    self.stop_process(fpm)

    def assert_php_headers(self, root, fixture, certificate, key, enabled):
        asset_paths = {
            '/wp-content/uploads/report-20261006.png': False,
            '/wp-content/uploads/app.abcdef0123456789.js': False,
            '/wp-content/themes/fixture/assets/app.abcdef0123456789.js': True,
            '/wp-content/plugins/fixture/dist/app.abcdef0123456789.js': True,
        }
        for path in asset_paths:
            file = fixture / 'current/public' / path.lstrip('/')
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('first')
        output = fixture / 'current/dev-ops/nginx'
        command = ['python3', str(root / 'render-nginx.py'), '--hostname', 'fixture.invalid',
                   '--root', str(fixture), '--output', str(output)]
        if enabled:
            command.append('--hsts')
        subprocess.run(command, check=True, capture_output=True, timeout=10)
        with socket.socket() as socket_handle:
            socket_handle.bind(('127.0.0.1', 0))
            port = socket_handle.getsockname()[1]
        server = (output / 'production-server.conf').read_text()
        server = server[server.index('server {', server.index('server {') + 1):]
        server = server.replace('listen 443 ssl;', f'listen 127.0.0.1:{port} ssl;')
        server = server.replace('/etc/letsencrypt/live/fixture.invalid/fullchain.pem', str(certificate))
        server = server.replace('/etc/letsencrypt/live/fixture.invalid/privkey.pem', str(key))
        server = server.replace('unix:/run/php/php8.5-fpm.sock', 'unix:' + str(fixture / 'fpm.sock'))
        server = server.replace('/var/log/nginx/', str(fixture) + '/')
        (output / 'production-server.conf').write_text(server)
        cache = (output / 'cache-http.conf').read_text().replace('/var/cache/nginx/wordpress', str(fixture / 'cache'))
        (output / 'cache-http.conf').write_text(cache.replace('WORDPRESS:100m', 'WORDPRESS:1m'))
        configuration = fixture / 'nginx.conf'
        configuration.write_text('worker_processes 1;\ndaemon off;\npid ' + str(fixture / 'nginx.pid')
                                 + ';\nerror_log ' + str(fixture / 'nginx.log')
                                 + ';\nevents {}\nhttp {\ninclude ' + str(output / 'cache-http.conf')
                                 + ';\ninclude ' + str(output / 'production-server.conf') + ';\n}\n')
        subprocess.run([NGINX, '-t', '-p', str(fixture), '-c', str(configuration)],
                       check=True, capture_output=True, timeout=10)
        context = ssl.create_default_context(cafile=str(certificate))
        with subprocess.Popen([NGINX, '-p', str(fixture), '-c', str(configuration)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as nginx:
            try:
                deadline = time.monotonic() + 5
                while True:
                    try:
                        with urllib.request.urlopen(f'https://127.0.0.1:{port}/index.php?fixture=1',
                                                    context=context, timeout=1) as response:
                            self.assertEqual(response.status, 200)
                            self.assertTrue(response.read().startswith(b'private-header-fixture\n'))
                            for name in ('X-Content-Type-Options', 'X-Frame-Options',
                                         'Content-Security-Policy', 'Referrer-Policy',
                                         'Content-Security-Policy-Report-Only',
                                         'Permissions-Policy', 'Cross-Origin-Opener-Policy'):
                                self.assertIsNotNone(response.headers.get(name), name)
                            self.assertIn("object-src 'none'", response.headers['Content-Security-Policy-Report-Only'])
                            self.assertEqual(response.headers['Content-Security-Policy'], "frame-ancestors 'self'")
                            self.assertEqual(response.headers['Cross-Origin-Opener-Policy'], 'same-origin-allow-popups')
                            self.assertEqual(response.headers['Permissions-Policy'],
                                             'camera=(), microphone=(), geolocation=()')
                            self.assertEqual(response.headers.get_all('Strict-Transport-Security'),
                                             ['max-age=31536000'] if enabled else None)
                        break
                    except urllib.error.URLError:
                        if nginx.poll() is not None or time.monotonic() >= deadline:
                            raise
                        time.sleep(0.02)
                with urllib.request.urlopen(f'https://127.0.0.1:{port}/index.php?utm_source=first&gclid=123', context=context) as first:
                    canonical = first.read()
                    data = json.loads(canonical.split(b'\n', 1)[1])
                    self.assertEqual(data['query'], [])
                    self.assertEqual(data['uri'], '/index.php')
                    self.assertEqual(first.headers['X-Nginx-Cache'], 'MISS')
                with urllib.request.urlopen(f'https://127.0.0.1:{port}/index.php?utm_source=second', context=context) as second:
                    self.assertEqual(second.headers['X-Nginx-Cache'], 'HIT')
                    self.assertEqual(second.read(), canonical)
                with urllib.request.urlopen(f'https://127.0.0.1:{port}/index.php?utm_source=mixed&s=search', context=context) as mixed:
                    self.assertEqual(mixed.headers['X-Nginx-Cache'], 'BYPASS')
                    data = json.loads(mixed.read().split(b'\n', 1)[1])
                    self.assertEqual(data['query'], {'utm_source': 'mixed', 's': 'search'})
                    self.assertEqual(data['uri'], '/index.php?utm_source=mixed&s=search')
                # The cache key has no port, so PHP must not see one: WordPress would answer with a cacheable redirect.
                foreign_port = urllib.request.Request(f'https://127.0.0.1:{port}/index.php?s=foreign-port',
                                                      headers={'Host': '127.0.0.1:1337'})
                with urllib.request.urlopen(foreign_port, context=context) as response:
                    self.assertEqual(json.loads(response.read().split(b'\n', 1)[1])['host'], '127.0.0.1')
                for path, immutable in asset_paths.items():
                    with urllib.request.urlopen(f'https://127.0.0.1:{port}{path}', context=context) as response:
                        self.assertEqual(response.read(), b'first')
                        control = response.headers['Cache-Control']
                        self.assertEqual('immutable' in control, immutable, path)
                        self.assertIn('31536000' if immutable else 'max-age=300', control)
                    if not immutable:
                        (fixture / 'current/public' / path.lstrip('/')).write_text('updated upload')
                        with urllib.request.urlopen(f'https://127.0.0.1:{port}{path}', context=context) as response:
                            self.assertEqual(response.read(), b'updated upload')
                            self.assertNotIn('immutable', response.headers['Cache-Control'])
            finally:
                self.stop_process(nginx)
                shutil.rmtree(fixture / 'cache', ignore_errors=True)

    @staticmethod
    def stop_process(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def test_persistent_http_failure_alerts_once_until_recovery(self):
        class Response(io.BytesIO):
            status = 200
        with tempfile.TemporaryDirectory() as directory:
            settings = {'health_url': 'https://fixture.invalid/health',
                        'state_file': str(Path(directory) / 'cursor.json'),
                        'alert_recipient': 'ops@example.invalid'}
            health = [False, False, False, True, False, False]
            calls = iter(health)
            with patch.object(ops, 'open_health',
                              side_effect=lambda *a, **k: Response(b'{"status":"ok"}' if next(calls) else b'{"status":"error"}')), \
                    patch.object(ops.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as send:
                self.assertEqual([ops.monitor(settings) for _ in health], [1, 1, 1, 0, 1, 1])
                self.assertEqual(send.call_count, 2)
                self.assertTrue(json.loads(Path(settings['state_file']).read_text())['health_alerted'])

    def test_http_only_monitor_retries_failed_delivery(self):
        class Response(io.BytesIO):
            status = 200
        with tempfile.TemporaryDirectory() as directory:
            settings = {'health_url': 'https://fixture.invalid/health',
                        'state_file': str(Path(directory) / 'cursor.json'),
                        'alert_recipient': 'ops@example.invalid'}
            with patch.object(ops, 'open_health', side_effect=lambda *a, **k: Response(b'{"status":"error"}')), \
                    patch.object(ops.subprocess, 'run', side_effect=[
                        subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0)]) as send:
                with self.assertRaises(RuntimeError):
                    ops.monitor(settings)
                self.assertEqual(ops.monitor(settings), 1)
                self.assertEqual(ops.monitor(settings), 1)
                self.assertEqual(send.call_count, 2)


    def test_health_requires_top_level_json_status_and_bounded_body(self):
        class Response(io.BytesIO):
            status = 200
        for body in [b'{"status":"error","diagnostic":{"status":"ok"}}', b'null', b'[]',
                     b'invalid json', b'{"status":"ok"}' + b' ' * 4096]:
            with self.subTest(body=body[:60]), tempfile.TemporaryDirectory() as directory:
                settings = {'health_url': 'https://fixture.invalid/health',
                            'state_file': str(Path(directory) / 'cursor.json'),
                            'alert_recipient': 'ops@example.invalid'}
                with patch.object(ops, 'open_health', return_value=Response(body)), \
                        patch.object(ops.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as send:
                    self.assertEqual(ops.monitor(settings), 1)
                    self.assertEqual(send.call_count, 1)

    def test_canonical_health_never_follows_redirects(self):
        request = ops.urllib.request.Request('https://fixture.invalid/health')
        for location in ['http://other.invalid/health', 'https://other.invalid/health',
                         'https://fixture.invalid/another-health']:
            with self.subTest(location=location), self.assertRaises(ops.urllib.error.HTTPError):
                ops.RejectHealthRedirect().redirect_request(request, io.BytesIO(), 302, 'Found', {}, location)


if __name__ == '__main__':
    unittest.main()
