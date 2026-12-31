# webservertune-enhance

**Version:** 0.7.2  
**Location:** `/opt/webservertune-enhance/`  
**Author:** rdbf

## Overview

webservertune-enhance is an automated configuration service for Enhance hosting control panel servers that handles both Nginx and OpenLiteSpeed webservers. It monitors for configuration changes and re-applies settings automatically without manual intervention, adding features and resolving limitations in how Enhance implements each webserver.

Future Enhance updates might break functionality, although checks are in place to prevent this. The service is compatible with all Enhance v12 releases, up to and including 12.25.14.

## Features

### General
- Single config file and service for both Nginx and OpenLiteSpeed
- Modifications applied server-wide for all websites
- Reversible changes via feature toggles — disable a feature to undo its changes
- Targeted processing — only modifies files when changes are actually needed
- Webserver transition detection — monitors for switches between Nginx and OLS and reloads automatically
- Automatic timestamped backups before any change, with rollback on failure
- Persistent logging: Per-site webserver access logs written to `/var/log/webservertune-enhance/sites/<UUID>/webserver.log` (Nginx; OLS still uses the old location, see Fork notes)
- PHP log persistence: Per-site PHP error logs written to `/var/log/webservertune-enhance/sites/<UUID>/php.log` (Nginx; OLS still uses the old location, see Fork notes)
- Cloudflare API health: Monitors all CF-managed domains cluster-wide for zones stuck in `Error` state and automatically re-applies the existing token via the Enhance API. Checks all websites across all servers in the cluster — only needs to run on one server.

### Nginx
- HTTP/3: QUIC listeners, Alt-Svc headers, and FastCGI HTTP_HOST in website vhosts
- QUIC directives: quic_bpf, quic_gso, and quic_retry managed in nginx.conf and conf.d/webservertune-enhance.conf (without ssl_early_data)
- Security directives: Secure SSL/TLS versions, basic hardening, and basic CMS/WordPress protection
- Persistent logging: Per-site access logs with optional Cloudflare real IP detection
- FastCGI cache settings: Configurable inactive timeout and cache validity period
- FastCGI clearing: Clear Nginx FastCGI cache directly from the filesystem when a WordPress update completes
- Cache exclusions: Per-domain `skip_cache` rules beyond what the Enhance panel allows (custom login pages, REST API, `/.well-known`), plus WooCommerce store/cart/checkout/account rules applied automatically to detected WooCommerce sites
- Client Max Body Size: Configurable maximum upload and request body size
- Redirects: Syncs and fixes redirect rules created in the Enhance UI to Nginx, per domain
- Systemd service: Adds config to fix default restart behaviour (5x max, then "dead forever") to keep restarting at slower pace forever

### OLS
- Persistent config: Enforces key/value settings in `httpd_config.conf`, re-applied automatically whenever Enhance overwrites the file
- 503 fixer: Monitors logs for http-503 spikes and triggers a PHP restart via the Enhance API when thresholds are met for a domain
- Redirects: Syncs and fixes redirect rules created in the Enhance UI to the relevant `.htaccess` file for each domain
- LSPHP setting: Sets LSAPI_CHILDREN per site via the Enhance API based on its NPROC cgroup limit

## Requirements

- Root access
- Enhance hosting environment
- Python 3.11+ (default on Ubuntu 24.04)
- Dependencies: `apt install inotify-tools python3-httpx python3-h2 acl` (`acl` provides `setfacl`, needed for Nginx persistent logging)
- Enhance installed updated Nginx (1.30.2) or OpenLiteSpeed (1.9.3)

## Installation

```bash
git clone https://github.com/rdbf/webservertune-enhance.git /opt/webservertune-enhance
cp /opt/webservertune-enhance/settings.conf.example /opt/webservertune-enhance/settings.conf
chmod 640 /opt/webservertune-enhance/settings.conf
nano /opt/webservertune-enhance/settings.conf
systemctl enable /opt/webservertune-enhance/webservertune-enhance.service
systemctl start webservertune-enhance
```

### Updates

```bash
cd /opt/webservertune-enhance
git pull
systemctl restart webservertune-enhance
```

If the version history notes "Config format changed", update `settings.conf` manually before restarting, otherwise the service will fail to start.

### Migration from nginxtune-enhance

1. Remove or comment out the nginxtune-enhance cron job: `crontab -e`
2. Follow the installation steps above, copying across your existing config values
3. Verify the service works correctly
4. Remove `/opt/nginxtune-enhance` if desired

### Verification

```bash
# Check service status
systemctl status webservertune-enhance

# Follow all logs
tail -f /var/log/webservertune-enhance/*.log

# Follow individual logs
tail -f /var/log/webservertune-enhance/webservertune-enhance.log
tail -f /var/log/webservertune-enhance/nginxtune.log
tail -f /var/log/webservertune-enhance/nginxredirects.log
tail -f /var/log/webservertune-enhance/fastcgiclear.log
tail -f /var/log/webservertune-enhance/olstune.log
tail -f /var/log/webservertune-enhance/ols503fix.log
tail -f /var/log/webservertune-enhance/olsredirects.log
tail -f /var/log/webservertune-enhance/olslsapi.log
tail -f /var/log/webservertune-enhance/cfapihealth.log
```

## Configuration

All settings are controlled through `settings.conf` in TOML format. All features are disabled by default, with FastCGI cache and Client Max Body Size set to match Enhance's defaults.

### API

| Setting | Default | Description |
|---------|---------|-------------|
| `enhance_url` | — | Enhance panel API URL |
| `enhance_org_id` | — | Enhance organisation UUID |
| `enhance_token` | — | Enhance API bearer token |
| `org_cache_ttl` | `3600` | Seconds between automatic org cache refreshes |

### General

| Setting | Default | Description |
|---------|---------|-------------|
| `log_level` | `INFO` | `DEBUG` (everything), `INFO` (normal operations), `WARNING` (errors only) |
| `debounce_seconds` | `10` | Seconds to wait after a file change before acting, to avoid reacting to partial writes - increase for servers with more sites |
| `persistent_logging` | `false` | Per-site webserver access log persistence to `/var/log/webservertune-enhance/sites/<UUID>/webserver.log` (root:adm, 0750). Nginx only in this fork; do not enable on OLS (see Fork notes). |
| `persistent_php_logs` | `false` | Per-site PHP error log persistence to `/var/log/webservertune-enhance/sites/<UUID>/php.log`. Nginx only in this fork; do not enable on OLS (see Fork notes). |
| `nginx_restart_manage` | `false` | Manages the nginx systemd service restart configuration |
| `nginx_redirects` | `false` | Sync Enhance UI redirect rules to Nginx include files, per domain |
| `ols_503fix_enable` | `false` | Load and start the OLS 503 fix module |
| `ols_redirects` | `false` | Sync Enhance UI redirect rules to per-domain `.htaccess` files |
| `ols_restart_manage` | `false` | Mitigates OLS restart loop due to "busy port 7080 bug" by checking restart count, stopping lshttpd. Needs automated restart after stopping (by cPFence for example) |
| `backup_retention_days` | `30` | Days to retain backups in `backups/nginx/` and `backups/ols/` |

### Nginx

| Setting | Default | Description |
|---------|---------|-------------|
| `http3_enable` | `false` | HTTP/3 support: QUIC listeners, Alt-Svc headers, FastCGI HTTP_HOST |
| `quic_directives_enable` | `false` | QUIC performance directives (`quic_bpf` in nginx.conf, `quic_gso` and `quic_retry` in `conf.d/webservertune-enhance.conf`) — requires `http3_enable = true`. Does not enable `ssl_early_data` (TLS 1.3 0-RTT is replayable without application-level `425 Too Early` handling and cannot be disabled per SNI vhost once set in `http {}`) |
| `ssl_upgrade` | `false` | Include `overrides/ssl.conf` — modern TLS 1.2/1.3 settings and `ssl_conf_command SignatureAlgorithms` restricting signatures to SHA-256 and stronger (dropping SHA-224 and SHA-1) |
| `server_hardening` | `false` | Include `overrides/hardening.conf` in vhosts and write `server_tokens off;` in `conf.d/webservertune-enhance.conf` (so `default_server` hides the Nginx version too; skipped if `server_tokens` is already set in `http {}` or in another `conf.d` file) |
| `cms_protection` | `false` | Include `overrides/cms.conf` — WordPress protection rules, as server-level checks on the normalised URI, so they apply whatever locations the vhost has and also to WordPress in a subdirectory: deny `wp-config*` and every copy of it (`.bak`, `.old`, `~`, swap files), readme/license/changelog files, database dumps and editor/backup copies (`.sql`, `.sql.gz`, `.bak`, `.old`, `.orig`, `.save`, `.swp`), archives in the document root or directly in `wp-content` (`backup.zip`, `site.tar.gz`, `.wpress`), log files under `wp-content` (`debug.log`, `uploads/wc-logs`) and `error_log` files anywhere, PHP in `wp-content/uploads` (and cache/upgrade/backup dirs) and direct PHP in `wp-includes` (except the TinyMCE loader and `ms-files.php`). Every other request is handled by the vhost as before. `xmlrpc.php` is not blocked, because Jetpack and the mobile apps need it |
| `data_dir_protection` | `false` | Include `overrides/data-dirs.conf` — deny direct web access to the folders where WordPress plugins keep backups, exports, logs and private uploads behind an `.htaccess` that Nginx ignores: `wp-content/updraft` (UpdraftPlus), `wpvividbackups` (WPvivid, in `wp-content` or `uploads`), `uploads/backwpup-*` (BackWPup), `uploads/wp-migrate-db` (WP Migrate), `uploads/adbc_uploads*` (Advanced Database Cleaner), `uploads/wpallimport` (WP All Import), `tCapsule` (WP Time Capsule), `backup-migration-*` (Backup Migration), `webtoffee_import`/`webtoffee_export`/`webtoffee_iew_log` (WebToffee Import Export), `wc-product-export-*.csv` in the uploads root (WooCommerce product exporter leftovers), `uploads/woocommerce_uploads` (downloadable products), `uploads/wc-logs`, `uploads/wpcf7_uploads` (Contact Form 7) and `wflogs` (Wordfence). Server-level checks on the normalised URI like `cms_protection`, independent of it. These plugins serve their own downloads through PHP, so wp-admin keeps working. Not covered, because their downloads are direct links: `ai1wm-backups`, `backups-dup-lite`/`backups-dup-pro`, `uploads/gravity_forms`, `uploads/wpallexport` (WP All Export's public export URL and Zapier integration redirect to the file), `uploads/wysija`/`uploads/mailpoet` (MailPoet subscriber exports); Backup Migration's "direct download" option stops working. Folders under `uploads` are also matched for multisite subsites (`uploads/sites/<id>/`). Internal redirects are checked too, so WooCommerce shops using the `X-Accel-Redirect/X-Sendfile` or `Redirect only` download method must switch to `Force downloads` |
| `real_ip_logging` | `false` | Log real visitor IPs via Cloudflare headers — requires `persistent_logging = true` in `[general]` |
| `connection_ip_logging` | `false` | Append the TCP peer address (`$realip_remote_addr`) and the Cloudflare Ray ID (`$http_cf_ray`) to the persistent log format, so you can tell requests that came through Cloudflare from direct-to-origin requests and spot spoofed `CF-Connecting-IP` / `X-Forwarded-For` values. Requires `persistent_logging = true` in `[general]` |
| `json_logging` | `false` | Write the Nginx persistent log as one JSON object per request (`log_format ... escape=json`), so a client cannot shift or inject fields through the User-Agent, referer or URL. Fields: `time`, `msec`, `ip`, `peer` (`$realip_remote_addr`), `cf_ray`, `country`, `host`, `method`, `uri`, `protocol`, `status`, `bytes_sent`, `body_bytes`, `request_bytes`, `referer`, `ua`, `cache`, `request_time`, `upstream_time`; all values are strings, unset ones are `""`. This covers every field of the Enhance/cPFence access log and of the text format, so `connection_ip_logging` has no effect with it. Requires `persistent_logging = true` in `[general]`. Switching it on or off rewrites the format line in place |
| `xmlrpc_protection` | `false` | Deny `xmlrpc.php` in any directory (include `overrides/xmlrpc.conf`, a server-level check like `cms_protection`) on WordPress vhosts that have no Jetpack plugin (`wp-content/plugins/jetpack*`). Detection runs like the WooCommerce cache-exclude detection, so a newly installed Jetpack is picked up on the next run (vhost change or service restart) |
| `xmlrpc_allow_domains` | `[]` | Vhosts (conf file names without `.conf`, e.g. `example.com`) that keep `xmlrpc.php` open to everyone, with or without Jetpack, e.g. for the WordPress mobile app or publishing tools |
| `xmlrpc_jetpack_ips_only` | `false` | With `xmlrpc_protection`, WordPress vhosts that have a Jetpack plugin keep `xmlrpc.php` open only to the WordPress.com / Jetpack servers (`overrides/xmlrpc-jetpack.conf`); everyone else gets `403`. The IP list ([jetpack.com/ips-v4.txt](https://jetpack.com/ips-v4.txt)) is a `geo` block in `overrides/xmlrpc-jetpack-http.conf`, included from `conf.d/webservertune-enhance.conf`. It matches `$remote_addr` after the realip module, so behind Cloudflare it checks the visitor's address. Clients that call `xmlrpc.php` directly (WordPress mobile app with a self-hosted login, desktop publishing tools) stop working on these sites; add them to `xmlrpc_allow_domains`. Jetpack's REST API (`/wp-json/`) is not affected |
| `woo_bot_protection` | `false` | Include `overrides/woo-bot.conf` on WordPress vhosts where WooCommerce is detected under `/var/www` (`wp-load.php` + `wp-content/plugins/woocommerce/woocommerce.php` as regular files in the docroot or the first 500 immediate directory entries — all files and hidden entries count toward the cap — walking every component with `O_NOFOLLOW`; Bedrock, custom `WP_CONTENT_DIR` and symlinked docroot/`wp-content` layouts are skipped safely; refreshes on the next run after a vhost change or service restart). Server-level crawl-hygiene checks on raw `$args` that return `403` before PHP-FPM for: **(1a)** crawlers/bots (including `ChatGPT-User`) hitting mutating cart or wishlist actions (`add-to-cart`, `remove_item`, `undo_item`, `add_to_wishlist`), **(1b)** aggressive/AI/Meta/SEO crawlers (`bingbot`, `YandexBot`, `Baiduspider`, Meta, AI and SEO bots) hitting faceted filter or price queries (`filter_*`, `query_type_*`, `min_price`, `max_price`, `rating_filter`, leaving Googlebot allowed on 1–2 value filters for canonical checks), **(2)** non-browser HTTPS clients hitting cart/wishlist actions without a same-host `Referer` or `Sec-Fetch-Site` header, and **(3)** HTTPS combinatorial filter crawl traps (3+ comma-separated values in one `filter_*` parameter without a same-host `Referer`; `Sec-Fetch-Site` is not an exemption here, because distributed residential-proxy crawlers send it). Rules 2 and 3 apply on `https://` only (browsers omit `Sec-Fetch-Site` on plain HTTP, so HTTP requests still reach Nginx-level HTTP→HTTPS redirects; this requires Nginx to receive HTTPS directly, e.g. Cloudflare Full/Strict, and an Nginx-level Force HTTPS redirect). Ordinary pages, OpenGraph previews, modern HTTPS browser direct cart links (email/ads/QR/bookmarks) and guest multi-select filters stay allowed. Note: this is crawl hygiene on raw query strings (not abuse/WAF enforcement against PHP-normalised parameter names or Store API POST requests), older browsers/embedded WebViews that omit `Sec-Fetch-Site` on cross-site links can still hit Rule 2, shared or bookmarked links with 3+ values in one filter hit Rule 3, and sites using `Referrer-Policy: no-referrer` (or `same-origin` stripped by a proxy) should be added to `woo_bot_allow_domains`, and tenants with a Cloudflare "Cache Everything" rule + status-code TTL should not cache `403` responses |
| `woo_bot_allow_domains` | `[]` | Vhosts (conf file names without `.conf`, e.g. `example.com`) excluded from `woo_bot_protection`, e.g. shops using server-side HTTP clients, `AdsBot-Google`/`Storebot-Google` ad landing URLs containing `?add-to-cart=`, or wanting agentic cart crawlers |
| `fastcgi_cache_inactive` | `60m` | FastCGI cache inactive timeout |
| `fastcgi_cache_valid` | `60m` | FastCGI cache validity period |
| `client_max_body_size` | `200m` | Maximum upload and request body size |
| `gzip_types` | `text/plain application/xml text/css text/javascript application/javascript` | Server-level `gzip_types` list in site vhosts (space-separated string or TOML list of MIME types). Enhance writes `gzip_types` inside each `server {}`, which overrides any `http {}` setting in `conf.d` and omits `application/json` and `image/svg+xml`. Empty/omitted keeps Enhance's default (and restores it on `cleanup`); `text/html` is skipped automatically because Nginx always compresses it |
| `gzip_vary` | `false` | Write `gzip_vary on;` in `conf.d/webservertune-enhance.conf` (so compressed responses send `Vary: Accept-Encoding`; skipped if `gzip_vary` is already set in `http {}` or in another `conf.d` file) |

### Nginx FastCGI Cache Clear

| Setting | Default | Description |
|---------|---------|-------------|
| `enabled` | `false` | Load and start the fastcgiclear module — Nginx only. Installs a mu-plugin (`assets/fastcgiclear.php`, redeployed on service restart) that sets a flag for clearing the site's cache on plugin/theme/core updates, published content and approved comments, key settings, menus (edited or deleted) and the Customizer, widget content, category and tag edits, media edits, block-theme Site Editor changes (templates, template parts, global styles, navigation, synced patterns), Elementor's CSS regeneration, and on WooCommerce changes that do not go through a product save: stock status changes (e.g. the last item sold), variation edits, price and stock-setting changes (backorders, manage stock, low-stock threshold) saved through the REST API or code, scheduled sale prices starting or ending (the daily run and, on WooCommerce 10.5+, each product's own schedule), stock going up (restocks, refunds, cancellations: the quantity box on product pages is capped at the stock, unless backorders are allowed), and stock quantity changes when the shop shows quantities (`Stock display format` "Always show", or "Only show when low" when the quantity is or was at the low-stock threshold; with "Never show", sales clear only on stock status changes; products whose backorders notify the customer always count as showing it, as the stock block shows "N left in stock"; quantities of zero or below never do). Each clear empties the whole site's cache, so a shop that always shows quantities is cleared on every sale. The flag is written once per request, when it ends, however many changes the request makes (bulk edits, imports, orders with many items); deleting drafts, revisions or internal posts, and comments that are not shown (pending, spam, editor and order notes), leave the cache alone. Administrators (`manage_options`) also get a **Clear cache** button in the toolbar (nonce-checked; Romanian label on Romanian sites; in wp-admin a notice says whether the flag could be written) |

### Nginx Cache Exclusions

Settings under `[nginx-cacheexclude]`. Writes per-domain `skip_cache` rules to `/opt/webservertune-enhance/cache-excludes/<domain>.conf`, included into each vhost after its `vhost_includes` line. The rules run in Nginx's rewrite phase and only ever raise `$skip_cache` to `1`, extending Enhance's built-in exclusions rather than replacing them.

Rules safe for any WordPress site are always written: custom login pages (`/login.*`), the REST API (`/wp-json/`), and `/.well-known.*`. WooCommerce rules (store/cart/checkout/account paths, matched as whole path segments so that `/cart-2/` and CartFlows steps are excluded but `/carti/` or `/cartea-…` stay cacheable, and the `woocommerce_items_in_cart` cookie) are written **only** to vhosts where WooCommerce is detected at the document root, because the cart-cookie rule would otherwise disable caching on non-WooCommerce sites.

This is a sub-module of `nginxtune`: file generation and the include injection both run inside `nginxtune`'s `run()` (guarded by its backup → `nginx -t` → reload/restore flow) and are cleared by its `cleanup()`. Detection therefore refreshes on service start, on any vhost add/remove/change, and on config changes — so installing WooCommerce on an existing site is picked up on the next vhost change or a service restart.

| Setting | Default | Description |
|---------|---------|-------------|
| `enabled` | `false` | Generate the per-domain cache-exclude files and inject their includes — Nginx only |
| `woocommerce` | `true` | Add WooCommerce-specific exclusions to detected WooCommerce sites |

### OLS Webserver Settings

Enforced key/value pairs in `httpd_config.conf`. Supports top-level keys under `[ols.general]` and named blocks such as `[ols.tuning]`. Block names must match exactly as they appear in `httpd_config.conf`. Several commented-out example values are included in `settings.conf.example` for reference. OLS in Enhance ignores / overrides some sections (like LSPHP) and other settings won't work at all due to the way OLS is implemented by Enhance.

| Setting | Default | Description |
|---------|---------|-------------|
| — | — | All settings are optional; only defined keys are enforced |

### OLS 503 Fix

| Setting | Default | Description |
|---------|---------|-------------|
| `window_seconds` | `30` | Sliding window in seconds for http-503 counting |
| `min_503_count` | `5` | Minimum http-503 count within the window before evaluating a restart |
| `min_503_percent` | `50` | Minimum percentage of recent requests that must be 503s to trigger a restart |
| `last_n_requests` | `10` | Request sample size for percentage calculation |
| `cooldown_seconds` | `60` | Minimum time between restarts for the same site to avoid rapid restart repeats |
| `scan_interval` | `1` | Log polling interval in seconds |

### OLS LSPHP Setting

| Setting | Default | Description |
|---------|---------|-------------|
| `enabled` | `false` | Load and start the olslsapi module — OLS only |
| `children_below_nproc` | `3` | lsapiChildren is set to nproc minus this value |
| `interval_seconds` | `21600` | How often to re-check and update all sites |

### Cloudflare API Health

| Setting | Default | Description |
|---------|---------|-------------|
| `enabled` | `false` | Load and start the cfapihealth module. Checks all websites across the cluster — only needs to be enabled on one server |
| `poll_interval_seconds` | `1800` | How often to check CF domain status |

## Backup System

- **Location**: `/opt/webservertune-enhance/backups/`
- **Validation**: Tests Nginx configuration with `nginx -t` before applying changes, checks OLS active state after applying changes
- **Rollback**: Nginx: every file the run wrote or removed (vhosts, `nginx.conf`, `conf.d/webservertune-enhance.conf`, cache-exclude files) is put back if validation or reload fails, and the same inputs are not retried for an hour unless something changes. OLS: restores from backup and restarts
- **Override updates**: when `overrides/*.conf` change (e.g. after `git pull`), the next run tests and reloads Nginx even if no vhost changed
- **Retention**: Configurable via `backup_retention_days` in `[general]`, applies to both Nginx and OLS

## Logging

Each component writes to its own log file in `/var/log/webservertune-enhance/`:

`INFO` is the default log level. `DEBUG` can add low-level inotify event detail.

### Persistent Logging

When `persistent_logging` is enabled, access logs are written to `/var/log/webservertune-enhance/sites/<UUID>/webserver.log`, a root-owned directory (root:adm, 0750) outside the webspace. The Nginx worker user (from the `user` directive, default `www-data`) gets search-only access through an ACL (`u:www-data:x`), because workers reopen log files themselves on `SIGUSR1`. Any `access_log` pointing below `/var/www/` is removed from the vhosts; with persistent logging enabled it is replaced by the new location. Persistent logging is only added to a vhost that has the Enhance access log with a valid webspace UUID and a `log_format`; otherwise no persistent lines are left in it. A vhost file is only rewritten when its content changes. For Nginx, an extended log format is used and when `real_ip_logging` is enabled, Cloudflare visitor IPs are logged instead of edge server IPs. When `connection_ip_logging` is enabled, two fields are appended at the end of each Nginx line: the address of the TCP connection before any real IP substitution (`$realip_remote_addr`), and the Cloudflare Ray ID (`$http_cf_ray`, `-` when absent). A request whose connection address is not a Cloudflare IP and has no Ray ID reached the origin directly. The first 12 fields are unchanged, so existing parsers keep working. For OLS, entries are tailed from `/var/local/enhance/webserver_logs/<UUID>.log`.

With `json_logging`, each Nginx line is a JSON object instead (see the table above). Parsers that read both formats can tell them apart by the first character (`{`).

When `persistent_php_logs` is enabled, PHP logs are written to `/var/log/webservertune-enhance/sites/<UUID>/php.log` - php-error.log for both webservers and php-fpm.log for Nginx. The sources inside the webspace are opened without following symlinks.

### Log Rotation

If log rotation is desired, create `/etc/logrotate.d/webservertune-enhance` with the following:

```
/var/log/webservertune-enhance/*.log
/var/log/webservertune-enhance/sites/*/webserver.log
/var/log/webservertune-enhance/sites/*/php.log
{
   rotate 15
   weekly
   missingok
   notifempty
   compress
   delaycompress
   copytruncate
}
```
Adjust settings as required, as this config saves 15 weekly logs. `/var/log/nginx/*.log` is left out because Ubuntu's own `/etc/logrotate.d/nginx` already rotates it (listing a file twice makes logrotate fail).

## Bugs, feature requests, fixes

- Please report any issues with functionality, or if you'd like to see an existing OLS/Nginx issue with Enhance fixed, if possible. The software has been tested and running on several Enhance clusters for a few months, but different clusters can have different designs and modifications, so it might behave unexpectedly.

## Known Issues

- The Nginx version that Enhance ships is built against an old OpenSSL version (v3.0.13 - 30 Jan 2024), meaning that quic/http3 performance will be poor at best.
- The CMS overrides can cause issues with the Enhance file manager when applied on the control panel, or block certain functionalities of your CMS.
- Slugs with queries ( ? ) cannot be handled by Nginx for redirection, they will not be applied, but only logged.

## Fork notes (andreik6v)

This fork is upstream [rdbf/webservertune-enhance](https://github.com/rdbf/webservertune-enhance) plus:

- `connection_ip_logging` for Nginx persistent logs (upstream PR #4)
- **TLS & header hardening:** `quic_directives_enable` no longer writes `ssl_early_data on;` to `nginx.conf` (TLS 1.3 0-RTT requests are replayable without application-level `Early-Data` / `425 Too Early` checks, and OpenSSL keeps the `default_server`'s `max_early_data` across SNI switches so a vhost cannot opt out); `overrides/ssl.conf` restricts `SignatureAlgorithms` via `ssl_conf_command` to SHA-256+ (`ECDSA`, `RSA-PSS`, `RSA`, `ed25519`, `ed448`), dropping SHA-224 and SHA-1 for TLS 1.2; and `server_hardening` also writes `server_tokens off;` in `http {}` so `default_server` hides the Nginx version as well
- `cms_protection` fix: deny-only rules, so PHP source is no longer served for allowlisted plugins; later rewritten as server-level checks that also cover WordPress in a subdirectory, backup copies, dumps, archives and log files, without the `location /wp-content/` wrapper that bypassed the vhost's `try_files` for missing files
- `xmlrpc_protection`: deny `xmlrpc.php` (in any directory) only on WordPress sites without Jetpack, with an allowlist
- `xmlrpc_jetpack_ips_only`: on WordPress sites with Jetpack, `xmlrpc.php` stays open only to the WordPress.com / Jetpack IP ranges (a `geo` list in `overrides/xmlrpc-jetpack-http.conf`, included from `conf.d/webservertune-enhance.conf`), so brute-force and pingback floods no longer reach PHP on those sites either
- `data_dir_protection`: deny web access to plugin backup, export, log and private-upload folders (`overrides/data-dirs.conf`) that rely on `.htaccess` on Apache/LiteSpeed
- `fastcgiclear` mu-plugin 1.2.0: clears the cache on WooCommerce stock status and visible stock quantity changes, variation edits and scheduled sales
- `fastcgiclear` mu-plugin 1.3.0: also clears on Site Editor changes, widget content, category/tag and media edits and Elementor CSS regeneration, and adds a **Clear cache** toolbar button for administrators; writes the flag once per request, ignores deleted drafts and hidden comments, and clears on price changes saved through the REST API or code, per-product sale schedules, restocks, comments added through the REST API or permanently deleted, and product attribute term edits
- `fastcgiclear` service: `clear.cache` is reset to `cache=cleared` before the cache is emptied, not after, so a request the site writes during the sweep is kept and triggers another clear instead of being overwritten. If the cache cannot be emptied, `cache=stale` is written back (retried on the next flag write or service restart) and the service ignores that one write, so a lasting failure does not loop
- `woo_bot_protection`: server-level WooCommerce bot & crawl-trap protection (`overrides/woo-bot.conf`), included only on detected WooCommerce vhosts, with an allowlist (`woo_bot_allow_domains`). Managed includes (`ssl`, `hardening`, `cms`, `xmlrpc`, `woo-bot`, redirects, cache-excludes) are now reconciled per `server` block using `nginxconf` directive offsets, so multi-`server`-block vhosts (e.g. split HTTP/HTTPS) protect every serving block
- **Safer Nginx runs.** A failed run (log destination check, `nginx -t`, reload) is undone from a record of every file it wrote or removed, cache-exclude files included; files that something else changed meanwhile, and vhosts Enhance deleted, are left alone. The inputs of a failed run (settings, code, vhosts, included files) are remembered in `/run/webservertune-enhance.failed-run`, so the undo no longer starts a restore → inotify → run → fail loop: the same inputs are not retried for an hour unless something changes. Runs, cleanup and `nginxredirects` share an exclusive lock (`/run/webservertune-enhance.nginx.lock`), so `nginx -t` or a reload never sees a half-applied config, and every config file is replaced atomically (temporary file + rename)
- **Security fix: root no longer follows symlinks in tenant webspaces.** `fastcgiclear` reads, writes and re-owns `clear.cache` and the mu-plugin only through `O_NOFOLLOW` directory/file descriptors and checks each file with `fstat` (regular file, one hard link). Ownership is handed to the site user only for a file or `mu-plugins` directory the service has just created; an existing entry must already belong to the site user, so a root- or other-owned file placed in the webspace is refused, never re-owned. The WordPress search is iterative and bounded (depth 6, 20000 directories, 50 installs per webspace), and FastCGI cache clearing only empties real directories directly below `/var/nginx_cache`, taken from the vhosts whose Enhance access log names the webspace (at most one `fastcgi_cache_path` each; none when caching is off for it). A hash directory nginx writes into during the clear is removed again at once, and the whole clear is retried up to three times; `clear.cache` is reset to `cache=cleared` only after a complete clear, otherwise it stays `cache=stale` and an error is logged. `mu-plugins` is created by a short-lived process running as the site user, so the service never re-owns a directory. Nginx persistent and PHP logs moved out of `/var/www/<UUID>/logs/` (which the site user can write, and where the nginx master opened files as root) into `/var/log/webservertune-enhance/sites/<UUID>/`. Nginx configuration is read with `modules/nginxconf`, a small tokenizer that follows nginx's own rules (quotes and `#` only at token start, escapes, `${var}`), so comments and argument text are never mistaken for directives. Before `nginx -t` (which opens every log file as root) the service follows the whole include graph and refuses to test or reload if any `access_log`/`error_log` resolves into `/var/www` (following every symlink hop) or if an `access_log` destination contains a variable, which cannot be judged in advance; `python3 modules/nginxconf` runs the same check by hand. Regression tests: `python3 -m unittest discover -s tests -v` (run them as root too).
- **http-level directives in `conf.d/webservertune-enhance.conf`** instead of a block in `nginx.conf`. Enhance's nginx package replaces `nginx.conf` on every update, so the Jetpack IP list went missing while the vhosts still used its variable, and Nginx did not start again after the restart that followed the update. Now such an update only loses `quic_bpf on;`, which the next run writes back. The block of an older version moves by itself on the first run. If `nginx.conf` does not include `conf.d/*.conf`, the block stays in `nginx.conf`. After the move, do not restore an older copy of `nginx.conf` that still has the block: `server_tokens` would be set twice and `nginx -t` would fail
- Without API credentials in `[api]`, the org cache build is skipped, so the modules that do not use the API start at once instead of after four minutes of retries
- **Not yet fixed in this fork — do not enable on OpenLiteSpeed:** `olstune` (persistent/PHP log copies and `_ensure_log_dir` inside `/var/www/<UUID>/logs/`) and `olsredirects` (writes `.htaccess` in the docroot as root) still follow symlinks the same way.

Install from this fork with `git clone https://github.com/andreik6v/webservertune-enhance.git /opt/webservertune-enhance`. Upstream changes are merged into `main` here.

## Version History

**0.7.2** — Fix for enhanceapi module to build org cache from 2 different sources, including reseller accounts.

**0.7.1** — Fix for where moved websites were not picked up for persistent logging until service restart on OLS.

**0.7.0** — Merge PR for fastcgi cache exclusions. Fix multi-domain rewrites for Nginx. Added OLS restart manage option, related to startup loop bug. Config format changed.

**0.6.4** — FastCGI cache clearing directly from the filesystem, removing the dependency on the Enhance API.

**0.6.3** — Fixes for all-domains OLS redirects, OLS startup loop (port 7080 already busy), Nginx failed state on modified orphaned vhosts.

**0.6.2** — Merge PR for fastcgiclear mu-plugin extra options. Bugfixes for API performance.

**0.6.1** — Fix HTTP/1.1 issue of communication with API from controlpanel server. Switch to httpx + h2 libraries for HTTP/2 to API. New dependencies must be installed before updating to this version.

**0.6.0** — Cloudflare API health monitoring. Shared internal API client. Config format changed.

**0.5.2** — Set LSAPI_CHILDREN per site based on NPROC cgroup limit. Config format changed.

**0.5.1** — QUIC directives moved to nginx.conf, including quic_gso. Config format changed.

**0.5.0** — OLS redirect sync from Enhance UI.

**0.4.0** — Nginx redirect sync from Enhance UI.

**0.3.0** — FastCGI cache clearing on WordPress update.

**0.2.1** — nginx systemd service restart management.

**0.2.0** — Persistent webserver/php logging for OLS/Nginx.

**0.1.0** — Initial release, merging nginx/ols/503 scripts, logs, and configs.

## Contributors

- [andreik6v](https://github.com/andreik6v) — FastCGI cache clearing: Trigger on various situations where content changes are applied. FastCGI exclusions.
- [dalet11](https://github.com/dalet11) — FastCGI cache clearing: Removed Enhance API dependency.
