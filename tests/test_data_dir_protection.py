#!/usr/bin/env python3
"""
Tests for data_dir_protection (overrides/data-dirs.conf + nginxtune integration):

- the rules deny the backup, export, log and private-upload folders plugins
  protect with .htaccess, in the root install and in a subdirectory, and leave
  ordinary uploads, the folders listed as not covered and look-alike names alone;
- the file holds only server-level `if (...) { return 403; }` checks;
- nginxtune includes it in every server block when enabled, is idempotent,
  removes it when disabled and on cleanup, and undoes it if nginx -t fails;
- optional real-nginx test (runs when `nginx` is in PATH): 403/200 over HTTP,
  encoded and dot-segment paths, and internal redirects into a protected folder
  (try_files fallback, X-Accel-Redirect from an upstream).

    python3 -m unittest discover -s tests -v
"""

import http.client
import importlib.machinery
import importlib.util
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONF = REPO / "overrides" / "data-dirs.conf"


def load(name):
    loader = importlib.machinery.SourceFileLoader(name, str(REPO / "modules" / name))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ngx = load("nginxtune")
nc = load("nginxconf")
LOG = logging.getLogger("test-data-dirs")
LOG.addHandler(logging.NullHandler())


def _regexes():
    text = CONF.read_text()
    pats = re.findall(r'^if \(\$uri ~\* "((?:[^"\\]|\\.)*)"\) \{ return 403; \}$', text, re.M)
    lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    assert len(pats) == len(lines), lines
    return [re.compile(p, re.I) for p in pats]


def _blocked(uri):
    return any(r.search(uri) for r in _regexes())


class DataDirRuleTests(unittest.TestCase):
    """Python's re agrees with PCRE on these patterns (classes and alternation)."""

    BLOCKED = [
        # UpdraftPlus
        "/wp-content/updraft/backup_2026-12-03-1200_Site_abcdef123456-db.gz",
        "/wp-content/updraft/log.abcdef123456.txt", "/wp-content/updraft/",
        "/wp-content/updraft", "/blog/wp-content/updraft/x-plugins.zip",
        "/WP-CONTENT/UPDRAFT/X.GZ",
        # WPvivid (both default locations)
        "/wp-content/wpvividbackups/site_wpvivid-abc_2026-12-03-12-00_backup_all.zip",
        "/wp-content/uploads/wpvividbackups/x.zip", "/shop/wp-content/wpvividbackups/wpvivid_log/x.txt",
        # BackWPup
        "/wp-content/uploads/backwpup-a1b2c3-backups/2026-12-03_db.sql.gz",
        "/wp-content/uploads/backwpup-a1b2c3-logs/backwpup_log_x.html",
        "/wp-content/uploads/backwpup-a1b2c3-temp/manifest.json",
        # WP Migrate, Advanced Database Cleaner
        "/wp-content/uploads/wp-migrate-db/site-migrate-20261203.sql.gz",
        "/wp-content/uploads/wp-migrate-db/site-migrate-20261203.sql",
        "/wp-content/uploads/adbc_uploads/x.txt", "/wp-content/uploads/adbc_uploads_a1b2c3/logs.txt",
        # WP All Import
        "/wp-content/uploads/wpallimport/uploads/0123456789abcdef0123456789abcdef/customers.csv",
        "/wp-content/uploads/wpallimport/history/12_products.xml", "/wp-content/uploads/wpallimport/",
        "/wp-content/uploads/wpallimport", "/wp-content/uploads/sites/2/wpallimport/files/feed.xlsx",
        "/shop/wp-content/uploads/wpallimport/logs/7.html",
        # WooCommerce, Contact Form 7
        "/wp-content/uploads/woocommerce_uploads/2026/12/ebook.pdf",
        "/wp-content/uploads/woocommerce_uploads/", "/wp-content/uploads/wc-logs/fatal-errors-2026-12-03.log",
        "/wp-content/uploads/wc-logs/index.html", "/wp-content/uploads/wpcf7_uploads/123/cv.pdf",
        # multisite subsites
        "/wp-content/uploads/sites/2/woocommerce_uploads/2026/12/ebook.pdf",
        "/wp-content/uploads/sites/14/wc-logs/fatal-errors-2026-12-03.log",
        "/wp-content/uploads/sites/3/wpcf7_uploads/1/cv.pdf", "/wp-content/uploads/sites/2/wp-migrate-db/x.sql.gz",
        "/wp-content/uploads/sites/2/backwpup-a1b2c3-backups/x.zip", "/wp-content/uploads/sites/2/wpvividbackups/x.zip",
        # Wordfence
        "/wp-content/wflogs/rules.php", "/wp-content/wflogs/config-synced.php", "/wp-content/wflogs/attack-data.php",
        # WP Time Capsule, Backup Migration
        "/wp-content/uploads/tCapsule/backups/site-backup.sql.0123456789abcdef-wptc-secret.gz",
        "/wp-content/uploads/tCapsule/", "/wp-content/tCapsule/backups/x.sql.gz",
        "/wp-content/uploads/sites/2/tCapsule/backups/x.sql.gz",
        "/wp-content/backup-migration-DwJetn05xK/backups/BM_Backup_2022-09-15_15_48_38_abc.zip",
        "/wp-content/backup-migration-DwJetn05xK/backups/latest.log", "/wp-content/backup-migration-a1b2c3",
        # WebToffee Import Export
        "/wp-content/webtoffee_import/temp_order_1650358158.csv",
        "/wp-content/webtoffee_export/order-export-2026-12-01-12-45-33-abc.csv",
        "/wp-content/webtoffee_iew_log/2_order_import_2024-07-31 07 21 55 AM.log", "/wp-content/webtoffee_import",
        "/shop/wp-content/webtoffee_export/product_export.csv",
        # WooCommerce product CSV exporter leftovers
        "/wp-content/uploads/wc-product-export-8-3-2020-1583648829959.csv",
        "/wp-content/uploads/sites/2/wc-product-export-1-1-2026-1.csv",
        "/blog/wp-content/uploads/WC-PRODUCT-EXPORT-1-1-2026-1.CSV",
    ]
    ALLOWED = [
        "/", "/index.php", "/wp-admin/admin-ajax.php", "/wp-content/uploads/2026/12/photo.jpg",
        "/wp-content/uploads/2026/12/catalog.zip", "/wp-content/themes/t/style.css",
        "/wp-content/plugins/updraftplus/js/updraft-admin.js",
        "/wp-content/plugins/woocommerce/assets/js/frontend/cart.js",
        "/wp-content/plugins/wordfence/css/x.css",
        # look-alike names that are not the protected folders
        "/wp-content/updraft-guide/", "/wp-content/uploads/updraft/x.jpg", "/blog/updraft/",
        "/wp-content/uploads/woocommerce_uploads.jpg", "/wp-content/uploads/woocommerce-placeholder.png",
        "/wp-content/uploads/wc-logs-guide.pdf", "/wp-content/uploads/backwpup.png",
        "/wp-content/wflogs-old.txt", "/wp-content/uploads/2026/12/wp-migrate-db.png",
        "/shop/?filter=updraft", "/wp-content/uploads/wpcf7_captcha/x.png",
        "/wp-content/uploads/sites/2/2026/12/photo.jpg", "/wp-content/uploads/sites/x/woocommerce_uploads/a.pdf",
        "/wp-content/uploads/sites/2/woocommerce_uploads.jpg",
        # folders intentionally left out (direct-URL downloads)
        "/wp-content/ai1wm-backups/site-20261203.wpress", "/wp-content/backups-dup-lite/x_archive.zip",
        "/wp-content/uploads/gravity_forms/1-abc/2026/12/cv.pdf",
        "/wp-content/uploads/wpallexport/exports/0123456789abcdef0123456789abcdef/reviews.xml",
        # look-alikes for WP All Import
        "/wp-content/uploads/wpallimport-guide.pdf", "/wp-content/uploads/2026/12/wpallimport/x.jpg",
        # MailPoet links subscriber exports directly
        "/wp-content/uploads/wysija/temp/export-0123456789abcdef.csv",
        "/wp-content/uploads/mailpoet/MailPoet_export_abcd.csv",
        # plugin code and look-alikes for the new folders
        "/wp-content/plugins/backup-backup/includes/initializer.php",
        "/wp-content/plugins/wp-time-capsule/wp-time-capsule.php",
        "/wp-content/plugins/product-import-export-for-woo/assets/js/x.js",
        "/wp-content/uploads/tCapsule.png", "/wp-content/backup-migration.png",
        "/wp-content/webtoffee_import-guide.pdf",
        # product exports that were uploaded on purpose (month folders) or are not CSV
        "/wp-content/uploads/2023/11/wc-product-export-21-11-2023-1700565197862.csv",
        "/wp-content/uploads/wc-product-export-guide.pdf",
    ]

    def test_blocks(self):
        for uri in self.BLOCKED:
            self.assertTrue(_blocked(uri), uri)

    def test_allows(self):
        for uri in self.ALLOWED:
            self.assertFalse(_blocked(uri), uri)

    def test_parses_as_server_level_checks_only(self):
        ds = nc.parse(CONF.read_text())
        self.assertTrue(ds)
        tops = [d for d in ds if d.depth == 0]
        inner = [d for d in ds if d.depth == 1]
        self.assertEqual(len(ds), len(tops) + len(inner))
        self.assertTrue(all(d.name == "if" and d.term == "{" for d in tops))
        self.assertEqual(len(inner), len(tops))
        self.assertTrue(all(d.name == "return" and d.args == ["403"] and d.ctx == ("if",) for d in inner))


class DataDirIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        names = (
            "SITES_DIR", "CACHE_EXCLUDES_DIR", "REDIRECTS_DIR", "OVERRIDES",
            "NGINX_CONF", "NGINX_LOCK", "FAILED_STATE", "OVERRIDES_STATE",
            "BACKUP_BASE", "WWW_DIR", "_test_nginx", "_reload_nginx",
            "log_preflight_ok", "_cacheexclude_mod", "_skip_logged",
        )
        saved = {k: getattr(ngx, k) for k in names}
        self.addCleanup(lambda: [setattr(ngx, k, v) for k, v in saved.items()])

        self.sites = self.tmp / "sites-enabled"
        self.ce = self.tmp / "cache-excludes"
        self.overrides = self.tmp / "overrides"
        for d in (self.sites, self.ce, self.overrides, self.tmp / "www", self.tmp / "redirects"):
            d.mkdir()
        for name in ("data-dirs.conf", "cms.conf"):
            shutil.copy2(REPO / "overrides" / name, self.overrides / name)

        ce_mod = load("nginxcacheexclude")
        ce_mod.CACHE_EXCLUDES_DIR = self.ce
        ce_mod.SITES_DIR = self.sites
        ngx._cacheexclude_mod = ce_mod

        ngx.SITES_DIR = self.sites
        ngx.CACHE_EXCLUDES_DIR = self.ce
        ngx.REDIRECTS_DIR = self.tmp / "redirects"
        ngx.OVERRIDES = self.overrides
        ngx.WWW_DIR = self.tmp / "www"
        ngx.NGINX_CONF = self.tmp / "nginx.conf"
        ngx.NGINX_LOCK = self.tmp / "nginx.lock"
        ngx.FAILED_STATE = self.tmp / "failed-run"
        ngx.OVERRIDES_STATE = self.tmp / "overrides-loaded"
        ngx.BACKUP_BASE = self.tmp / "backups"
        ngx.NGINX_CONF.write_text("http { include sites-enabled/*; }\n")
        ngx._skip_logged = None
        ngx._test_nginx = lambda: (True, "")
        ngx._reload_nginx = lambda logger: True
        ngx.log_preflight_ok = lambda logger, action: True

        self.inc = f"include {self.overrides}/data-dirs.conf;"
        self.on = {"nginx": {"features": {"data_dir_protection": True}}}
        self.off = {"nginx": {"features": {"data_dir_protection": False}}}

    def _vhost(self, domain, blocks=1):
        cf = self.sites / f"{domain}.conf"
        server = (
            "server {\n"
            f"    server_name {domain};\n"
            f'    root "{self.tmp}/www/{domain}";\n'
            f"    include vhost_includes/{domain}.conf;\n"
            "    location / { try_files $uri $uri/ /index.php?$args; }\n"
            "}\n"
        )
        cf.write_text(server * blocks)
        return cf

    def test_included_in_every_server_block_after_vhost_includes(self):
        cf = self._vhost("shop.example.com", blocks=2)
        self.assertTrue(ngx.apply_include_features(self.on, LOG))
        text = cf.read_text()
        self.assertEqual(text.count(self.inc), 2)
        for block in text.split("server {")[1:]:
            self.assertLess(block.index("include vhost_includes/"), block.index(self.inc))
            self.assertLess(block.index(self.inc), block.index("location /"))

    def test_idempotent_and_removed_when_disabled(self):
        cf = self._vhost("shop.example.com")
        original = cf.read_text()
        self.assertTrue(ngx.apply_include_features(self.on, LOG))
        self.assertFalse(ngx.apply_include_features(self.on, LOG))
        self.assertTrue(ngx.apply_include_features(self.off, LOG))
        self.assertEqual(cf.read_text(), original)
        self.assertFalse(ngx.apply_include_features(self.off, LOG))

    def test_independent_of_cms_protection(self):
        cf = self._vhost("shop.example.com")
        cms = f"include {self.overrides}/cms.conf;"
        both = {"nginx": {"features": {"data_dir_protection": True, "cms_protection": True}}}
        self.assertTrue(ngx.apply_include_features(both, LOG))
        self.assertIn(cms, cf.read_text())
        self.assertIn(self.inc, cf.read_text())
        self.assertTrue(ngx.apply_include_features({"nginx": {"features": {"cms_protection": True}}}, LOG))
        self.assertIn(cms, cf.read_text())
        self.assertNotIn(self.inc, cf.read_text())

    def test_default_conf_left_alone(self):
        cf = self._vhost("default")
        ngx.apply_include_features(self.on, LOG)
        self.assertNotIn(self.inc, cf.read_text())

    def test_cleanup_removes_include(self):
        cf = self._vhost("shop.example.com")
        ngx.apply_include_features(self.on, LOG)
        self.assertIn(self.inc, cf.read_text())
        ngx.cleanup(LOG)
        self.assertNotIn(self.inc, cf.read_text())

    def test_failed_nginx_test_undoes_include(self):
        cf = self._vhost("shop.example.com")
        original = cf.read_text()
        seen = []

        def fail_test():
            seen.append(self.inc in cf.read_text())
            return (False, "nginx: [emerg] test failure")

        ngx._test_nginx = fail_test
        ngx.run(self.on, LOG)
        self.assertEqual(seen, [True])
        self.assertEqual(cf.read_text(), original)


@unittest.skipUnless(shutil.which("nginx"), "nginx required")
class DataDirLiveNginxTests(unittest.TestCase):
    """The same rules in a real nginx, including an internal redirect."""

    def test_real_nginx(self):
        tmp = Path(tempfile.mkdtemp(prefix="wt-datadirs-live-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        os.chmod(tmp, 0o755)
        root = tmp / "public_html"
        files = {
            "wp-content/updraft/backup-db.gz": "secret",
            "wp-content/uploads/woocommerce_uploads/ebook.pdf": "secret",
            "wp-content/uploads/sites/2/woocommerce_uploads/ebook.pdf": "secret",
            "wp-content/uploads/sites/2/2026/12/photo.jpg": "public",
            "blog/wp-content/wflogs/rules.php": "secret",
            "wp-content/uploads/2026/12/photo.jpg": "public",
            "wp-content/ai1wm-backups/site.wpress": "public",
            "index.html": "home",
        }
        for rel, body in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
        for d, _, fs in os.walk(tmp):
            os.chmod(d, 0o755)
            for f in fs:
                os.chmod(Path(d) / f, 0o644)

        port = self._free_port()
        backend = self._free_port()
        conf = tmp / "nginx.conf"
        user = "user nobody;\n" if os.geteuid() == 0 else ""
        tmpdirs = "".join(
            f"    {k}_temp_path {tmp}/{k};\n" for k in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        conf.write_text(
            f"{user}worker_processes 1;\npid {tmp}/nginx.pid;\nerror_log {tmp}/error.log;\n"
            "events { worker_connections 64; }\n"
            "http {\n"
            f"    access_log off;\n{tmpdirs}"
            "    server {\n"
            f"        listen 127.0.0.1:{port};\n"
            f"        root {root};\n"
            f"        include {CONF};\n"
            # internal redirects into a protected folder: a try_files fallback
            # and an X-Accel-Redirect answer (WooCommerce's X-Accel method)
            "        location = /fallback { try_files /missing /wp-content/uploads/woocommerce_uploads/ebook.pdf; }\n"
            f"        location = /xaccel {{ proxy_pass http://127.0.0.1:{backend}; }}\n"
            "        location / { try_files $uri $uri/ =404; }\n"
            "    }\n"
            "    server {\n"
            f"        listen 127.0.0.1:{backend};\n"
            "        location / {\n"
            "            add_header X-Accel-Redirect /wp-content/uploads/woocommerce_uploads/ebook.pdf;\n"
            "            return 200 '';\n"
            "        }\n"
            "    }\n"
            "}\n"
        )
        t = subprocess.run(["nginx", "-t", "-p", str(tmp), "-c", str(conf)], capture_output=True, text=True)
        self.assertEqual(t.returncode, 0, t.stderr)
        proc = subprocess.Popen(["nginx", "-p", str(tmp), "-c", str(conf), "-g", "daemon off;"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)
        self.assertTrue(self._wait_ready(port, proc), (tmp / "error.log").read_text())

        expect = {
            "/wp-content/updraft/backup-db.gz": 403,
            "/wp-content/updraft/": 403,
            "/wp-content/uploads/woocommerce_uploads/ebook.pdf": 403,
            "/wp-content/uploads/%77oocommerce_uploads/ebook.pdf": 403,
            "/wp-content/uploads/2026/../woocommerce_uploads/ebook.pdf": 403,
            "/blog/wp-content/wflogs/rules.php": 403,
            "/wp-content/uploads/sites/2/woocommerce_uploads/ebook.pdf": 403,
            "/wp-content/uploads/sites/2/2026/12/photo.jpg": 200,
            "/fallback": 403,
            "/xaccel": 403,
            "/wp-content/uploads/2026/12/photo.jpg": 200,
            "/wp-content/ai1wm-backups/site.wpress": 200,
            "/": 200,
        }
        for path, status in expect.items():
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.request("GET", path)
            r = c.getresponse()
            r.read()
            c.close()
            self.assertEqual(r.status, status, path)

    @staticmethod
    def _free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    @staticmethod
    def _wait_ready(port, proc, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return False
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return True
            except OSError:
                time.sleep(0.05)
        return False


if __name__ == "__main__":
    unittest.main(verbosity=2)
