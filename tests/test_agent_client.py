import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from paper_client.agent import AgentClient, encode
from paper_client.review import LibraryClient, LibraryError


@unittest.skipUnless(os.name == "posix", "Private disk caching requires POSIX permissions")
class AgentTokenCacheTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_CACHE_HOME": str(root / "cache")}))
        self.identity = root / "identity.json"
        self.identity.touch(mode=0o600)
        self.key = Ed25519PrivateKey.generate()
        self.save_identity("http://127.0.0.1:8765")
        self.calls = []
        self.logins = 0
        self.rejected = set()
        self.enterContext(patch.object(LibraryClient, "_send", autospec=True, side_effect=self.send))

    def save_identity(self, origin):
        self.identity.write_text(json.dumps({"server_url": origin, "username": "agent",
                                             "private_key": encode(self.key.private_bytes_raw())}))

    def send(self, client, route, payload, headers, **kwargs):
        self.calls.append((route, client.key, payload))
        if route == "/api/ai/challenge":
            return b'{"username":"agent","challenge":"fixture"}'
        if route == "/api/ai/login":
            self.logins += 1
            return json.dumps({"access_token": f"fixture-{self.logins}", "expires_in": 900}).encode()
        if client.key in self.rejected:
            raise LibraryError("Sign in required", 401)
        return b'{"ok":true}'

    def request(self, data=None):
        client = AgentClient.from_identity(self.identity)
        client.request("/api/tasks", data)
        return client

    def test_reuses_token_across_instances_and_scopes_cache_to_origin_and_key(self):
        first = self.request()
        self.assertEqual(len(self.calls), 3)
        second = self.request()
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(first.key, second.key)
        self.assertEqual(first.token_cache.stat().st_mode & 0o777, 0o600)
        self.save_identity("http://127.0.0.1:8766")
        self.assertNotEqual(self.request().token_cache, first.token_cache)
        self.key = Ed25519PrivateKey.generate()
        self.save_identity("http://127.0.0.1:8765")
        self.assertNotEqual(self.request().token_cache, first.token_cache)
        self.assertEqual(self.logins, 3)

    def test_expired_or_public_file_signs_in_again(self):
        first = self.request()
        cached = json.loads(first.token_cache.read_text())
        cached["renew_at"] = 0
        first.token_cache.write_text(json.dumps(cached))
        self.assertNotEqual(self.request().key, first.key)
        first.token_cache.chmod(0o644)
        self.request()
        self.assertEqual(self.logins, 3)
        self.assertEqual(first.token_cache.stat().st_mode & 0o777, 0o600)

    def test_401_refresh_preserves_payload_and_retries_once(self):
        first = self.request()
        self.rejected.add(first.key)
        self.calls.clear()
        second = self.request({"title": "Task"})
        self.assertEqual([route for route, _, _ in self.calls],
                         ["/api/tasks", "/api/ai/challenge", "/api/ai/login", "/api/tasks"])
        self.assertEqual(self.calls[0][2], self.calls[-1][2])
        self.assertNotEqual(first.key, second.key)
        self.rejected.update({second.key, "fixture-3"})
        self.calls.clear()
        with self.assertRaises(LibraryError) as error:
            self.request()
        self.assertEqual(error.exception.status, 401)
        self.assertEqual(len(self.calls), 4)
