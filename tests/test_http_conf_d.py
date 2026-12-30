#!/usr/bin/env python3
"""
Tests for conf.d/webservertune-enhance.conf (nginxtune.apply_nginx_conf):

- When nginx.conf loads conf.d/*.conf in http {}, the http-level directives go
  in our own file there, and only quic_bpf stays in nginx.conf.
- Enhance's nginx package replacing nginx.conf leaves a config that nginx still
  loads, although Jetpack vhosts use $wt_xmlrpc_deny (2026-12-30: it did not,
  and nginx stayed down).
- An older version's http block moves to the file; a failed run puts both files
  back; switching everything off or cleanup() removes the file; server_tokens in
  another conf.d file is not repeated.
- Without a conf.d include the block stays in nginx.conf.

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
nc  = load("nginxconf")
LOG = logging.getLogger("test-http-conf-d")
LOG.addHandler(logging.NullHandler())

ALL = {"nginx": {"features": {"http3_enable": True, "quic_directives_enable": True,
                              "server_hardening": True, "xmlrpc_protection": True,
                              "xmlrpc_jetpack_ips_only": True}}}


class HttpConfDTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        names = (
            "SITES_DIR", "CACHE_EXCLUDES_DIR", "REDIRECTS_DIR", "OVERRIDES",
            "NGINX_CONF", "NGINX_LOCK", "FAILED_STATE", "OVERRIDES_STATE",
            "BACKUP_BASE", "WWW_DIR", "_test_nginx", "_reload_nginx",
            "log_preflight_ok", "_skip_logged", "apply_http3_enable",
            "apply_quic_gso_enable", "_apply_cache_excludes", "apply_include_features",
            "apply_logging_features", "apply_fastcgi_cache_settings", "apply_client_max_body_size",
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
        # the vhosts are not what is tested here
        for k in ("apply_http3_enable", "apply_quic_gso_enable", "_apply_cache_excludes",
                  "apply_include_features", "apply_logging_features",
                  "apply_fastcgi_cache_settings", "apply_client_max_body_size"):
            setattr(ngx, k, lambda config, logger: False)

        # laid out like the nginx.conf in Enhance's nginx package
        self.package_conf = (
            f"pid {self.tmp}/nginx.pid;\nerror_log {self.tmp}/error.log;\n\n"
            "events {\n\tworker_connections 64;\n}\n\n"
            "http {\n\t# server_tokens off;\n\taccess_log off;\n"
            f"\tinclude {self.tmp}/conf.d/*.conf;\n\tinclude {self.tmp}/sites-enabled/*;\n}}\n")
        ngx.NGINX_CONF.write_text(self.package_conf)
        self.own = self.tmp / "conf.d" / "webservertune-enhance.conf"
        self.inc = f"include {REPO}/overrides/xmlrpc-jetpack-http.conf;"
        self.http_lines = ["quic_gso on;", "quic_retry on;", "server_tokens off;", self.inc]

    def _own_lines(self):
        return [l for l in self.own.read_text().splitlines() if not l.startswith("#")]

    def test_http_directives_go_in_conf_d(self):
        self.assertTrue(ngx.apply_nginx_conf(ALL, LOG))
        self.assertEqual(self._own_lines(), self.http_lines)
        conf = ngx.NGINX_CONF.read_text()
        self.assertEqual(conf, self.package_conf.replace(
            "events {", f"{ngx.SENTINEL_BEGIN}\nquic_bpf on;\n{ngx.SENTINEL_END}\nevents {{"))
        self.assertFalse(ngx.apply_nginx_conf(ALL, LOG))

    def test_package_update_only_costs_quic_bpf(self):
        ngx.apply_nginx_conf(ALL, LOG)
        ngx.NGINX_CONF.write_text(self.package_conf)
        self.assertEqual(self._own_lines(), self.http_lines)
        self.assertTrue(ngx.apply_nginx_conf(ALL, LOG))
        self.assertIn("quic_bpf on;", ngx.NGINX_CONF.read_text())

    def test_old_http_block_moves(self):
        block = "".join(f"\t{l}\n" for l in [ngx.SENTINEL_BEGIN, *self.http_lines, ngx.SENTINEL_END])
        ngx.NGINX_CONF.write_text(self.package_conf.replace("http {\n", "http {\n" + block))
        self.assertTrue(ngx.apply_nginx_conf(ALL, LOG))
        self.assertEqual(self._own_lines(), self.http_lines)
        self.assertNotIn("server_tokens off;\n\tinclude", ngx.NGINX_CONF.read_text())
        self.assertNotIn(self.inc, ngx.NGINX_CONF.read_text())

    def test_failed_run_puts_both_files_back(self):
        block = "".join(f"\t{l}\n" for l in [ngx.SENTINEL_BEGIN, *self.http_lines, ngx.SENTINEL_END])
        before = self.package_conf.replace("http {\n", "http {\n" + block)
        ngx.NGINX_CONF.write_text(before)
        seen = []

        def fail_test():
            seen.append(self.own.exists())
            return (False, "nginx: [emerg] test failure")

        ngx._test_nginx = fail_test
        ngx.run(ALL, LOG)
        self.assertEqual(seen, [True])
        self.assertEqual(ngx.NGINX_CONF.read_text(), before)
        self.assertFalse(self.own.exists())

    def test_write_error_undoes_the_run(self):
        real = ngx._write

        def write(path, text):
            if Path(path) == self.own:
                raise OSError("disk full")
            real(path, text)

        ngx._write = write
        self.addCleanup(setattr, ngx, "_write", real)
        ngx.run(ALL, LOG)
        self.assertEqual(ngx.NGINX_CONF.read_text(), self.package_conf)
        self.assertFalse(self.own.exists())

    def test_backup_has_the_file(self):
        ngx.apply_nginx_conf(ALL, LOG)
        backup = ngx._create_backup(LOG)
        self.assertEqual((backup / "conf.d" / self.own.name).read_text(), self.own.read_text())

    def test_off_and_cleanup_remove_the_file(self):
        ngx.apply_nginx_conf(ALL, LOG)
        self.assertTrue(ngx.apply_nginx_conf({"nginx": {"features": {}}}, LOG))
        self.assertFalse(self.own.exists())
        self.assertEqual(ngx.NGINX_CONF.read_text(), self.package_conf)
        ngx.apply_nginx_conf(ALL, LOG)
        ngx.cleanup(LOG)
        self.assertFalse(self.own.exists())
        self.assertEqual(ngx.NGINX_CONF.read_text(), self.package_conf)

    def test_server_tokens_elsewhere_in_conf_d_is_not_repeated(self):
        (self.tmp / "conf.d" / "other.conf").write_text("server_tokens off;\n")
        ngx.apply_nginx_conf(ALL, LOG)
        self.assertNotIn("server_tokens off;", self._own_lines())
        self.assertIn(self.inc, self._own_lines())

    def test_without_conf_d_include_the_block_stays_inline(self):
        ngx.apply_nginx_conf(ALL, LOG)
        ngx.NGINX_CONF.write_text(self.package_conf.replace(f"\tinclude {self.tmp}/conf.d/*.conf;\n", ""))
        self.assertTrue(ngx.apply_nginx_conf(ALL, LOG))
        self.assertFalse(self.own.exists())
        self.assertIn(self.inc, ngx.NGINX_CONF.read_text())

    @unittest.skipUnless(shutil.which("nginx"), "nginx required")
    def test_live_nginx_loads_the_package_conf_with_a_jetpack_vhost(self):
        cfg = {"nginx": {"features": {k: v for k, v in ALL["nginx"]["features"].items()
                                      if k not in ("http3_enable", "quic_directives_enable")}}}
        (self.tmp / "sites-enabled" / "news.example.com.conf").write_text(
            "server {\n    listen 127.0.0.1:8099;\n"
            f"    include {REPO}/overrides/xmlrpc-jetpack.conf;\n}}\n")

        def nginx_t():
            return subprocess.run(["nginx", "-t", "-e", str(self.tmp / "error.log"), "-c", str(ngx.NGINX_CONF)],
                                  capture_output=True, text=True)

        # what the package left behind before: the vhost's variable is not defined
        t = nginx_t()
        self.assertNotEqual(t.returncode, 0)
        self.assertIn("wt_xmlrpc_deny", t.stderr)

        ngx.apply_nginx_conf(cfg, LOG)
        self.assertEqual(nginx_t().returncode, 0, nginx_t().stderr)
        ngx.NGINX_CONF.write_text(self.package_conf)
        self.assertEqual(nginx_t().returncode, 0, nginx_t().stderr)


if __name__ == "__main__":
    unittest.main()
