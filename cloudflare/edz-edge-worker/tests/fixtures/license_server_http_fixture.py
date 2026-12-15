"""Local-only HTTP sidecar for Worker↔License Server integration tests.

Uses the repository's real SQLite LicenseService and stdlib HTTP handler.
All keys, license records, database files and ports are ephemeral test data.
"""
from __future__ import annotations

import json
import pathlib
import signal
import sys
import tempfile
import threading

BACKEND_ROOT = pathlib.Path(__import__("os").environ["OUMIJIA_BACKEND_REF_ROOT"]).resolve()
sys.path.insert(0, str(BACKEND_ROOT))

from edzbot.license.http_api import start_server
from edzbot.license.service import LicenseService


def main() -> None:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda _signum, _frame: stop.set())
    signal.signal(signal.SIGINT, lambda _signum, _frame: stop.set())

    with tempfile.TemporaryDirectory(prefix="oumijia-m3-http-e2e-") as directory:
        service = LicenseService(
            pathlib.Path(directory) / "license.sqlite",
            pepper=b"p" * 32,
            token_secrets={"k1": b"s" * 32},
            kid="k1",
        )
        service.create_plan("FREE", quota_limit=2, quota_window_seconds=86400)
        license_ref = service.create_license(
            "OUMIJ-AAAA-BBBB-CCCC-DDDD",
            plan="FREE",
            license_id="lic_worker_http_e2e",
        )
        httpd, port = start_server(service, b"h" * 32, host="127.0.0.1", port=0)
        try:
            # Only test bootstrap metadata goes to stdout. The child process is local.
            print(json.dumps({
                "port": port,
                "license_ref": license_ref,
                "license_key": "OUMIJ-AAAA-BBBB-CCCC-DDDD",
                "device_id": "worker-http-integration-device-0001",
            }), flush=True)
            stop.wait()
        finally:
            httpd.shutdown()
            httpd.server_close()
            service.close()


if __name__ == "__main__":
    main()
