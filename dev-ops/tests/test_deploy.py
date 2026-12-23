import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

NATIVE_DEPLOYER = Path(os.environ.get('SYMPRESS_DEPLOYER_PROBE',
                                    str(Path(__file__).parents[2] / 'deployment/vendor/bin/dep')))


class DeployTest(unittest.TestCase):
    @unittest.skipUnless(NATIVE_DEPLOYER.is_file() and shutil.which('php-fpm8.5') and shutil.which('cgi-fcgi'),
                         'Native recovery fixture requires installed Deployer 8 and PHP-FPM 8.5.')
    def test_native_workers_restore_published_release_and_unlock_after_refresh_failures(self):
        from failed_deploy_probe import run_case
        for failure in ('reload', 'reset', 'recovery_reset'):
            with self.subTest(failure=failure):
                evidence = run_case(Path(__file__).parents[2], NATIVE_DEPLOYER.resolve(), 'php-fpm8.5', failure)
                self.assertEqual(evidence['current'], 'old')
                self.assertEqual(evidence['fpm_build'], 'old')
                self.assertTrue(evidence['unlocked'])

    @unittest.skipUnless(NATIVE_DEPLOYER.is_file() and shutil.which('php-fpm8.5') and shutil.which('cgi-fcgi'),
                         'Native lock fixture requires installed Deployer 8 and PHP-FPM 8.5.')
    def test_native_workers_preserve_foreign_lock_and_release_own_lock_before_publication(self):
        from failed_deploy_probe import run_case
        for failure in ('before_lock', 'lock_conflict', 'before_switch'):
            with self.subTest(failure=failure):
                evidence = run_case(Path(__file__).parents[2], NATIVE_DEPLOYER.resolve(), 'php-fpm8.5', failure)
                self.assertFalse(evidence['published_new'])
                self.assertEqual(evidence['current'], 'old')
                self.assertEqual(evidence['unlocked'], failure == 'before_switch')

    def test_payload_is_upload_data_and_recipe_tools_remain_trusted(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = Path(directory)
            (payload / 'vendor').mkdir()
            (payload / 'public/wp').mkdir(parents=True)
            (payload / 'vendor/autoload.php').write_text('<?php throw new Exception("poison");')
            (payload / 'public/wp/wp-load.php').write_text('<?php throw new Exception("poison");')
            result = self.probe('deploy:upload', SYMPRESS_RELEASE_DIRECTORY=directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['uploads'][0]['source'], directory + '/')

    def test_refresh_failure_can_restore_only_a_previously_published_release(self):
        environment = {'DEPLOY_PATH': '/srv/fixture', 'PROBE_PREVIOUS_RELEASE': '/srv/fixture/releases/old'}
        untouched = self.probe('deploy:recover-published', **environment)
        self.assertNotIn('unlock', json.loads(untouched.stdout)['commands'])
        self.assertFalse(any('mv -Tf' in command for command in json.loads(untouched.stdout)['commands']))
        owned = self.probe('deploy:recover-published', PROBE_LOCK_ACQUIRED='1', **environment)
        self.assertEqual(json.loads(owned.stdout)['commands'][-1], 'unlock')
        restored = self.probe('deploy:recover-published', PROBE_PUBLISHED='1', PROBE_LOCK_ACQUIRED='1', **environment)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        commands = json.loads(restored.stdout)['commands']
        self.assertTrue(any('mv -Tf' in command and '/releases/old' in command for command in commands))
        self.assertTrue(any('systemctl reload' in command for command in commands))
        self.assertEqual(commands[-1], 'unlock')

    @unittest.skipUnless(shutil.which('rsync'), 'Native upload filtering requires rsync.')
    def test_upload_preserves_package_var_files_and_excludes_only_project_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            payload, destination = Path(directory) / 'payload', Path(directory) / 'destination'
            for name in ('vendor/autoload.php', 'public/wp/wp-load.php',
                         'vendor/library/var/reference.php', 'public/wp-content/plugins/plugin/var/code.php',
                         'var/cache/private.php', '.env', 'vendor/library/.env',
                         'public/wp-content/uploads/private.jpg'):
                path = payload / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture')
            result = self.probe('deploy:upload', SYMPRESS_RELEASE_DIRECTORY=str(payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            options = json.loads(result.stdout)['uploads'][0]['options']['options']
            subprocess.run(['rsync', '-a', *options, str(payload) + '/', str(destination)], check=True)
            self.assertTrue((destination / 'vendor/library/var/reference.php').is_file())
            self.assertTrue((destination / 'public/wp-content/plugins/plugin/var/code.php').is_file())
            for excluded in ('var', '.env', 'vendor/library/.env', 'public/wp-content/uploads'):
                self.assertFalse((destination / excluded).exists(), excluded)

    def test_release_identity_uses_commit_and_stable_deployment_base(self):
        result = self.probe('deploy:environment', DEPLOY_PATH='/srv/fixture', GITHUB_SHA='a' * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        command = json.loads(result.stdout)['commands'][-1]
        self.assertIn('release-' + 'a' * 40 + '-42', command)
        self.assertIn('SYMPRESS_PROJECT_DIR=/srv/fixture', command)

    def probe(self, mode='graph', **environment):
        with tempfile.TemporaryDirectory() as directory:
            recipe = Path(directory) / 'recipe'
            recipe.mkdir()
            (recipe / 'common.php').write_text('<?php')
            return subprocess.run(
                ['php', '-d', 'display_errors=stderr', str(Path(__file__).with_name('deploy_probe.php')), directory, mode],
                env=os.environ | environment, text=True, capture_output=True, timeout=10)

    def test_deploy_and_rollback_reload_fpm_after_switching_code(self):
        result = self.probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        recipe = json.loads(result.stdout)
        order = recipe['deploy']
        self.assertLess(order.index('deploy:fpm-check'), order.index('deploy:release'))
        self.assertLess(order.index('deploy:prepare-tools'), order.index('deploy:release'))
        self.assertLess(order.index('deploy:lock'), order.index('deploy:prepare-tools'))
        self.assertLess(order.index('deploy:symlink'), order.index('deploy:refresh'))
        self.assertLess(order.index('deploy:refresh'), order.index('deploy:cleanup'))
        self.assertIn('deploy:fpm-check', recipe['hooks']['before']['rollback'])
        self.assertIn('deploy:prepare-tools', recipe['hooks']['before']['rollback'])
        self.assertIn('deploy:refresh', recipe['hooks']['after']['rollback'])
        self.assertEqual(recipe['hooks']['after']['deploy:lock'], ['deploy:mark-locked'])
        self.assertEqual(recipe['refresh'], ['deploy:fpm-reload', 'deploy:opcache-reset', 'deploy:published-health'])

    def test_reload_uses_noninteractive_sudo_and_checks_service(self):
        result = self.probe('deploy:fpm-reload', SYMPRESS_FPM_SERVICE='php8.5-fpm-custom')
        self.assertEqual(result.returncode, 0, result.stderr)
        recipe = json.loads(result.stdout)
        self.assertEqual(recipe['service'], 'php8.5-fpm-custom')
        self.assertEqual(recipe['commands'], [
            'sudo -n /usr/bin/systemctl reload {{php_fpm_service}}',
            '/usr/bin/systemctl is-active --quiet {{php_fpm_service}}'])
        self.assertEqual(self.probe('deploy:fpm-reload', PROBE_FAIL_RELOAD='1').returncode, 17)

    def test_opcache_reset_executes_in_private_fpm_pool(self):
        result = self.probe('deploy:opcache-reset')
        self.assertEqual(result.returncode, 0, result.stderr)
        command = json.loads(result.stdout)['commands'][0]
        self.assertIn('cgi-fcgi -bind -connect {{php_fpm_socket}}', command)
        self.assertIn('SCRIPT_FILENAME={{sympress_tools_path}}/opcache-reset.php', command)
        self.assertIn('set -o pipefail', command)

    def test_prepublication_policy_runs_in_fpm_instead_of_wp_cli(self):
        result = self.probe('deploy:health')
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = json.loads(result.stdout)['commands']
        self.assertIn('wp-cli.phar core is-installed', commands[0])
        self.assertIn('SCRIPT_FILENAME={{sympress_tools_path}}/verify-runtime.php', commands[1])
        self.assertIn('SYMPRESS_RELEASE_PATH={{release_path}}', commands[1])
        self.assertIn('cgi-fcgi -bind -connect {{php_fpm_socket}}', commands[1])
        self.assertFalse(any('DISALLOW_FILE_EDIT' in command for command in commands))

    def test_published_health_runs_from_current_after_switch_and_rollback(self):
        result = self.probe('deploy:published-health')
        self.assertEqual(result.returncode, 0, result.stderr)
        command = json.loads(result.stdout)['commands'][0]
        self.assertIn('set -o pipefail; env -i', command)
        self.assertIn('SYMPRESS_RELEASE_PATH={{current_path}}', command)
        self.assertIn('cgi-fcgi -bind -connect {{php_fpm_socket}}', command)
        self.assertIn('| (cd {{current_path}} && {{bin/php}} wp-cli.phar eval-file {{sympress_tools_path}}/verify-build.php)', command)

    def test_failed_reset_still_reloads_fpm_after_switch(self):
        result = self.probe('deploy:refresh', PROBE_FAIL_RESET='1')
        self.assertEqual(result.returncode, 17)
        commands = json.loads(result.stdout)['commands']
        self.assertIn('systemctl reload', commands[0])
        self.assertIn('is-active', commands[1])
        self.assertIn('cgi-fcgi', commands[2])
        self.assertEqual(len(commands), 3)

    def test_retained_release_needs_no_helper_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            retained = root / 'releases' / 'old'
            retained.mkdir(parents=True)
            current = root / 'current'
            current.symlink_to(retained)
            result = self.probe('deploy:prepare-tools', DEPLOY_PATH=directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            recipe = json.loads(result.stdout)
            self.assertEqual(recipe['tools'], '{{deploy_path}}/shared/sympress-tools')
            for upload in recipe['uploads']:
                destination = Path(upload['destination'].replace(
                    '{{sympress_tools_path}}', str(root / 'shared/sympress-tools')))
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(Path(upload['source']).read_bytes())
                self.assertNotIn(current, destination.parents)
            self.assertEqual(len(recipe['uploads']), 3)
            self.assertFalse((retained / 'dev-ops').exists())
            self.assertEqual(current.resolve(), retained)
            self.assertIn('0750', recipe['commands'][0])
            self.assertTrue(all('chmod 0640' in command for command in recipe['commands'][1:]))

    def test_no_release_replaces_one_with_an_incomplete_restore(self):
        locked = self.probe('deploy:restore-lock-check', PROBE_PREVIOUS_RELEASE='grep finds the lock')
        self.assertIn('restore or staging sync', locked.stderr)
        self.assertNotEqual(locked.returncode, 0)
        unlocked = self.probe('deploy:restore-lock-check')
        self.assertEqual(unlocked.returncode, 0, unlocked.stderr)
        hooks = json.loads(unlocked.stdout)['hooks']['before']
        self.assertIn('deploy:restore-lock-check', hooks['deploy:symlink'])
        self.assertIn('deploy:restore-lock-check', hooks['rollback'])
        # deploy.php searches for this text.
        self.assertIn('$upgrading = INF', (Path(__file__).parents[1] / 'operations.py').read_text())

    def test_log_group_membership_is_checked_before_release_changes(self):
        result = self.probe('deploy:fpm-check', SYMPRESS_LOG_GROUP='fixture-logs')
        self.assertEqual(result.returncode, 0, result.stderr)
        recipe = json.loads(result.stdout)
        self.assertEqual(recipe['log_group'], 'fixture-logs')
        self.assertEqual(recipe['commands'][0], 'getent group {{log_group}} >/dev/null')
        self.assertEqual(recipe['commands'][1], 'command -v setfacl >/dev/null')
        self.assertIn('id -nG {{php_user}}', recipe['commands'][2])
        self.assertIn('id -nG |', recipe['commands'][3])
        self.assertTrue(all('grep -Fxq {{log_group}}' in command for command in recipe['commands'][2:4]))

    def test_monitor_gets_only_traversal_permissions_on_log_ancestors(self):
        result = self.probe('deploy:permissions', PROBE_DOCTOR_JSON=self.doctor_report(('production.readable.0', 'unknown')))
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = json.loads(result.stdout)['commands']
        self.assertEqual(commands[:3], [
            'setfacl -m g:{{log_group}}:--x {{deploy_path}}',
            'setfacl -m g:{{log_group}}:--x {{deploy_path}}/shared',
            'setfacl -m g:{{log_group}}:--x {{deploy_path}}/shared/var'])
        self.assertFalse(any('setfacl' in command and '.env' in command for command in commands))

    def test_shared_permissions_touch_only_entries_of_the_deploy_user(self):
        # PHP-FPM owns the media and logs it writes; chgrp/chmod on them fails for the deploy user.
        result = self.probe('deploy:permissions', PROBE_DOCTOR_JSON=self.doctor_report(('production.readable.0', 'unknown')))
        self.assertEqual(result.returncode, 0, result.stderr)
        shared = [command for command in json.loads(result.stdout)['commands']
                  if '/shared/' in command and ('chgrp' in command or 'chmod' in command)]
        self.assertEqual(len(shared), 6)
        for command in shared:
            self.assertRegex(command, r'^find \S+/shared/\S+ -user "\$\(id -u\)" ')
        self.assertTrue(all('chgrp -h ' in command for command in shared if 'chgrp' in command))

    @staticmethod
    def doctor_report(*checks):
        return json.dumps({'environment': 'production', 'exit': 2, 'checks': [
            {'id': 'kernel.cache', 'status': 'pass', 'detail': ''},
            {'id': 'production.wordpress-hardening-activation', 'status': 'unverified', 'detail': ''},
            *({'id': check_id, 'status': status, 'detail': ''} for check_id, status in checks)]})

    def test_kernel_cache_is_not_made_group_writable(self):
        result = self.probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('var/cache', json.loads(result.stdout)['writable_dirs'])

    def test_ssh_agent_is_not_forwarded_to_deploy_hosts(self):
        result = self.probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIs(json.loads(result.stdout)['forward_agent'], False)

    def test_php_user_doctor_tolerates_only_acl_readability_unknowns(self):
        accepted = self.probe('deploy:permissions', PROBE_DOCTOR_JSON=self.doctor_report(
            ('production.readable.0', 'unknown'), ('production.readable.1', 'unknown')))
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        command = json.loads(accepted.stdout)['commands'][-1]
        self.assertIn('sudo -n -u {{php_user}} {{bin/php}}', command)
        self.assertIn('--php-user={{php_user}} --json', command)
        self.assertIn('|| test $? -eq 2', command)
        for check_id, status in (('kernel.cache', 'unknown'), ('production.readable.0', 'fail'),
                                 ('production.app-secret', 'fail'), ('production.env-dir-readonly', 'fail'),
                                 ('production.env-dir-readonly', 'unknown')):
            with self.subTest(check=check_id, status=status):
                rejected = self.probe('deploy:permissions', PROBE_DOCTOR_JSON=self.doctor_report((check_id, status)))
                self.assertEqual(rejected.returncode, 17)
                self.assertIn(check_id, rejected.stderr)
        for report in ('', 'not json', json.dumps({'checks': []}),
                       json.dumps({'checks': {'first': {'id': 'kernel.cache', 'status': 'pass'}}}),
                       self.doctor_report(('kernel.cache', 'invalid-status')),
                       self.doctor_report(('', 'pass'))):
            with self.subTest(report=report):
                self.assertEqual(self.probe('deploy:permissions', PROBE_DOCTOR_JSON=report).returncode, 17)

    def test_invalid_log_group_fails_before_remote_commands(self):
        result = self.probe('deploy:fpm-check', SYMPRESS_LOG_GROUP='logs;touch injected')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')

    def test_invalid_socket_fails_before_remote_commands(self):
        result = self.probe('deploy:opcache-reset', SYMPRESS_FPM_SOCKET='/tmp/fpm.sock;touch injected')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')

    def test_invalid_service_fails_before_remote_commands(self):
        result = self.probe('deploy:fpm-reload', SYMPRESS_FPM_SERVICE='php; touch injected')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()
