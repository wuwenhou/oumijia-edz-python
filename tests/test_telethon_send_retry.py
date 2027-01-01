"""FilePart0Missing during send must be a self-healing transient error.

Regression for the 2026-12-31 stall: one part failed with
FilePart0MissingError on its final attempt, the unit was paused exhausted,
and strict ordering blocked every later unit. The processor treats
transient errors carrying retry_after as self-healing (never exhausting),
so the transport must set retry_after for this Telegram upload glitch.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from edz_lite.telethon_transport import TelethonTransport
from edz_lite.transport import TransientTransportError


class FilePart0MissingError(Exception):
    pass


class _FakeClient:
    async def send_file(self, *args, **kwargs):
        raise FilePart0MissingError("File part 0 missing (caused by SendMediaRequest)")


def _transport() -> TelethonTransport:
    transport = object.__new__(TelethonTransport)
    transport._client = _FakeClient()
    transport._entities = {123: object()}
    transport.send_timeout = 10.0
    return transport


def test_filepart0_missing_is_self_healing_transient():
    transport = _transport()
    with pytest.raises(TransientTransportError) as excinfo:
        asyncio.run(transport._send(123, Path("/tmp/part.edz"), "part.edz", ""))
    assert excinfo.value.retry_after == 5
