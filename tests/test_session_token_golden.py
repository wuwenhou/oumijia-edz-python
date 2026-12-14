"""Cross-runtime oumj1 session-token issuer known-answer test."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from edzbot.license.keys import issue_session_token, verify_session_token


class SessionTokenGoldenTests(unittest.TestCase):
    def test_backend_issuer_matches_shared_cloudflare_verifier_vector(self):
        fixture = Path(__file__).resolve().parents[1] / "contracts" / "session_token_v1_golden.json"
        vector = json.loads(fixture.read_text(encoding="utf-8"))
        secret = bytes.fromhex(vector["secret_hex"])
        issued = issue_session_token(secret, vector["kid"], vector["claims"])

        self.assertEqual(issued, vector["token"])
        verified = verify_session_token(
            {vector["kid"]: secret},
            issued,
            audience=vector["audience"],
            now=vector["now_seconds"],
        )
        self.assertEqual(verified["sub"], vector["claims"]["sub"])
        self.assertEqual(verified["dev"], vector["claims"]["dev"])
        self.assertEqual(verified["jti"], vector["claims"]["jti"])
        self.assertEqual(verified["kid"], vector["kid"])


if __name__ == "__main__":
    unittest.main()
