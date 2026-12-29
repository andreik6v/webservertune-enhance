#!/usr/bin/env python3
"""
Tests for TLS & header hardening:
- quic_directives_enable omits ssl_early_data on (and strips it from legacy
  managed blocks in nginx.conf).
- server_hardening writes server_tokens off in http {} in nginx.conf (so
  default_server hides the version too), avoids duplicating an existing
  http-level server_tokens directive, and removes it on disable / cleanup.
- overrides/ssl.conf restricts SignatureAlgorithms to SHA-256+ (no SHA-224 or
  SHA-1) while keeping both RSA and ECDSA support.
- Optional real-nginx + openssl test verifies:
  - Server: nginx without version on both default_server and named vhost
    (including 404 error pages),
  - TLS 1.3 succeeds without advertising Max Early Data (0-RTT off),
  - TLS 1.2 succeeds with SHA-256+ for both RSA and ECDSA certs, and rejects
    SHA-224 and SHA-1.

    python3 -m unittest discover -s tests -v
"""

import importlib.machinery
import importlib.util
import logging
import os
import pwd
import shutil
import socket
import ssl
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
LOG = logging.getLogger("test-tls-hardening")
LOG.addHandler(logging.NullHandler())


class SslOverrideConfTests(unittest.TestCase):
    def test_ssl_conf_parses_and_restricts_signature_algorithms(self):
        ds = nc.parse((REPO / "overrides" / "ssl.conf").read_text())
        sig_dirs = [d for d in ds if d.name == "ssl_conf_command" and d.args[:1] == ["SignatureAlgorithms"]]
        self.assertEqual(len(sig_dirs), 1)
        algos = sig_dirs[0].args[1].split(":")
        for required in (
            "ECDSA+SHA256", "ECDSA+SHA384", "ECDSA+SHA512",
            "RSA-PSS+SHA256", "RSA-PSS+SHA384", "RSA-PSS+SHA512",
            "RSA+SHA256", "RSA+SHA384", "RSA+SHA512",
            "ed25519", "ed448",
        ):
            self.assertIn(required, algos)
        for weak in ("SHA1", "SHA224", "MD5"):
            self.assertFalse(any(weak in a.upper() for a in algos), f"unexpected weak hash in {algos}")


class NginxConfTlsHardeningTests(unittest.TestCase):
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
        for name in ("ssl.conf", "hardening.conf"):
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
        ngx.NGINX_CONF.write_text(
            "events {\n}\nhttp {\n\t# server_tokens off;\n\tinclude sites-enabled/*;\n}\n"
        )
        ngx._skip_logged = None
        ngx._test_nginx = lambda: (True, "")
        ngx._reload_nginx = lambda logger: True
        ngx.log_preflight_ok = lambda logger, action: True

    def test_quic_directives_strip_legacy_ssl_early_data(self):
        ngx.NGINX_CONF.write_text(
            f"{ngx.SENTINEL_BEGIN}\nquic_bpf on;\n{ngx.SENTINEL_END}\n"
            "events {\n}\n"
            "http {\n"
            f"\t{ngx.SENTINEL_BEGIN}\n"
            "\tquic_gso on;\n"
            "\tquic_retry on;\n"
            "\tssl_early_data on;\n"
            f"\t{ngx.SENTINEL_END}\n"
            "\tinclude sites-enabled/*;\n"
            "}\n"
        )
        cfg = {"nginx": {"features": {"http3_enable": True, "quic_directives_enable": True}}}
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        conf = ngx.NGINX_CONF.read_text()
        self.assertIn("quic_bpf on;", conf)
        self.assertIn("\tquic_gso on;\n\tquic_retry on;\n", conf)
        self.assertNotIn("ssl_early_data", conf)
        self.assertFalse(ngx.apply_nginx_conf(cfg, LOG))

    def test_server_hardening_manages_http_server_tokens(self):
        cfg = {"nginx": {"features": {"server_hardening": True}}}
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        conf = ngx.NGINX_CONF.read_text()
        self.assertIn(f"\t{ngx.SENTINEL_BEGIN}\n\tserver_tokens off;\n\t{ngx.SENTINEL_END}\n", conf)
        nc.parse(conf)
        self.assertFalse(ngx.apply_nginx_conf(cfg, LOG))

        # Disable removes server_tokens from the managed block
        self.assertTrue(ngx.apply_nginx_conf({"nginx": {"features": {"server_hardening": False}}}, LOG))
        conf = ngx.NGINX_CONF.read_text()
        self.assertNotIn(ngx.SENTINEL_BEGIN, conf)
        self.assertNotIn("\tserver_tokens off;\n", conf)

        # Re-enable then cleanup() also removes it
        self.assertTrue(ngx.apply_nginx_conf(cfg, LOG))
        ngx.cleanup(LOG)
        self.assertNotIn(ngx.SENTINEL_BEGIN, ngx.NGINX_CONF.read_text())

    def test_server_hardening_skips_duplicate_http_server_tokens(self):
        ngx.NGINX_CONF.write_text(
            "events {\n}\nhttp {\n\tserver_tokens off;\n\tinclude sites-enabled/*;\n}\n"
        )
        cfg = {"nginx": {"features": {"server_hardening": True}}}
        self.assertFalse(ngx.apply_nginx_conf(cfg, LOG))
        self.assertNotIn(ngx.SENTINEL_BEGIN, ngx.NGINX_CONF.read_text())


@unittest.skipUnless(shutil.which("nginx") and shutil.which("openssl"), "nginx and openssl required")
class TlsHardeningLiveNginxTests(unittest.TestCase):
    """Real nginx + openssl verification for 0-RTT off, server_tokens off, and SignatureAlgorithms."""

    @staticmethod
    def _free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    @staticmethod
    def _gen_cert(cert_path, key_path, key_args, cn):
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", *key_args, "-nodes",
                "-keyout", str(key_path), "-out", str(cert_path),
                "-days", "1", "-subj", f"/CN={cn}",
            ],
            check=True, capture_output=True, text=True,
        )

    def _s_client(self, port, servername, extra_args, send_http=False):
        cmd = ["openssl", "s_client", "-connect", f"127.0.0.1:{port}", "-servername", servername, *extra_args]
        stdin = (f"HEAD / HTTP/1.1\r\nHost: {servername}\r\nConnection: close\r\n\r\n" if send_http else "")
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=5)

    def test_live_nginx_tls_and_server_tokens(self):
        tmp = Path(tempfile.mkdtemp(prefix="wt-tls-hardening-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        os.chmod(tmp, 0o755)
        body_tmp = tmp / "tmp"
        body_tmp.mkdir()
        os.chmod(body_tmp, 0o777)
        err_log = tmp / "error.log"

        self._gen_cert(tmp / "rsa.crt", tmp / "rsa.key", ["rsa:2048"], "rsa.example.test")
        self._gen_cert(tmp / "ec.crt", tmp / "ec.key", ["ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"], "ec.example.test")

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
            "    server_tokens off;\n"
            "    access_log off;\n"
            f"    client_body_temp_path {body_tmp}/body;\n"
            f"    proxy_temp_path {body_tmp}/proxy;\n"
            f"    fastcgi_temp_path {body_tmp}/fastcgi;\n"
            f"    uwsgi_temp_path {body_tmp}/uwsgi;\n"
            f"    scgi_temp_path {body_tmp}/scgi;\n"
            "    server {\n"
            f"        listen 127.0.0.1:{port} ssl default_server;\n"
            "        server_name _;\n"
            f"        ssl_certificate {tmp}/rsa.crt;\n"
            f"        ssl_certificate_key {tmp}/rsa.key;\n"
            "        return 404;\n"
            "    }\n"
            "    server {\n"
            f"        listen 127.0.0.1:{port} ssl;\n"
            "        server_name rsa.example.test;\n"
            f"        ssl_certificate {tmp}/rsa.crt;\n"
            f"        ssl_certificate_key {tmp}/rsa.key;\n"
            f"        include {REPO}/overrides/ssl.conf;\n"
            f"        include {REPO}/overrides/hardening.conf;\n"
            "        location /missing { return 404; }\n"
            "        location / { return 200 'OK\\n'; }\n"
            "    }\n"
            "    server {\n"
            f"        listen 127.0.0.1:{port} ssl;\n"
            "        server_name ec.example.test;\n"
            f"        ssl_certificate {tmp}/ec.crt;\n"
            f"        ssl_certificate_key {tmp}/ec.key;\n"
            f"        include {REPO}/overrides/ssl.conf;\n"
            f"        include {REPO}/overrides/hardening.conf;\n"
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

        # 1. Server header & 404 error page omit version on both default_server and named vhost
        ctx = ssl._create_unverified_context()
        for host, path, want_code in (
            ("default.example.test", "/", b"404 Not Found"),
            ("rsa.example.test", "/", b"200 OK"),
            ("rsa.example.test", "/missing", b"404 Not Found"),
        ):
            with socket.create_connection(("127.0.0.1", port), timeout=3) as raw:
                with ctx.wrap_socket(raw, server_hostname=host) as tls:
                    tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                    resp = b""
                    while chunk := tls.recv(4096):
                        resp += chunk
            self.assertIn(want_code, resp)
            self.assertIn(b"\r\nServer: nginx\r\n", resp)
            self.assertNotIn(b"nginx/", resp)

        # 2. TLS 1.3 succeeds and advertises Max Early Data: 0 (0-RTT disabled)
        for host in ("rsa.example.test", "ec.example.test"):
            r = self._s_client(port, host, ["-tls1_3", "-ign_eof"], send_http=True)
            out = r.stdout + r.stderr
            self.assertIn("Protocol  : TLSv1.3", out)
            early_lines = [line.strip() for line in out.splitlines() if "Max Early Data:" in line]
            self.assertTrue(early_lines, f"expected NewSessionTicket with Max Early Data: 0 on {host}")
            self.assertTrue(all(line == "Max Early Data: 0" for line in early_lines), early_lines)

        # 3. TLS 1.2 normal succeeds on both RSA and ECDSA certs
        for host in ("rsa.example.test", "ec.example.test"):
            r = self._s_client(port, host, ["-tls1_2"])
            out = r.stdout + r.stderr
            self.assertIn("Protocol  : TLSv1.2", out)
            self.assertNotIn("Cipher    : 0000", out)

        # 4. TLS 1.2 SHA-224 and SHA-1 are rejected
        for host, sigalgs in (
            ("rsa.example.test", "RSA+SHA224"),
            ("rsa.example.test", "RSA+SHA1"),
            ("ec.example.test", "ECDSA+SHA224"),
            ("ec.example.test", "ECDSA+SHA1"),
        ):
            r = self._s_client(port, host, ["-tls1_2", "-sigalgs", sigalgs])
            out = r.stdout + r.stderr
            self.assertIn("Cipher    : 0000", out, f"expected {sigalgs} rejected on {host}, got:\n{out}")


if __name__ == "__main__":
    unittest.main()
