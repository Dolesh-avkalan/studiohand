# SPDX-License-Identifier: GPL-3.0-or-later
"""relay_crypto envelope round trip and tamper checks — needs `cryptography`."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import relay_crypto
except ImportError:  # pragma: no cover
    relay_crypto = None


@unittest.skipIf(relay_crypto is None, "pip install cryptography")
class Crypto(unittest.TestCase):
    def setUp(self):
        self.key = relay_crypto.derive_key("test-secret")

    def test_roundtrip(self):
        env = relay_crypto.seal(self.key, {"type": "ping", "n": 1}, "id-1")
        self.assertEqual(relay_crypto.open_env(self.key, env)["type"], "ping")

    def test_tamper_and_id_swap_rejected(self):
        env = relay_crypto.seal(self.key, {"type": "ping"}, "id-1")
        bad = dict(env, id="id-2")
        with self.assertRaises(Exception):
            relay_crypto.open_env(self.key, bad)
        ct = env["ct"]
        bad = dict(env, ct=ct[:-4] + ("AAAA" if ct[-4:] != "AAAA" else "BBBB"))
        with self.assertRaises(Exception):
            relay_crypto.open_env(self.key, bad)

    def test_wrong_key_rejected(self):
        env = relay_crypto.seal(self.key, {"type": "ping"}, "id-1")
        with self.assertRaises(Exception):
            relay_crypto.open_env(relay_crypto.derive_key("other"), env)


if __name__ == "__main__":
    unittest.main(verbosity=1)
