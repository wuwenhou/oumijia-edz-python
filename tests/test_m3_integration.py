"""Local integration test: signed Worker -> License Server HTTP contract."""
import hashlib
import hmac
import json
import pathlib
import tempfile
import unittest
import urllib.error
import urllib.request

from edzbot.license.http_api import RequestSigner, canonical_signature_input, start_server
from edzbot.license.service import LicenseService

VER = "0.8.0.8"
KEY = "OUMJ-AAAA-BBBB-CCCC-DDDD"
SHA = "a" * 64


class Integration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "license.db"
        self.now = [1_800_000_000.0]
        self.clock = lambda: self.now[0]
        self.pepper = b"p" * 32
        self.secret = b"s" * 32
        self.service = LicenseService(self.path, pepper=self.pepper, token_secrets={"k1": self.secret}, clock=self.clock)
        self.service.create_plan("basic", 2, 86400)
        self.service.create_license(KEY)
        self.httpd, self.port = start_server(self.service, self.secret, clock=self.clock)
        self.signer = RequestSigner(self.secret, clock=self.clock)

    def tearDown(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.service.close()
        self._tmp.cleanup()

    def post(self, path, payload, signer=None):
        body = json.dumps(payload).encode()
        headers = (signer or self.signer).headers("POST", path, body)
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body,
                                         headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.load(reply), reply.read().decode()
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            return exc.code, json.loads(raw), raw

    def activate(self):
        status, body, raw = self.post("/internal/v1/licenses/activate",
                                     {"license_key": KEY, "device_id": "dev-00000001", "client_version": VER})
        self.assertEqual(status, 200, raw)
        self.assertNotIn(KEY, raw)
        return body["session_token"]

    def test_activation_and_download_flow(self):
        token = self.activate()
        base = {"session_token": token, "version_id": "ver-1", "idempotency_key": "idem-0001",
                "expected_sha256": SHA, "expected_size_bytes": 1000}
        status, body, raw = self.post("/internal/v1/reservations", base)
        self.assertEqual(status, 200, raw)
        reservation = body["reservation_id"]
        # Idempotent replay returns the same reservation.
        status, replay, _ = self.post("/internal/v1/reservations", base)
        self.assertEqual(status, 200)
        self.assertEqual(replay["reservation_id"], reservation)
        # Idempotency conflict on a different payload.
        status, body, _ = self.post("/internal/v1/reservations", dict(base, version_id="ver-2"))
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "IDEMPOTENCY_CONFLICT")
        # Wrong client hash does not charge.
        status, body, _ = self.post(f"/internal/v1/reservations/{reservation}/commit",
                                   {"session_token": token, "sha256": "b" * 64, "size_bytes": 1000})
        self.assertEqual(status, 422)
        # Correct commit.
        status, body, _ = self.post(f"/internal/v1/reservations/{reservation}/commit",
                                   {"session_token": token, "sha256": SHA, "size_bytes": 1000})
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "COMMITTED")
        # Owner decision row 5: release after COMMITTED is a 200 no-op.
        status, body, _ = self.post(f"/internal/v1/reservations/{reservation}/release",
                                   {"session_token": token, "reason": "cancel"})
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "COMMITTED")

    def test_leading_zero_timestamp_rejected_even_when_signature_is_valid(self):
        path = "/internal/v1/licenses/activate"
        payload = {"license_key": KEY, "device_id": "dev-00000001", "client_version": VER}
        body = json.dumps(payload).encode()
        timestamp = "01800000000"
        nonce = "nonce-leading-0001"
        canonical = canonical_signature_input("POST", path, timestamp, nonce, body)
        signature = hmac.new(self.secret, canonical, hashlib.sha256).hexdigest()
        headers = {
            "X-OUMIJIA-Timestamp": timestamp,
            "X-OUMIJIA-Nonce": nonce,
            "X-OUMIJIA-Signature": signature,
            "Content-Type": "application/json",
        }
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body,
                                         headers=headers, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)
        error = json.loads(ctx.exception.read().decode())
        self.assertEqual(error["error"]["code"], "UNAUTHORIZED")

    def test_unsigned_rejected(self):
        body = json.dumps({"x": 1}).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/internal/v1/reservations",
                                         data=body, headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)

    def test_replay_and_stale_timestamp(self):
        payload = {"license_key": KEY, "device_id": "dev-00000001", "client_version": VER}
        body = json.dumps(payload).encode()
        headers = self.signer.headers("POST", "/internal/v1/licenses/activate", body)
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/internal/v1/licenses/activate",
                                         data=body, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=10) as reply:
            self.assertEqual(reply.status, 200)
        replay = urllib.request.Request(f"http://127.0.0.1:{self.port}/internal/v1/licenses/activate",
                                        data=body, headers=headers, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(replay, timeout=10)
        self.assertEqual(ctx.exception.code, 401)
        stale = RequestSigner(self.secret, clock=lambda: self.now[0] - 1000)
        status, body, _ = self.post("/internal/v1/licenses/activate", payload, signer=stale)
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "UNAUTHORIZED_STALE")

    def test_reservation_terminal_http_error_mapping(self):
        token = self.activate()
        base = {
            "session_token": token,
            "version_id": "ver-expired",
            "idempotency_key": "idem-expired-01",
            "expected_sha256": SHA,
            "expected_size_bytes": 1000,
        }
        status, reserved, raw = self.post("/internal/v1/reservations", base)
        self.assertEqual(status, 200, raw)
        reservation_id = reserved["reservation_id"]

        self.now[0] += 901
        status, replay, raw = self.post("/internal/v1/reservations", base)
        self.assertEqual(status, 200, raw)
        self.assertEqual(replay["state"], "EXPIRED")

        status, expired_error, _ = self.post(
            f"/internal/v1/reservations/{reservation_id}/commit",
            {"session_token": token, "sha256": SHA, "size_bytes": 1000},
        )
        self.assertEqual(status, 410)
        self.assertEqual(expired_error["error"]["code"], "RESERVATION_EXPIRED")

        new_base = dict(base, version_id="ver-released", idempotency_key="idem-released-02")
        status, released, raw = self.post("/internal/v1/reservations", new_base)
        self.assertEqual(status, 200, raw)
        released_id = released["reservation_id"]
        status, released, raw = self.post(
            f"/internal/v1/reservations/{released_id}/release",
            {"session_token": token, "reason": "user_cancel"},
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(released["state"], "RELEASED")
        status, inactive_error, _ = self.post(
            f"/internal/v1/reservations/{released_id}/commit",
            {"session_token": token, "sha256": SHA, "size_bytes": 1000},
        )
        self.assertEqual(status, 409)
        self.assertEqual(inactive_error["error"]["code"], "RESERVATION_NOT_ACTIVE")

    def test_quota_exhausted_http(self):
        token = self.activate()
        for i in range(2):
            status, _, _ = self.post("/internal/v1/reservations",
                                    {"session_token": token, "version_id": f"ver-{i}", "idempotency_key": f"quota-{i:04d}",
                                     "expected_sha256": SHA, "expected_size_bytes": 1000})
            self.assertEqual(status, 200)
        status, body, _ = self.post("/internal/v1/reservations",
                                    {"session_token": token, "version_id": "ver-9", "idempotency_key": "quota-0009",
                                     "expected_sha256": SHA, "expected_size_bytes": 1000})
        self.assertEqual(status, 429)
        self.assertEqual(body["error"]["code"], "LIMIT_REACHED")
        self.assertGreater(body["details"]["retry_after"], 0)
        self.assertIn("period_end", body["details"])

    def test_server_outage_does_not_charge(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = None
        with self.assertRaises(urllib.error.URLError):
            self.post("/internal/v1/reservations",
                      {"session_token": "x", "version_id": "v", "idempotency_key": "idem-0001",
                       "expected_sha256": SHA, "expected_size_bytes": 1000})
        usage = self.service.quota_usage(self.service.db.execute("SELECT license_id FROM licenses").fetchone()[0])
        self.assertEqual(usage["committed"], 0)


if __name__ == "__main__":
    unittest.main()
