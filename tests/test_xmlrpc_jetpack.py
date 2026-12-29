#!/usr/bin/env python3
"""
Tests for xmlrpc_jetpack_ips_only (overrides/xmlrpc-jetpack.conf,
overrides/xmlrpc-jetpack-http.conf + nginxtune integration):

- With xmlrpc_protection and xmlrpc_jetpack_ips_only on, WordPress vhosts with a
  Jetpack plugin get the xmlrpc-jetpack include, plain WordPress vhosts keep
  xmlrpc.conf, allowlisted and non-WordPress vhosts get neither, and nginx.conf
  gets the http-level include of the Jetpack IP list in the managed block.
- Switching either setting off, or cleanup(), removes both includes; repeat runs
  change nothing; a failed nginx -t undoes nginx.conf and the vhosts.
- Optional real-nginx test (runs when `nginx` is in PATH): xmlrpc.php answers
  only the Jetpack ranges, also after realip has replaced $remote_addr.

    python3 -m unittest discover -s tests -v
"""

import http.client
import importlib.machinery
import importlib.util
import logging
import os
import pwd
import shutil
import socket
import subprocess
import tempfile
import time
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
LOG = logging.getLogger("test-xmlrpc-jetpack")
LOG.addHandler(logging.NullHandler())

ON = {"nginx": {"features": {"xmlrpc_protection": True, "xmlrpc_jetpack_ips_only": True,
                             "xmlrpc_allow_domains": ["allow.example.com"]}}}


class XmlrpcJetpackConfTests(unittest.TestCase):
    def test_server_include_parses_and_only_returns_403(self):
        ds = nc.parse((REPO / "overrides" / "xmlrpc-jetpack.conf").read_text())
        self.assertEqual([(d.name, d.args, d.ctx) for d in ds],
                         [("if", ["($wt_xmlrpc_deny)"], ()), ("return", ["403"], ("if",))])

    def test_http_include_lists_every_published_range(self):
        text = (REPO / "overrides" / "xmlrpc-jetpack-http.conf").read_text()
        ds = nc.parse(text)
        self.assertEqual([d.name for d in ds if d.ctx == ()], ["geo", "map"])
        for cidr in ("192.0.64.0/18", "195.234.108.0/22", "122.248.245.244/32",
                     "54.217.201.243/32", "54.232.116.4/32"):
            self.assertIn(f"    {cidr}", text)


class XmlrpcJetpackIntegrationTests(unittest.TestCase):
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
        self.www = self.tmp / "www"
        for d in (self.sites, self.ce, self.overrides, self.www, self.tmp / "redirects"):
            d.mkdir()
        for name in ("xmlrpc.conf", "xmlrpc-jetpack.conf", "xmlrpc-jetpack-http.conf"):
            shutil.copy2(REPO / "overrides" / name, self.overrides / name)

        ce_mod = load("nginxcacheexclude")
        ce_mod.CACHE_EXCLUDES_DIR = self.ce
        ce_mod.SITES_DIR = self.sites
        ngx._cacheexclude_mod = ce_mod

        ngx.SITES_DIR = self.sites
        ngx.CACHE_EXCLUDES_DIR = self.ce
        ngx.REDIRECTS_DIR = self.tmp / "redirects"
        ngx.OVERRIDES = self.overrides
        ngx.WWW_DIR = self.www
        ngx.NGINX_CONF = self.tmp / "nginx.conf"
        ngx.NGINX_LOCK = self.tmp / "nginx.lock"
        ngx.FAILED_STATE = self.tmp / "failed-run"
        ngx.OVERRIDES_STATE = self.tmp / "overrides-loaded"
        ngx.BACKUP_BASE = self.tmp / "backups"
        ngx.NGINX_CONF.write_text("events {\n}\nhttp {\n\tinclude sites-enabled/*;\n}\n")
        ngx._skip_logged = None
        ngx._test_nginx = lambda: (True, "")
        ngx._reload_nginx = lambda logger: True
        ngx.log_preflight_ok = lambda logger, action: True

        self.inc_block = f"include {self.overrides}/xmlrpc.conf;"
        self.inc_jp = f"include {self.overrides}/xmlrpc-jetpack.conf;"
        self.inc_http = f"include {self.overrides}/xmlrpc-jetpack-http.conf;"

    def _vhost(self, domain, docroot):
        cf = self.sites / f"{domain}.conf"
        cf.write_text(
            "server {\n"
            f"    server_name {domain};\n"
            f'    root "{docroot}";\n'
            f"    include vhost_includes/{domain}.conf;\n"
            "}\n"
        )
        return cf

    def _wp(self, name, jetpack=False, plugin="jetpack"):
        root = self.www / name / "public_html"
        root.mkdir(parents=True)
        (root / "wp-load.php").write_text("<?php\n")
        if jetpack:
            (root / "wp-content" / "plugins" / plugin).mkdir(parents=True)
        return root

    def _run(self, cfg):
        changed = ngx.apply_nginx_conf(cfg, LOG)
        changed |= ngx.apply_include_features(cfg, LOG)
        return changed

    def test_includes_follow_site_kind_and_settings(self):
        cf_jp = self._vhost("news.example.com", self._wp("news", jetpack=True))
        cf_social = self._vhost("social.example.com", self._wp("social", jetpack=True, plugin="jetpack-social"))
        cf_wp = self._vhost("blog.example.com", self._wp("blog"))
        cf_allow = self._vhost("allow.example.com", self._wp("allow", jetpack=True))
        static = self.www / "static" / "public_html"
        static.mkdir(parents=True)
        cf_static = self._vhost("static.example.com", static)

        self.assertTrue(self._run(ON))
        self.assertIn(self.inc_jp, cf_jp.read_text())
        self.assertNotIn(self.inc_block, cf_jp.read_text())
        self.assertIn(self.inc_jp, cf_social.read_text())
        self.assertIn(self.inc_block, cf_wp.read_text())
        self.assertNotIn(self.inc_jp, cf_wp.read_text())
        for cf in (cf_allow, cf_static):
            self.assertNotIn(self.inc_jp, cf.read_text())
            self.assertNotIn(self.inc_block, cf.read_text())

        conf = ngx.NGINX_CONF.read_text()
        self.assertIn(f"http {{\n\t{ngx.SENTINEL_BEGIN}\n\t{self.inc_http}\n\t{ngx.SENTINEL_END}\n", conf)
        self.assertNotIn("quic_gso", conf)
        self.assertNotIn("quic_bpf", conf)
        nc.parse(conf)

        # Repeat run changes nothing
        self.assertFalse(self._run(ON))

        # Jetpack restriction off: Jetpack sites open again, plain WP still blocked
        off = {"nginx": {"features": {"xmlrpc_protection": True}}}
        self.assertTrue(self._run(off))
        self.assertNotIn(self.inc_jp, cf_jp.read_text())
        self.assertIn(self.inc_block, cf_wp.read_text())
        self.assertNotIn(self.inc_http, ngx.NGINX_CONF.read_text())
        self.assertNotIn(ngx.SENTINEL_BEGIN, ngx.NGINX_CONF.read_text())

        # xmlrpc_jetpack_ips_only alone does nothing
        alone = {"nginx": {"features": {"xmlrpc_jetpack_ips_only": True}}}
        self._run(alone)
        self.assertNotIn(self.inc_jp, cf_jp.read_text())
        self.assertNotIn(self.inc_block, cf_wp.read_text())
        self.assertNotIn(self.inc_http, ngx.NGINX_CONF.read_text())

    def test_quic_and_jetpack_share_the_http_block(self):
        self._vhost("news.example.com", self._wp("news", jetpack=True))
        cfg = {"nginx": {"features": dict(ON["nginx"]["features"],
                                          http3_enable=True, quic_directives_enable=True)}}
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        conf = ngx.NGINX_CONF.read_text()
        self.assertIn(
            f"\t{ngx.SENTINEL_BEGIN}\n\tquic_gso on;\n\tquic_retry on;\n"
            f"\t{self.inc_http}\n\t{ngx.SENTINEL_END}\n", conf)
        self.assertNotIn("ssl_early_data", conf)
        self.assertIn("quic_bpf on;", conf)
        self.assertFalse(ngx.apply_nginx_conf(cfg, LOG))

        # Only quic left: the include goes, the quic lines stay
        quic = {"nginx": {"features": {"http3_enable": True, "quic_directives_enable": True}}}
        self.assertTrue(ngx.apply_nginx_conf(quic, LOG))
        conf = ngx.NGINX_CONF.read_text()
        self.assertNotIn(self.inc_http, conf)
        self.assertIn("\tquic_gso on;\n", conf)

    def test_new_jetpack_install_switches_the_include(self):
        root = self._wp("news")
        cf = self._vhost("news.example.com", root)
        self._run(ON)
        self.assertIn(self.inc_block, cf.read_text())
        (root / "wp-content" / "plugins" / "jetpack").mkdir(parents=True)
        self.assertTrue(self._run(ON))
        self.assertIn(self.inc_jp, cf.read_text())
        self.assertNotIn(self.inc_block, cf.read_text())

    def test_cleanup_removes_both_includes(self):
        cf = self._vhost("news.example.com", self._wp("news", jetpack=True))
        self._run(ON)
        ngx.cleanup(LOG)
        self.assertNotIn(self.inc_jp, cf.read_text())
        self.assertNotIn(self.inc_http, ngx.NGINX_CONF.read_text())

    def test_failed_nginx_test_undoes_nginx_conf_and_vhost(self):
        cf = self._vhost("news.example.com", self._wp("news", jetpack=True))
        before_vhost = cf.read_text()
        before_conf = ngx.NGINX_CONF.read_text()
        seen = []

        def fail_test():
            seen.append((self.inc_jp in cf.read_text(), self.inc_http in ngx.NGINX_CONF.read_text()))
            return (False, "nginx: [emerg] test failure")

        ngx._test_nginx = fail_test
        ngx.run(ON, LOG)
        self.assertEqual(seen, [(True, True)])
        self.assertEqual(cf.read_text(), before_vhost)
        self.assertEqual(ngx.NGINX_CONF.read_text(), before_conf)


@unittest.skipUnless(shutil.which("nginx"), "nginx required")
class XmlrpcJetpackLiveNginxTests(unittest.TestCase):
    """xmlrpc.php against a real nginx, with realip in front like Cloudflare."""

    @staticmethod
    def _free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def test_only_jetpack_ranges_reach_xmlrpc(self):
        tmp = Path(tempfile.mkdtemp(prefix="wt-xmlrpc-jp-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        os.chmod(tmp, 0o755)
        body_tmp = tmp / "tmp"
        body_tmp.mkdir()
        os.chmod(body_tmp, 0o777)
        err_log = tmp / "error.log"
        port = self._free_port()
        user_line = ""
        if os.geteuid() == 0:
            for candidate in ("www-data", "nobody", "nginx"):
                try:
                    pwd.getpwnam(candidate)
                    user_line = f"user {candidate};\n"
                    break
                except KeyError:
                    continue
        main_conf = tmp / "nginx.conf"
        main_conf.write_text(
            f"{user_line}worker_processes 1;\npid {tmp}/nginx.pid;\nerror_log {err_log} warn;\n"
            "events { worker_connections 64; }\n"
            "http {\n"
            f"    include {REPO}/overrides/xmlrpc-jetpack-http.conf;\n"
            "    access_log off;\n"
            f"    client_body_temp_path {body_tmp}/body;\n"
            f"    proxy_temp_path {body_tmp}/proxy;\n"
            f"    fastcgi_temp_path {body_tmp}/fastcgi;\n"
            f"    uwsgi_temp_path {body_tmp}/uwsgi;\n"
            f"    scgi_temp_path {body_tmp}/scgi;\n"
            # stands in for Cloudflare: the proxy (127.0.0.1) is trusted for the header
            "    set_real_ip_from 127.0.0.1;\n"
            "    real_ip_header X-Test-Client;\n"
            "    server {\n"
            f"        listen 127.0.0.1:{port};\n"
            "        server_name _;\n"
            f"        include {REPO}/overrides/xmlrpc-jetpack.conf;\n"
            "        location ~ \\.php$ { return 200 'PHP\\n'; }\n"
            "        location / { return 200 'OK\\n'; }\n"
            "    }\n"
            "}\n"
        )
        t = subprocess.run(["nginx", "-t", "-e", str(err_log), "-c", str(main_conf)],
                           capture_output=True, text=True)
        self.assertEqual(t.returncode, 0, t.stderr)
        proc = subprocess.Popen(["nginx", "-e", str(err_log), "-g", "daemon off;", "-c", str(main_conf)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

        def _stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
            if proc.stderr:
                proc.stderr.close()

        self.addCleanup(_stop)
        deadline = time.monotonic() + 3
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    self.fail(f"nginx failed to start: {err_log.read_text() if err_log.exists() else ''}")
                time.sleep(0.05)

        def status(method, path, client=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            headers = {"Host": "news.example.com"}
            if client:
                headers["X-Test-Client"] = client
            conn.request(method, path, body="<x/>" if method == "POST" else None, headers=headers)
            st = conn.getresponse().status
            conn.close()
            return st

        cases = [
            ("POST", "/xmlrpc.php", "139.162.20.39", 403),     # the 2026-12-12 attacker
            ("POST", "//xmlrpc.php", "139.162.20.39", 403),
            ("POST", "/XMLRPC.PHP", "37.222.116.144", 403),
            ("POST", "/blog/xmlrpc.php", "37.222.116.144", 403),
            ("GET", "/xmlrpc.php?rsd", "34.12.97.6", 403),
            ("POST", "/xmlrpc.php", None, 403),                 # the proxy itself
            ("POST", "/xmlrpc.php", "192.0.64.1", 200),         # Jetpack ranges
            ("POST", "/xmlrpc.php", "192.0.102.77", 200),
            ("POST", "/xmlrpc.php", "192.0.127.254", 200),
            ("POST", "/xmlrpc.php", "195.234.111.9", 200),
            ("POST", "/xmlrpc.php", "122.248.245.244", 200),
            ("POST", "/xmlrpc.php", "54.217.201.243", 200),
            ("POST", "/xmlrpc.php", "54.232.116.4", 200),
            ("POST", "/xmlrpc.php", "192.0.128.1", 403),        # just outside
            ("POST", "/xmlrpc.php", "195.234.112.1", 403),
            ("GET", "/", "139.162.20.39", 200),                 # everything else untouched
            ("POST", "/wp-login.php", "139.162.20.39", 200),
            ("GET", "/xmlrpc.php.html", "139.162.20.39", 200),
            ("GET", "/my-xmlrpc.php/x", "139.162.20.39", 200),
        ]
        for method, path, client, want in cases:
            with self.subTest(method=method, path=path, client=client):
                self.assertEqual(status(method, path, client), want)


if __name__ == "__main__":
    unittest.main()
