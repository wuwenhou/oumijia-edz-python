"""HTTP adapter conformance tests for the Owner-approved reservation contract.

Real signed HTTP requests are sent to the in-process ThreadingHTTPServer backed
by a temporary SQLite database. Concurrency tests use either two HTTP threads or
two independent LicenseService connections to the same database file.

Owner decision: Issue #5 comment 7770508507 (reservation row 5).
"""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from edzbot.license import keys
from edzbot.license.http_api import STATUS, RequestSigner, start_server
from edzbot.license.service import LicenseError, LicenseService

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "contracts" / "m3"
VER = "0.8.0.8"
KEY = "OUMJ-TEST-TEST-TEST-TEST"
SHA = "a" * 64
DEVICE = "dev-00000001"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Contract(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "license.db"
        self.now = [1_800_000_000.0]
        self.clock = lambda: self.now[0]
        self.pepper = b"p" * 32
        self.secret = b"s" * 32
        self.service = LicenseService(self.path, pepper=self.pepper,
                                      token_secrets={"k1": self.secret}, clock=self.clock)
        self.service.create_plan("basic", 2, 86400)
        self.service.create_license(KEY)
        self.httpd, self.port = start_server(self.service, self.secret, clock=self.clock)
        self.signer = RequestSigner(self.secret, clock=self.clock)
        self.token = self.activate()

    def tearDown(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.service.close()
        self._tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    def _request(self, method, path, payload=None, token=None):
        body = b"" if payload is None else json.dumps(payload).encode()
        headers = self.signer.headers(method, path, body)
        if token is not None:
            headers["X-OUMIJIA-Session-Token"] = token
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                         data=body if method == "POST" else None,
                                         headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.load(reply), reply.read().decode()
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            return exc.code, json.loads(raw), raw

    def post(self, path, payload):
        return self._request("POST", path, payload)

    def get(self, path, token=None):
        return self._request("GET", path, None, token or self.token)

    def activate(self):
        status, body, raw = self.post("/internal/v1/licenses/activate",
                                      {"license_key": KEY, "device_id": DEVICE, "client_version": VER})
        self.assertEqual(status, 200, raw)
        return body["session_token"]

    def reserve(self, key="idem-0001", version="ver-1"):
        return self.post("/internal/v1/reservations",
                         {"session_token": self.token, "version_id": version, "idempotency_key": key,
                          "expected_sha256": SHA, "expected_size_bytes": 1000})

    def commit(self, reservation_id, sha=SHA, size=1000):
        return self.post(f"/internal/v1/reservations/{reservation_id}/commit",
                         {"session_token": self.token, "sha256": sha, "size_bytes": size})

    def release(self, reservation_id, reason="cleanup"):
        return self.post(f"/internal/v1/reservations/{reservation_id}/release",
                         {"session_token": self.token, "reason": reason})

    def charges(self, reservation_id):
        return self.service.db.execute(
            "SELECT count(*) FROM quota_events WHERE reservation_id=?", (reservation_id,)
        ).fetchone()[0]

    # ------------------------------------------------------------------- tests
    def test_golden_fixture_matches_implementation_status_map(self):
        fixture = load_fixture("reservation_lifecycle_v1.json")
        self.assertEqual(fixture["fixture_version"], 1)
        self.assertTrue(fixture["public_test_vectors_only"])
        for code, status in fixture["error_code_status"].items():
            self.assertEqual(STATUS.get(code), status, code)
        ids = {v["id"] for v in fixture["vectors"]}
        self.assertTrue({
            "quota_exhausted", "commit_replay_exact", "commit_conflict",
            "commit_after_released", "commit_after_expired", "release_after_committed",
            "release_replay", "release_after_expired", "race_commit_wins",
            "race_release_wins", "url_deferred",
        }.issubset(ids))

    def test_activation_session_fixture_public_dto_and_token(self):
        fixture = load_fixture("activation_session_v1.json")
        claims = keys.verify_session_token({"k1": self.secret}, self.token,
                                           audience="edz-catalog", now=self.now[0])
        self.assertEqual(set(fixture["token"]["required_claims"]), set(claims))
        self.assertEqual(claims["aud"], "edz-catalog")
        status, body, raw = self.post("/internal/v1/licenses/activate",
                                      {"license_key": KEY, "device_id": DEVICE, "client_version": VER})
        self.assertEqual(status, 200)
        self.assertEqual(set(body), set(fixture["success_response"]["fields"]))
        for field in fixture["forbidden_response_fields"]:
            self.assertNotIn(field, body)
        for field in fixture["forbidden_token_claims"]:
            self.assertNotIn(field, claims)
        self.assertNotIn(KEY, raw)
        self.assertNotIn(self.pepper.decode(), raw)
        # Negative token vectors execute against the real verifier.
        for negative in fixture["negative_vectors"]:
            with self.subTest(negative=negative["id"]):
                forged = dict(claims)
                if negative["id"] == "audience_mismatch":
                    forged["aud"] = "wrong"
                elif negative["id"] == "expired":
                    forged["iat"] = int(self.now[0]) - 3600
                    forged["exp"] = int(self.now[0]) - 10
                elif negative["id"] == "ttl_too_long":
                    forged["exp"] = forged["iat"] + 3601
                elif negative["id"] == "unknown_kid":
                    forged["kid"] = "k9"
                if negative["id"] == "tampered_signature":
                    bad = self.token[:-1] + ("A" if self.token[-1] != "A" else "B")
                else:
                    bad = keys.issue_session_token(self.secret, forged["kid"], forged)
                with self.assertRaises(keys.KeyError_) as ctx:
                    keys.verify_session_token({"k1": self.secret}, bad,
                                              audience="edz-catalog", now=self.now[0])
                self.assertEqual(ctx.exception.code, negative["expect"]["error_code"])

    def test_quota_exhausted_429_limit_reached_with_retry_after(self):
        self.assertEqual(self.reserve("quota-0001", "ver-1")[0], 200)
        self.assertEqual(self.reserve("quota-0002", "ver-2")[0], 200)
        status, body, raw = self.reserve("quota-0003", "ver-3")
        self.assertEqual(status, 429, raw)
        self.assertEqual(body["error"]["code"], "LIMIT_REACHED")
        self.assertGreater(body["details"]["retry_after"], 0)
        # retry_after counts to the end of the current entitlement period.
        self.assertEqual(body["details"]["retry_after"], 86400)
        self.assertTrue(body["details"]["period_end"].endswith("Z"))
        self.assertEqual(body["details"]["limit"], 2)

    def test_commit_replay_conflict_and_no_double_charge(self):
        status, reserved, raw = self.reserve()
        self.assertEqual(status, 200, raw)
        rid = reserved["reservation_id"]
        status, committed, raw = self.commit(rid)
        self.assertEqual(status, 200, raw)
        self.assertEqual(committed["state"], "COMMITTED")
        status, replay, _ = self.commit(rid)
        self.assertEqual(status, 200)
        self.assertEqual(replay, committed)
        self.assertEqual(self.charges(rid), 1)
        status, conflict, _ = self.commit(rid, sha="b" * 64)
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"]["code"], "COMMIT_CONFLICT")
        self.assertEqual(self.charges(rid), 1)

    def test_commit_after_released_is_409(self):
        status, reserved, raw = self.reserve()
        rid = reserved["reservation_id"]
        self.assertEqual(self.release(rid)[1]["state"], "RELEASED")
        status, body, _ = self.commit(rid)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "RESERVATION_NOT_ACTIVE")
        self.assertEqual(self.charges(rid), 0)

    def test_commit_after_expired_is_410(self):
        status, reserved, raw = self.reserve()
        rid = reserved["reservation_id"]
        self.now[0] += 901
        status, body, _ = self.commit(rid)
        self.assertEqual(status, 410)
        self.assertEqual(body["error"]["code"], "RESERVATION_EXPIRED")
        self.assertEqual(self.charges(rid), 0)

    def test_release_after_committed_200_noop_no_refund(self):
        status, reserved, raw = self.reserve()
        rid = reserved["reservation_id"]
        self.assertEqual(self.commit(rid)[1]["state"], "COMMITTED")
        status, noop, raw = self.release(rid)
        self.assertEqual(status, 200, raw)
        self.assertEqual(noop["state"], "COMMITTED")
        self.assertEqual(noop["reservation_id"], rid)
        self.assertIsNone(noop["released_at"])
        self.assertEqual(self.charges(rid), 1)
        status, again, _ = self.release(rid)
        self.assertEqual(status, 200)
        self.assertEqual(again, noop)
        self.assertEqual(self.charges(rid), 1)

    def test_release_terminal_replay(self):
        status, reserved, raw = self.reserve()
        rid = reserved["reservation_id"]
        status, released, raw = self.release(rid)
        self.assertEqual(status, 200, raw)
        status, replay, _ = self.release(rid)
        self.assertEqual(status, 200)
        self.assertEqual(replay, released)
        self.assertEqual(released["state"], "RELEASED")

    def test_release_after_expired_returns_terminal_dto(self):
        status, reserved, raw = self.reserve()
        rid = reserved["reservation_id"]
        self.now[0] += 901
        status, expired, raw = self.release(rid)
        self.assertEqual(status, 200, raw)
        self.assertEqual(expired["state"], "EXPIRED")
        self.assertEqual(self.release(rid)[1], expired)

    def test_url_deferred_reserved_with_get_by_download_id(self):
        status, reserved, raw = self.reserve()
        self.assertEqual(status, 200, raw)
        self.assertEqual(reserved["state"], "RESERVED")
        self.assertIsNone(reserved["url"])
        self.assertEqual(reserved["download_id"], reserved["reservation_id"])
        status, polled, raw = self.get(f"/internal/v1/reservations/{reserved['download_id']}")
        self.assertEqual(status, 200, raw)
        self.assertEqual(polled, reserved)
        # GET never mutates state and never charges.
        self.assertEqual(self.charges(reserved["reservation_id"]), 0)

    def test_race_commit_release_over_http_exactly_one_terminal_winner(self):
        # Test-fixture capacity only (not a change to any FREE/VIP policy):
        # six independent race reservations need six live slots.
        with self.service.tx():
            self.service.db.execute("UPDATE plans SET quota_limit=100 WHERE plan='basic'")
        outcomes = []
        for iteration in range(6):
            status, reserved, raw = self.reserve(f"race-{iteration:04d}", f"ver-race-{iteration}")
            self.assertEqual(status, 200, raw)
            rid = reserved["reservation_id"]
            barrier = threading.Barrier(2)
            results = []
            lock = threading.Lock()

            def call(name, fn):
                barrier.wait()
                try:
                    result = (name, fn())
                except Exception as exc:  # pragma: no cover - surfaced below
                    result = (name, ("EXC", repr(exc)))
                with lock:
                    results.append(result)

            threads = [
                threading.Thread(target=call, args=("commit", lambda: self.commit(rid))),
                threading.Thread(target=call, args=("release", lambda: self.release(rid))),
            ]
            for t in threads: t.start()
            for t in threads: t.join()
            final = self.service.db.execute(
                "SELECT state FROM reservations WHERE reservation_id=?", (rid,)
            ).fetchone()["state"]
            charges = self.charges(rid)
            states = [r[1][1]["state"] for r in results if isinstance(r[1], tuple) and r[1][0] == 200]
            self.assertTrue(states, results)
            self.assertEqual(set(states), {final})
            self.assertEqual(charges, 1 if final == "COMMITTED" else 0)
            outcomes.append(final)
        self.assertTrue(outcomes)

    def test_race_two_sqlite_connections_charge_once(self):
        status, reserved, raw = self.reserve("race-conn", "ver-race-conn")
        rid = reserved["reservation_id"]
        peers = [LicenseService(self.path, pepper=self.pepper,
                                token_secrets={"k1": self.secret}, clock=self.clock) for _ in range(2)]
        claims = {"sub": self.service.db.execute("SELECT license_id FROM licenses").fetchone()[0],
                  "dev": keys.keyed_hash(self.pepper, DEVICE, "device")}
        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()

        def attempt(name, fn, svc):
            barrier.wait()
            try:
                result = (name, "WIN", fn(svc)["state"])
            except LicenseError as exc:
                result = (name, "LOSE", exc.code)
            with lock:
                results.append(result)

        threads = [
            threading.Thread(target=attempt, args=("commit", lambda s: s.commit(rid, claims["dev"], SHA, 1000), peers[0])),
            threading.Thread(target=attempt, args=("release", lambda s: s.release(rid, claims["dev"], "race"), peers[1])),
        ]
        for t in threads: t.start()
        for t in threads: t.join()
        for peer in peers: peer.close()
        final = self.service.db.execute("SELECT state FROM reservations WHERE reservation_id=?", (rid,)).fetchone()["state"]
        charges = self.charges(rid)
        if final == "COMMITTED":
            self.assertEqual(sorted(r[2] for r in results), ["COMMITTED", "COMMITTED"])
            self.assertEqual(charges, 1)
        else:
            self.assertEqual(final, "RELEASED")
            self.assertEqual([r[2] for r in results if r[1] == "LOSE"], ["RESERVATION_NOT_ACTIVE"])
            self.assertEqual(charges, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
