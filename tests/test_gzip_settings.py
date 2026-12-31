#!/usr/bin/env python3
"""
Tests for gzip_types (nginxtune.apply_gzip_types) and gzip_vary
(nginxtune.apply_nginx_conf):

- Rewrites server-level gzip_types in site vhosts from a space-separated string
  or a TOML list, keeping custom MIME types such as application/json and
  image/svg+xml across Enhance vhost regenerations.
- Leaves default.conf, 000-* control panel vhosts, comments, and location-level
  gzip_types untouched.
- Strips text/html (always compressed by nginx) and deduplicates tokens; rejects
  malformed MIME types without touching vhosts.
- Writes gzip_vary on; in conf.d/webservertune-enhance.conf (or inline when
  conf.d is not loaded) unless already set in http {} or another conf.d file.
- cleanup() resets gzip_types to Enhance's default and removes gzip_vary; a
  failed nginx -t restores all files.

    python3 -m unittest discover -s tests -v
"""

import importlib.machinery
import importlib.util
import logging
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def load(name):
    loader = importlib.machinery.SourceFileLoader(name, str(REPO / "modules" / name))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ngx = load("nginxtune")
LOG = logging.getLogger("test-gzip-settings")
LOG.addHandler(logging.NullHandler())

EXTENDED_STR = (
    "text/plain application/xml text/css text/javascript "
    "application/javascript application/json image/svg+xml"
)
EXTENDED_LIST = EXTENDED_STR.split()


class GzipSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        names = (
            "SITES_DIR", "CACHE_EXCLUDES_DIR", "REDIRECTS_DIR", "OVERRIDES",
            "NGINX_CONF", "NGINX_LOCK", "FAILED_STATE", "OVERRIDES_STATE",
            "BACKUP_BASE", "WWW_DIR", "_test_nginx", "_reload_nginx",
            "log_preflight_ok", "_skip_logged", "apply_http3_enable",
            "apply_quic_gso_enable", "_apply_cache_excludes", "apply_include_features",
            "apply_logging_features", "apply_fastcgi_cache_settings",
            "apply_client_max_body_size",
        )
        saved = {k: getattr(ngx, k) for k in names}
        self.addCleanup(lambda: [setattr(ngx, k, v) for k, v in saved.items()])
        for d in ("sites-enabled", "conf.d", "cache-excludes", "redirects", "www"):
            (self.tmp / d).mkdir()
        ngx.SITES_DIR          = self.tmp / "sites-enabled"
        ngx.CACHE_EXCLUDES_DIR = self.tmp / "cache-excludes"
        ngx.REDIRECTS_DIR      = self.tmp / "redirects"
        ngx.WWW_DIR            = self.tmp / "www"
        ngx.OVERRIDES          = REPO / "overrides"
        ngx.NGINX_CONF         = self.tmp / "nginx.conf"
        ngx.NGINX_LOCK         = self.tmp / "nginx.lock"
        ngx.FAILED_STATE       = self.tmp / "failed-run"
        ngx.OVERRIDES_STATE    = self.tmp / "overrides-loaded"
        ngx.BACKUP_BASE        = self.tmp / "backups"
        ngx._skip_logged       = None
        ngx._test_nginx        = lambda: (True, "")
        ngx._reload_nginx      = lambda logger: True
        ngx.log_preflight_ok   = lambda logger, action: True
        for k in ("apply_http3_enable", "apply_quic_gso_enable", "_apply_cache_excludes",
                  "apply_include_features", "apply_logging_features",
                  "apply_fastcgi_cache_settings", "apply_client_max_body_size"):
            setattr(ngx, k, lambda config, logger: False)

        self.package_conf = (
            f"pid {self.tmp}/nginx.pid;\nerror_log {self.tmp}/error.log;\n\n"
            "events {\n\tworker_connections 64;\n}\n\n"
            "http {\n\tgzip on;\n\t# gzip_vary on;\n\taccess_log off;\n"
            f"\tinclude {self.tmp}/conf.d/*.conf;\n\tinclude {self.tmp}/sites-enabled/*;\n}}\n"
        )
        ngx.NGINX_CONF.write_text(self.package_conf)
        self.own = self.tmp / "conf.d" / "webservertune-enhance.conf"

        self.vhost_template = (
            "server {\n"
            "listen 127.0.0.1:8098;\n"
            "server_name example.com;\n"
            "# gzip_types text/plain;\n"
            "gzip on;\n"
            f"gzip_types {ngx.DEFAULT_GZIP_TYPES};\n"
            "location /special {\n"
            "    gzip_types text/csv;\n"
            "}\n"
            "}\n"
        )
        self.vhost = ngx.SITES_DIR / "example.com.conf"
        self.vhost.write_text(self.vhost_template)

    def _own_lines(self):
        return [l for l in self.own.read_text().splitlines() if not l.startswith("#")]

    def test_gzip_types_updates_from_string_and_is_idempotent(self):
        cfg = {"nginx": {"features": {"gzip_types": EXTENDED_STR}}}
        self.assertTrue(ngx.apply_gzip_types(cfg, LOG))
        text = self.vhost.read_text()
        self.assertIn(f"gzip_types {EXTENDED_STR};", text)
        self.assertIn("# gzip_types text/plain;", text)
        self.assertIn("    gzip_types text/csv;", text)
        self.assertFalse(ngx.apply_gzip_types(cfg, LOG))

    def test_gzip_types_accepts_list_and_skips_control_panel_and_default(self):
        cp = ngx.SITES_DIR / "000-panel.conf"
        df = ngx.SITES_DIR / "default.conf"
        cp.write_text(self.vhost_template)
        df.write_text(self.vhost_template)

        cfg = {"nginx": {"features": {"gzip_types": EXTENDED_LIST}}}
        self.assertTrue(ngx.apply_gzip_types(cfg, LOG))
        self.assertIn(f"gzip_types {EXTENDED_STR};", self.vhost.read_text())
        self.assertEqual(cp.read_text(), self.vhost_template)
        self.assertEqual(df.read_text(), self.vhost_template)

    def test_gzip_types_handles_multiline_directive(self):
        self.vhost.write_text(
            "server {\n"
            "    gzip on;\n"
            "    gzip_types\n"
            "        text/plain\n"
            "        text/css;\n"
            "}\n"
        )
        cfg = {"nginx": {"features": {"gzip_types": EXTENDED_STR}}}
        self.assertTrue(ngx.apply_gzip_types(cfg, LOG))
        self.assertIn(f"    gzip_types {EXTENDED_STR};", self.vhost.read_text())

    def test_gzip_types_strips_text_html_and_deduplicates(self):
        cfg = {"nginx": {"features": {
            "gzip_types": "text/html text/plain application/json TEXT/PLAIN image/svg+xml"
        }}}
        self.assertTrue(ngx.apply_gzip_types(cfg, LOG))
        self.assertIn(
            "gzip_types text/plain application/json image/svg+xml;",
            self.vhost.read_text(),
        )

    def test_gzip_types_rejects_invalid_tokens(self):
        for bad in (
            "text/plain; return 200",
            "text/plain \"quoted\"",
            "notamimetype",
            ["text/plain", "application/json;"],
            ["text/plain", "a b"],
            ["text/html"],
            123,
        ):
            with self.subTest(bad=bad):
                cfg = {"nginx": {"features": {"gzip_types": bad}}}
                self.assertFalse(ngx.apply_gzip_types(cfg, LOG))
                self.assertEqual(self.vhost.read_text(), self.vhost_template)

    def test_gzip_types_default_and_cleanup_restore_enhance_default(self):
        cfg = {"nginx": {"features": {"gzip_types": EXTENDED_STR, "gzip_vary": True}}}
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        self.assertTrue(ngx.apply_gzip_types(cfg, LOG))
        self.assertIn("gzip_vary on;", self._own_lines())
        self.assertIn(f"gzip_types {EXTENDED_STR};", self.vhost.read_text())

        ngx.cleanup(LOG)
        self.assertFalse(self.own.exists())
        self.assertEqual(self.vhost.read_text(), self.vhost_template)

    def test_gzip_vary_in_conf_d_and_not_duplicated(self):
        cfg = {"nginx": {"features": {"gzip_vary": True}}}
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        self.assertEqual(self._own_lines(), ["gzip_vary on;"])
        self.assertFalse(ngx.apply_nginx_conf(cfg, LOG))

        # already set in another conf.d file -> removed from our file
        other = self.tmp / "conf.d" / "custom-gzip.conf"
        other.write_text("gzip_vary on;\n")
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        self.assertFalse(self.own.exists())

        # already set in nginx.conf http {} -> not repeated
        other.unlink()
        ngx.NGINX_CONF.write_text(self.package_conf.replace("# gzip_vary on;", "gzip_vary on;"))
        self.assertFalse(ngx.apply_nginx_conf(cfg, LOG))
        self.assertFalse(self.own.exists())

    def test_gzip_vary_inline_without_conf_d_include(self):
        ngx.NGINX_CONF.write_text(
            self.package_conf.replace(f"\tinclude {self.tmp}/conf.d/*.conf;\n", "")
        )
        cfg = {"nginx": {"features": {"gzip_vary": True}}}
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        self.assertFalse(self.own.exists())
        self.assertIn("\tgzip_vary on;\n", ngx.NGINX_CONF.read_text())

    def test_failed_run_rolls_back_gzip_types_and_gzip_vary(self):
        cfg = {"nginx": {"features": {"gzip_types": EXTENDED_STR, "gzip_vary": True}}}
        ngx._test_nginx = lambda: (False, "nginx: [emerg] forced failure")
        ngx.run(cfg, LOG)
        self.assertEqual(self.vhost.read_text(), self.vhost_template)
        self.assertFalse(self.own.exists())

    @unittest.skipUnless(shutil.which("nginx"), "nginx required")
    def test_live_nginx_accepts_extended_gzip_types_and_gzip_vary(self):
        cfg = {"nginx": {"features": {"gzip_types": EXTENDED_STR, "gzip_vary": True}}}
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        self.assertTrue(ngx.apply_gzip_types(cfg, LOG))
        t = subprocess.run(
            ["nginx", "-t", "-e", str(self.tmp / "error.log"), "-c", str(ngx.NGINX_CONF)],
            capture_output=True, text=True,
        )
        self.assertEqual(t.returncode, 0, t.stderr)
        self.assertNotIn("duplicate MIME type", t.stderr)


if __name__ == "__main__":
    unittest.main()
