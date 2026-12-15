"""Session-token verifier contract, aligned with Cloudflare src/auth/session.ts.

Uses the shared public golden vector; negative cases are generated from it.
SQLite/Python prototype only: it is not a D1 or deployed-Worker test.
"""
import json
import pathlib
import unittest

from edzbot.license import keys

ROOT = pathlib.Path(__file__).resolve().parents[1]
GOLDEN = json.loads((ROOT / "contracts" / "session_token_v1_golden.json").read_text(encoding="utf-8"))
SECRET = bytes.fromhex(GOLDEN["secret_hex"])
NOW = GOLDEN["now_seconds"]


def issue(overrides=None, *, kid=None):
    claims = dict(GOLDEN["claims"])
    if overrides:
        claims.update(overrides)
    return keys.issue_session_token(SECRET, kid or GOLDEN["kid"], claims)


class SessionTokenContract(unittest.TestCase):
    def verify(self, token, *, audience=None, now=NOW):
        return keys.verify_session_token({GOLDEN["kid"]: SECRET}, token,
                                        audience=audience or GOLDEN["audience"], now=now)

    def assertCode(self, token, code, **kwargs):
        with self.assertRaises(keys.KeyError_) as ctx:
            self.verify(token, **kwargs)
        self.assertEqual(ctx.exception.code, code)

    def test_golden_vector_verifies(self):
        claims = self.verify(GOLDEN["token"])
        self.assertEqual(claims["sub"], GOLDEN["claims"]["sub"])
        self.assertEqual(claims["kid"], GOLDEN["kid"])

    def test_non_canonical_payload_rejected(self):
        prefix, payload, signature = GOLDEN["token"].split(".")
        variants = [payload + "=", payload + "A", payload[:-1] + ("B" if payload[-1] != "B" else "C")]
        for variant in variants:
            with self.subTest(payload_tail=variant[-8:]), self.assertRaises(keys.KeyError_):
                self.verify(f"{prefix}.{variant}.{signature}")

    def test_required_claims(self):
        for claim in ("sub", "dev", "aud", "iat", "exp", "jti", "plan"):
            claims = dict(GOLDEN["claims"])
            del claims[claim]
            token = keys.issue_session_token(SECRET, GOLDEN["kid"], claims)
            with self.subTest(claim=claim):
                self.assertCode(token, "UNAUTHORIZED_CLAIMS")

    def test_claim_types(self):
        bad = (("sub", 123), ("dev", None), ("jti", ""), ("plan", ["x"]), ("aud", 5))
        for claim, value in bad:
            with self.subTest(claim=claim, value=value):
                self.assertCode(issue({claim: value}), "UNAUTHORIZED_CLAIMS")

    def test_numeric_claims_are_safe_integers(self):
        bad = (("iat", 1.5), ("exp", True), ("iat", "1800000000"), ("exp", keys.SAFE_INTEGER_MAX + 1))
        for claim, value in bad:
            with self.subTest(claim=claim, value=value):
                self.assertCode(issue({claim: value}), "UNAUTHORIZED_CLAIMS")

    def test_expiry_ordering(self):
        self.assertCode(issue({"exp": GOLDEN["claims"]["iat"]}), "UNAUTHORIZED_CLAIMS")
        self.assertCode(issue({"iat": 1000, "exp": 2000}), "UNAUTHORIZED_EXPIRED")

    def test_max_ttl(self):
        self.assertCode(issue({"exp": GOLDEN["claims"]["iat"] + keys.SESSION_MAX_TTL_SECONDS + 1}), "UNAUTHORIZED_TTL")
        ok = issue({"exp": GOLDEN["claims"]["iat"] + keys.SESSION_MAX_TTL_SECONDS})
        self.verify(ok)

    def test_future_iat_skew(self):
        self.assertCode(issue({"iat": NOW + keys.SESSION_FUTURE_IAT_SKEW_SECONDS + 1, "exp": NOW + 3600}),
                        "UNAUTHORIZED_IAT_FUTURE")
        self.verify(issue({"iat": NOW + keys.SESSION_FUTURE_IAT_SKEW_SECONDS, "exp": NOW + 3600}))

    def test_unknown_kid_and_bad_signature(self):
        self.assertCode(issue(kid="unknown-kid"), "UNAUTHORIZED_UNKNOWN_KID")
        self.assertCode(GOLDEN["token"][:-2] + ("xx" if not GOLDEN["token"].endswith("xx") else "yy"), "UNAUTHORIZED")

    def test_audience(self):
        self.assertCode(GOLDEN["token"], "UNAUTHORIZED_AUDIENCE", audience="other-audience")


if __name__ == "__main__":
    unittest.main()
