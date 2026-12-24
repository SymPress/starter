# Changelog

All notable changes to `sympress/starter` will be documented in this file.

The project follows semantic versioning once the first stable release is tagged.

## 1.2.13 — 2026-12-24

- Update the locked SymPress packages to their current fixes: kernel 1.1.26, monolog-bundle 1.1.12, runtime 1.3.8, wp-cli-console 1.0.8 and profiler 1.4.6.

## 1.2.12 — 2026-12-23

- Security: keep a target in maintenance without a time limit until a restore or staging sync has succeeded, including the scrub. WordPress ended the previous maintenance mode after ten minutes, so a long or failed sync could put unscrubbed customer data online. Deployments and rollbacks refuse to replace a release with an incomplete restore.
- End backup maintenance after the database export and the copy of the uploads instead of after compression and encryption, and renew it while they run.

## 1.2.11 — 2026-12-23

- Security: pass the host without a port to PHP in the production Nginx configuration, matching the cache key. Previously a request with a foreign port in the `Host` header could store a redirect for all visitors. Render the configuration again, reload Nginx and purge the page cache to activate this change.

## 1.2.10 — 2026-12-18

- Update affected Symfony components in the lock file to 8.1.15. Update locked Composer to 2.11.4 and composer/installers to 2.4.0.

## 1.2.9 — 2026-11-30

- Require Runtime 1.3.7 so PHP-FPM can verify read-only WordPress configuration and content during staging deployments.

## 1.2.8 — 2026-11-30

- Warm a private kernel cache as the PHP-FPM user for each release.
- Update the locked Symfony components to 8.1.12 for the November 25 security advisories.

## 1.2.7 — 2026-11-23

- Deploy: `deploy:permissions` changes only entries owned by the deploy user in shared `uploads` and `var/log`; deploys no longer fail once PHP-FPM has written media or logs there.
- Operations: `restore` gives the restored uploads the group and mode of the uploads directory it replaces, so nginx and PHP-FPM can read the media again.
- Release gate: reject multisite releases, which the CVE-2017-14990 audit waiver assumes (mirrors Demo).

## 1.2.6 — 2026-11-23

- Lock WordPress 7.1.5, which fixes the 19 WordPress Core advisories published on 2026-11-18 (one critical, four high). New projects no longer start on 7.1.4.
- Lock the current SymPress fix releases: Kernel 1.1.17, Runtime 1.3.4, Monolog Bundle 1.1.9, WP-CLI Console 1.0.5 and Profiler 1.4.3; refresh PHPUnit to 13.4.8.
- Require Kernel `^1.1.17` and Runtime `^1.3.4`, so a Kernel whose cache metadata the installed Runtime cannot read is no longer installable.
- Move the Composer advisory policy to `config.audit`, so Dependabot (Composer 2.9) and Composer 2.10+ write the same lock `content-hash` and Dependabot PRs pass `composer validate --strict`.

## 1.2.5 — 2026-11-16

- Write the staging debug log to `shared/var/log` outside the public web root.
- Mirror the nginx deny rules (uploads PHP, XML-RPC, dotfiles, logs) in `dev-ops/.htaccess`.
- Remove the stale `CVE-2022-3590` Composer audit waiver.
- Watch `deployment/composer.lock` with Dependabot.
- Limit the documented Doctor sudoers rule to one release directory.
- CI: pin `sympress/workflows` to v1.3.2 and run the operations safety tests on Ubuntu 24.04.

## 1.2.4 — 2026-11-13

- Refresh the locked Runtime, Kernel, Profiler, PHPStan and PHPUnit dependencies.

## 1.2.3 — 2026-11-06

- Use the Symfony 8.1.11 security patches released on November 4.

## 1.2.2 — 2026-10-30

- Patch the locked WordPress and PHPUnit security updates and refresh PHPStan.
- Refresh the locked SymPress packages and immutable CI dependencies.
- Use the project WP-CLI for DDEV smoke checks and preserve command failure propagation.
- Run production Doctor under the PHP identity after permission provisioning; configure the documented narrow sudo command.
- Advertise Starter 1.2.2 to the CLI and advance the fixed update-canary source baseline.

## 1.2.1 — 2026-10-16

- Require Kernel 1.1.10 and refresh the locked Symfony ExpressionLanguage, YAML and HttpFoundation dependencies to 8.1.9. This excludes the incomplete ExpressionLanguage nesting fix, preserves the YAML nesting limit and includes the HttpFoundation whitespace-separator correction.
- Advertise Starter 1.2.1 to the CLI and advance the fixed update-canary source baseline.

## 1.2.0 — 2026-10-08

- Remove the local Base MU and site-policy packages. Shared website policies now belong to the separately installed private Natterer-Schaeffner Security bundle; the public Starter has no private dependency.
- Verify published releases and rollback build IDs through the private PHP-FPM socket, retaining Core policy and database checks without a public health route.
- Refuse staging imports before decryption or mutation when no active WordPress mail guard is present.
- Advertise Starter 1.2.0 to the CLI and advance the fixed update-canary source baseline.

## 1.1.8 — 2026-10-06

- Advertise the stable Starter tag to the CLI; older remote catalog defaults do not override an explicitly selected version.
- Reserve immutable asset headers for fingerprinted theme/plugin build directories, keeping dated and fingerprinted uploads revalidatable.
- Anchor project runtime exclusions during upload without dropping package-internal `var` directories. Keep nested credential exclusions active.
- Advance the fixed update-canary source baseline to `v1.1.8`.

## 1.1.7 — 2026-10-06

- Verify published build IDs through the query REST route for plain and pretty permalinks.
- Match the nginx example's PHP-FPM socket to the deployment recipe.
- Exercise the actual HTTPS build verifier and manual rollback on the disposable deploy host.
- Advance the fixed update-canary source baseline to `v1.1.7`; dependency locks remain unchanged.

## 1.1.6 — 2026-10-06

- Require and lock Runtime 1.2.4 and Monolog Bundle 1.1.4.
- Exercise two complete deployments on an isolated SSH/MariaDB/FPM host in CI.
- Strip tracking-only queries from PHP request parameters and the nginx cache key while keeping semantic queries uncached.
- Advance the fixed update-canary source baseline to `v1.1.6`; preserve the production-doctor and private FPM checks from 1.1.5.

## 1.1.5 — 2026-10-06

- Keep the release-local kernel cache out of group-writable directories.
- Evaluate the PHP-user production doctor report and accept only cross-identity readability unknowns; reject failed and malformed checks.
- Disable SSH agent forwarding to deployment hosts.
- Check prepublication WordPress hardening and database access through the private FPM socket, where the web policy applies.
- Advance the fixed update-canary source baseline to `v1.1.5`; locked dependencies remain unchanged.

## 1.1.4 — 2026-10-05

- Require and lock Runtime 1.2.3 and Kernel 1.1.5, keeping outbound HTTP blocking opt-in and mutable cache metadata fresh without reader invalidation.
- Advance the fixed update-canary source baseline to `v1.1.4`.

## 1.1.3 — 2026-10-04

- Explicitly disable JIT while retaining OPcache in the supported WordPress production profile, with a real FPM regression for inherited configuration and request-time activation.
- Advance the fixed source baseline for update canaries to `v1.1.3`; Composer dependencies remain unchanged.

## 1.1.1 — 2026-10-03

- Preserve the browser's default payment permission so production headers do not disable checkout integrations using Payment Request.

## 1.1.0 — 2026-10-03

- Use Runtime 1.2's Composer-managed production policy and lock the released Runtime, Monolog security-audit and Profiler storage-permission fixes. Private Security is not required or loaded.
- Separate production hardening from opt-in legacy content cleanup; preserve ordinary feeds, comments, roles and block styles by default.
- Add report-only CSP, Permissions-Policy and COOP, FPM process/file restrictions, read-only container and split database-grant examples.
- Document repository threat boundaries, plugin admission and incident handling. HSTS remains opt-in after TLS validation; hosting/egress provisioning remains operator-owned.

## 1.0.0 — 2026-10-02

- Initial SymPress Starter package for Composer `create-project` and GitHub templates.
- DDEV-ready WordPress project setup with PHP 8.5, MariaDB 11.8, nginx-fpm, and `ddev.site` project URLs.
- Composer-managed WordPress core and base MU plugin package.
- PHPCS, PHPStan, PHPUnit, Composer audit, Dependabot/Renovate, and DDEV smoke-test workflows.
- Single `bin/console` command surface for setup, checks, diagnostics, reset, and performance smoke checks.
