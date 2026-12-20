#!/usr/bin/env python3
"""
Without API credentials the org cache build must return at once: main() calls it
before it starts any module, and its retries sleep for four minutes.

httpx is stubbed, so the tests need neither the package nor a network.

    python3 -m unittest discover -s tests -v
"""

import importlib.machinery
import importlib.util
import logging
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
LOG = logging.getLogger("test-enhanceapi")
LOG.addHandler(logging.NullHandler())

CONFIGURED = {"enhance_url": "https://panel.test/api", "enhance_org_id": "org", "enhance_token": "token"}


def load():
    httpx = types.ModuleType("httpx")
    httpx.Client = mock.MagicMock()
    with mock.patch.dict(sys.modules, {"httpx": httpx}):
        loader = importlib.machinery.SourceFileLoader("enhanceapi", str(REPO / "modules" / "enhanceapi"))
        spec = importlib.util.spec_from_loader("enhanceapi", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
    return mod


class OrgCacheBuild(unittest.TestCase):

    def setUp(self):
        self.mod = load()
        for name, target, attr in (("thread", self.mod.threading, "Thread"),
                                   ("sleep", self.mod.time, "sleep")):
            patcher = mock.patch.object(target, attr)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def client(self, **overrides):
        client = self.mod.EnhanceAPI({"api": {**CONFIGURED, **overrides}}, LOG)
        client.get = mock.Mock(return_value={"items": [], "total": 0})
        return client

    def test_missing_credential_skips_requests_and_retries(self):
        for key in CONFIGURED:
            with self.subTest(missing=key):
                client = self.client(**{key: ""})
                client.build_org_cache(LOG)
                client.get.assert_not_called()
                self.sleep.assert_not_called()
                self.thread.assert_not_called()

    def test_org_lookup_returns_none_when_not_configured(self):
        client = self.client(enhance_token="")
        self.assertIsNone(client.get_org_id("some-uuid", LOG))
        client.get.assert_not_called()

    def test_configured_client_still_builds_and_refreshes(self):
        client = self.client()
        client.get.side_effect = lambda path, logger: (
            {"items": [{"id": "site", "orgId": "org"}], "total": 1}
            if "/websites" in path else {"items": [], "total": 0})
        client.build_org_cache(LOG)
        self.assertEqual(client.get_org_id("site", LOG), "org")
        self.thread.assert_called_once()

    def test_configured_client_still_retries_failures(self):
        client = self.client()
        client.get.return_value = None
        client.build_org_cache(LOG)
        self.assertEqual(client.get.call_count, 5)
        self.assertEqual(self.sleep.call_count, 4)


if __name__ == "__main__":
    unittest.main()
