<?php

declare(strict_types=1);

namespace Deployer;

require 'recipe/common.php';

set('application', 'sympress');
set('keep_releases', 5);
set('shared_files', []);
set('shared_dirs', ['public/wp-content/uploads', 'var/log']);
// var/cache stays release-private: Runtime's doctor rejects group-writable kernel caches.
set('writable_dirs', ['public/wp-content/uploads', 'var/log']);
set('writable_mode', 'chmod');
set('writable_chmod_mode', '0770');
set('allow_anonymous_stats', false);
set('php_user', getenv('SYMPRESS_PHP_USER') ?: 'www-data');
set('php_group', getenv('SYMPRESS_PHP_GROUP') ?: 'www-data');
set('log_group', getenv('SYMPRESS_LOG_GROUP') ?: 'sympress-log');
set('php_fpm_service', getenv('SYMPRESS_FPM_SERVICE') ?: 'php8.5-fpm');
set('php_fpm_socket', getenv('SYMPRESS_FPM_SOCKET') ?: '/run/php/php8.5-fpm.sock');
set('sympress_tools_path', '{{deploy_path}}/shared/sympress-tools');

// The reusable workflow builds the project before it loads deployment credentials.
// This recipe uploads that exact artifact and never clones/builds on production.
$hostname = getenv('DEPLOY_HOSTNAME') ?: 'example.invalid';
$user = getenv('DEPLOY_USER') ?: 'deploy';
$port = getenv('DEPLOY_PORT') ?: '22';
$path = getenv('DEPLOY_PATH') ?: '/srv/sympress';

if (!ctype_digit($port) || (int) $port < 1 || (int) $port > 65535) {
    throw new \RuntimeException('DEPLOY_PORT must be a valid TCP port.');
}

foreach (['php_user', 'php_group', 'log_group'] as $identity) {
    if (!preg_match('/^[a-z_][a-z0-9_-]*[$]?$/D', get($identity))) {
        throw new \RuntimeException('Invalid PHP identity or group.');
    }
}

if (!preg_match('/^[a-zA-Z0-9][a-zA-Z0-9_.@-]*$/D', get('php_fpm_service'))) {
    throw new \RuntimeException('Invalid PHP-FPM service name.');
}

if (!preg_match('~^/[A-Za-z0-9/_.-]+$~D', get('php_fpm_socket')) || str_contains(get('php_fpm_socket'), '..')) {
    throw new \RuntimeException('Invalid PHP-FPM socket path.');
}

if (!preg_match('~^/[A-Za-z0-9/_-]+$~D', $path)) {
    throw new \RuntimeException('DEPLOY_PATH must be an absolute simple path.');
}

foreach (['production', 'staging'] as $stage) {
    // Build output runs remotely during deploy; it must not reach the runner's SSH agent.
    host($stage)->setHostname($hostname)->setRemoteUser($user)->setPort((int) $port)->setForwardAgent(false)
        ->set('deploy_path', $path)->set('stage', $stage);
}

/**
 * Runtime checks another identity's access through POSIX modes only; when those allow it,
 * ACLs leave the result "unknown" (exit 2). Accept exactly that, nothing else.
 */
function assertPhpUserDoctor(string $output): void
{
    try {
        $report = json_decode($output, true, 16, JSON_THROW_ON_ERROR);
    } catch (\JsonException) {
        throw new \RuntimeException('Runtime doctor for the PHP-FPM identity returned no readable report.');
    }
    $checks = is_array($report) && is_array($report['checks'] ?? null) ? $report['checks'] : [];
    if ($checks === [] || !array_is_list($checks)) {
        throw new \RuntimeException('Runtime doctor for the PHP-FPM identity returned no checks.');
    }
    foreach ($checks as $check) {
        $id = is_array($check) && is_string($check['id'] ?? null) ? $check['id'] : '';
        $status = is_array($check) ? ($check['status'] ?? null) : null;
        // Same verdict as doctor's own exit code, minus the ACL-only readability unknowns.
        $tolerated = $status === 'unknown' && preg_match('/^production\.readable\.\d+$/D', $id) === 1;
        if ($id === '' || !in_array($status, ['pass', 'warning', 'not-applicable', 'unverified', 'unknown'], true)
            || ($status === 'unknown' && !$tolerated)) {
            throw new \RuntimeException('Runtime doctor for the PHP-FPM identity reported ' . (is_string($status) ? $status : 'invalid') . ' for ' . ($id !== '' ? $id : 'a check') . '.');
        }
    }
}

task('deploy:fpm-check', static function (): void {
    run('getent group {{log_group}} >/dev/null');
    run('command -v setfacl >/dev/null');
    run("id -nG {{php_user}} | tr ' ' '\\n' | grep -Fxq {{log_group}}");
    run("id -nG | tr ' ' '\\n' | grep -Fxq {{log_group}}");
    run('/usr/bin/systemctl is-active --quiet {{php_fpm_service}}');
    // Verify noninteractive privilege before publishing or rolling back code.
    run('sudo -n -l /usr/bin/systemctl reload {{php_fpm_service}}');
    run('test -x /usr/bin/cgi-fcgi && test -S {{php_fpm_socket}} && test -w {{php_fpm_socket}}');
});

task('deploy:fpm-reload', static function (): void {
    // CLI opcache_reset() cannot invalidate the FPM SAPI or its preload state.
    run('sudo -n /usr/bin/systemctl reload {{php_fpm_service}}');
    run('/usr/bin/systemctl is-active --quiet {{php_fpm_service}}');
});

task('deploy:prepare-tools', static function (): void {
    // Rollback targets may predate these helpers. Keep the candidate tools outside releases.
    foreach (['opcache-reset.php', 'verify-build.php', 'verify-runtime.php'] as $file) {
        if (!is_file(__DIR__ . '/dev-ops/' . $file) || !is_readable(__DIR__ . '/dev-ops/' . $file)) {
            throw new \RuntimeException('Candidate private FPM tools are unavailable.');
        }
    }
    run('test ! -L {{sympress_tools_path}} && install -d -m 0750 -g {{php_group}} {{sympress_tools_path}}');
    foreach (['opcache-reset.php', 'verify-build.php', 'verify-runtime.php'] as $file) {
        $temporary = '{{sympress_tools_path}}/.' . $file . '-' . bin2hex(random_bytes(8));
        upload(__DIR__ . '/dev-ops/' . $file, $temporary);
        run('chgrp {{php_group}} ' . $temporary . ' && chmod 0640 ' . $temporary
            . ' && mv -f ' . $temporary . ' {{sympress_tools_path}}/' . $file);
    }
});

task('deploy:opcache-reset', static function (): void {
    // Execute in the running FPM pool through its private Unix socket.
    run('set -o pipefail; env -i SCRIPT_FILENAME={{sympress_tools_path}}/opcache-reset.php '
        . 'SCRIPT_NAME=/opcache-reset.php REQUEST_METHOD=POST SERVER_PROTOCOL=HTTP/1.1 REDIRECT_STATUS=200 '
        . '/usr/bin/cgi-fcgi -bind -connect {{php_fpm_socket}} | grep -Fq ' . escapeshellarg('"opcache_reset":true'));
});

task('deploy:published-health', static function (): void {
    // Verify the active FPM build without requiring a public or private-package REST endpoint.
    $cacheStage = get('sympress_published', false) ? 'SYMPRESS_CACHE_STAGE={{stage}} ' : '';
    run('set -o pipefail; env -i SCRIPT_FILENAME={{sympress_tools_path}}/verify-runtime.php '
        . $cacheStage . 'SYMPRESS_RELEASE_PATH={{current_path}} SCRIPT_NAME=/verify-runtime.php REQUEST_METHOD=POST '
        . 'SERVER_PROTOCOL=HTTP/1.1 REDIRECT_STATUS=200 '
        . '/usr/bin/cgi-fcgi -bind -connect {{php_fpm_socket}} '
        . '| (cd {{current_path}} && {{bin/php}} wp-cli.phar eval-file {{sympress_tools_path}}/verify-build.php)');
});

task('deploy:refresh', ['deploy:fpm-reload', 'deploy:opcache-reset', 'deploy:published-health']);

task('deploy:remember-current', static function (): void {
    set('sympress_published', false);
    $previous = test('test -L {{current_path}}') ? trim(run('readlink -f {{current_path}}')) : '';
    if ($previous !== '' && !preg_match('~^' . preg_quote(get('deploy_path'), '~') . '/releases/[A-Za-z0-9._-]+$~D', $previous)) {
        throw new \RuntimeException('Current release must be inside the deployment release directory.');
    }
    set('sympress_previous_release', $previous);
});

task('deploy:restore-lock-check', static function (): void {
    // The lock of dev-ops/operations.py belongs to one release; another one would publish unscrubbed or partial data.
    if (test('grep -qsF ' . escapeshellarg('$upgrading = INF') . ' {{current_path}}/public/wp/.maintenance')) {
        throw new \RuntimeException('A restore or staging sync is running or incomplete. Complete it before switching releases.');
    }
});

task('deploy:mark-published', static function (): void {
    set('sympress_published', true);
});

task('deploy:mark-locked', static function (): void {
    set('sympress_lock_acquired', true);
});

task('deploy:recover-published', static function (): void {
    try {
        if (get('sympress_published', false) && get('sympress_previous_release', '') !== '') {
            $previous = escapeshellarg(get('sympress_previous_release'));
            $temporary = '{{deploy_path}}/.sympress-recover-' . bin2hex(random_bytes(8));
            run('ln -s ' . $previous . ' ' . $temporary . ' && mv -Tf ' . $temporary . ' {{current_path}}');
            set('sympress_published', false);
            invoke('deploy:refresh');
        }
    } finally {
        // A pre-lock failure must preserve another deployment's existing lock.
        if (get('sympress_lock_acquired', false)) {
            invoke('deploy:unlock');
            set('sympress_lock_acquired', false);
        }
    }
});

task('deploy:upload', static function (): void {
    // Tools and recipe come from the trusted checkout; the verified artifact is upload data.
    $payload = getenv('SYMPRESS_RELEASE_DIRECTORY') ?: __DIR__;
    if (!is_dir($payload) || !is_file($payload . '/vendor/autoload.php') || !is_file($payload . '/public/wp/wp-load.php')) {
        throw new \RuntimeException('Build and run composer runtime:setup before loading deploy credentials.');
    }
    upload(rtrim($payload, '/') . '/', '{{release_path}}', ['options' => [
        '--exclude=.git', '--exclude=.env*', '--exclude=auth.json', '--exclude=.npmrc',
        '--exclude=node_modules', '--exclude=.npm', '--exclude=.cache',
        '--exclude=/.ddev', '--exclude=/.github', '--exclude=/operations-state', '--exclude=/var',
        '--exclude=/public/wp-content/uploads', '--exclude=/deployment/vendor',
    ]]);
});

task('deploy:environment', static function (): void {
    // Doctor rejects symlinked env artifacts: snapshot the private shared secret.
    run('install -m 0600 {{deploy_path}}/shared/.env {{release_path}}/.env');
    $commit = getenv('GITHUB_SHA') ?: '';
    $buildId = 'release-' . (preg_match('/^[a-f0-9]{40}$/D', $commit) ? $commit . '-' : '') . get('release_name');
    if (!preg_match('/^[A-Za-z0-9._-]+$/D', $buildId)) {
        throw new \RuntimeException('Invalid immutable deployment build ID.');
    }
    run('printf ' . escapeshellarg("\nSYMPRESS_KERNEL_IMMUTABLE_CACHE=true\nSYMPRESS_KERNEL_BUILD_ID=" . $buildId
        . "\nSYMPRESS_PROJECT_DIR=" . get('deploy_path') . "\n") . ' >> {{release_path}}/.env');
});

task('deploy:cache-directory', static function (): void {
    $parent = '{{release_path}}/var/cache/{{stage}}';
    run('chgrp {{php_group}} {{release_path}} && chmod 0750 {{release_path}}');
    run('install -d -m 0750 -g {{php_group}} {{release_path}}/var {{release_path}}/var/cache ' . $parent);
    // Let only the PHP identity create the leaf, then restore the protected parent before booting.
    run('set -eu; cd ' . $parent . '; if [ ! -e kernel ] && [ ! -L kernel ]; then '
        . 'trap "setfacl -x u:{{php_user}} ." EXIT; setfacl -m u:{{php_user}}:-wx .; '
        . 'sudo -n -u {{php_user}} /usr/bin/mkdir -m 0700 ' . $parent . '/kernel; fi; '
        . 'test ! -L kernel && test -d kernel && test "$(stat -c %u:%a kernel)" = "$(id -u {{php_user}}):700"');
});

task('deploy:runtime', static function (): void {
    // Generate release-local config without executing a fresh-site installer.
    run('cd {{release_path}} && {{bin/php}} vendor/bin/runtime --skip wpcli --no-interaction');
    run('cd {{release_path}} && {{bin/php}} wp-cli.phar core is-installed');
    // Only an existing database may reach the normal db-check orchestration.
    run('cd {{release_path}} && {{bin/php}} vendor/bin/runtime --no-interaction');
    run('cd {{release_path}} && {{bin/php}} bin/console lint:container --no-interaction');
    run('cd {{release_path}} && {{bin/php}} vendor/bin/runtime dump-env ' . escapeshellarg(get('stage')) . ' --no-interaction');
    // Doctor runs after permission provisioning under the actual PHP identity.
});

task('deploy:permissions', static function (): void {
    // The monitor may traverse to shared logs without reading code or private .env files.
    foreach (['{{deploy_path}}', '{{deploy_path}}/shared', '{{deploy_path}}/shared/var'] as $ancestor) {
        run('setfacl -m g:{{log_group}}:--x ' . $ancestor);
    }
    // The deploy identity must be a member of php_group; the FPM identity reads code.
    $entries = 'find {{release_path}} -path {{release_path}}/var/cache/{{stage}}/kernel -prune -o ';
    run($entries . '-exec chgrp -h {{php_group}} {} +');
    run($entries . '-type d -exec chmod 0750 {} +');
    run($entries . '-type f ! -perm /111 -exec chmod 0640 {} +');
    run($entries . '-type f -perm /111 -exec chmod 0750 {} +');
    foreach (['public/wp-content/uploads' => '{{php_group}}', 'var/log' => '{{log_group}}'] as $path => $group) {
        // PHP-FPM owns what it writes here and setgid passes the group on; touch only deploy-user entries.
        $own = '{{deploy_path}}/shared/' . $path . ' -user "$(id -u)"';
        run('find ' . $own . ' -exec chgrp -h ' . $group . ' {} +');
        run('find ' . $own . ' -type d -exec chmod 2770 {} +');
        run('find ' . $own . ' -type f -exec chmod 0660 {} +');
    }
    run('cd {{release_path}} && umask 077 && sudo -n -u {{php_user}} {{bin/php}} '
        . '{{release_path}}/bin/console lint:container --no-interaction');
    // Exit 1 (fail) aborts here; exit 2 (unknown) is evaluated check by check below.
    assertPhpUserDoctor(run('cd {{release_path}} && (sudo -n -u {{php_user}} {{bin/php}} {{release_path}}/vendor/bin/runtime doctor --production --database-health '
        . '--php-user={{php_user}} --json --no-interaction || test $? -eq 2)'));
});

task('deploy:health', static function (): void {
    // Before switching current, validate the actual WP configuration and DB.
    run('cd {{release_path}} && {{bin/php}} wp-cli.phar core is-installed');
    // File-editing policy belongs to the web SAPI; Runtime intentionally exempts WP-CLI.
    run('set -o pipefail; env -i SCRIPT_FILENAME={{sympress_tools_path}}/verify-runtime.php '
        . 'SYMPRESS_RELEASE_PATH={{release_path}} SYMPRESS_CACHE_STAGE={{stage}} SCRIPT_NAME=/verify-runtime.php REQUEST_METHOD=POST '
        . 'SERVER_PROTOCOL=HTTP/1.1 REDIRECT_STATUS=200 '
        . '/usr/bin/cgi-fcgi -bind -connect {{php_fpm_socket}} | grep -Fq ' . escapeshellarg('"runtime_health":"ok"'));
});

task('deploy', [
    'deploy:info', 'deploy:fpm-check', 'deploy:setup', 'deploy:lock', 'deploy:prepare-tools', 'deploy:release',
    'deploy:upload', 'deploy:shared', 'deploy:environment', 'deploy:writable',
    'deploy:cache-directory', 'deploy:runtime', 'deploy:permissions', 'deploy:health', 'deploy:symlink', 'deploy:refresh', 'deploy:cleanup', 'deploy:unlock',
]);
// Deployer can remove the release once its PHP-owned private cache has been emptied.
before('deploy:cleanup', 'deploy:retire-caches');
task('deploy:retire-caches', static function (): void {
    $keep = get('keep_releases');
    if ($keep <= 0) {
        return;
    }
    foreach (array_slice(get('releases_list'), $keep) as $release) {
        if (!preg_match('/^[A-Za-z0-9][A-Za-z0-9._-]*$/D', $release)) {
            throw new \RuntimeException('Invalid release name during cache cleanup.');
        }
        $path = '{{deploy_path}}/releases/' . $release;
        run('test ! -L ' . $path . ' && test "$(readlink -f {{current_path}})" != "$(readlink -f ' . $path . ')"');
        foreach (['production', 'staging'] as $stage) {
            $suffix = '/var/cache/' . $stage . '/kernel';
            $cache = $path . $suffix;
            if (test('test -d ' . $cache . ' && test "$(realpath ' . $cache . ')" = "$(realpath ' . $path . ')"' . $suffix
                . ' && test "$(stat -c %u ' . $cache . ')" = "$(id -u {{php_user}})"')) {
                run('sudo -n -u {{php_user}} /usr/bin/find ' . $cache . ' -xdev -depth -mindepth 1 -delete');
                run('rmdir ' . $cache);
            }
        }
    }
});
before('rollback', 'deploy:fpm-check');
before('deploy:symlink', 'deploy:remember-current');
before('deploy:symlink', 'deploy:restore-lock-check');
before('rollback', 'deploy:restore-lock-check');
after('deploy:symlink', 'deploy:mark-published');
before('rollback', 'deploy:prepare-tools');
after('rollback', 'deploy:refresh');
after('deploy:failed', 'deploy:recover-published');
after('deploy:lock', 'deploy:mark-locked');
