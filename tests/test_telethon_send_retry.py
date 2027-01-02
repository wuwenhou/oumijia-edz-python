"""Missing file parts during send must be self-healing transient errors.

Regression for the 2026-12-31 FilePart0Missing stall and the 2027-01-02
FilePartMissing (part 33) stall on row:58: a part failed after FloodWait
retries had already pushed attempts past max_attempts, the unit was paused
exhausted, and strict ordering blocked every later unit. The processor treats
transient errors carrying retry_after as self-healing (never exhausting), so
the transport must set retry_after for both missing-part error classes.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from edz_lite.telethon_transport import TelethonTransport
from edz_lite.transport import TransientTransportError


class FilePart0MissingError(Exception):
    pass


class RPCError(Exception):
    pass


class FilePartMissingError(RPCError):
    pass


class _FakeClient:
    async def send_file(self, *args, **kwargs):
        raise FilePart0MissingError("File part 0 missing (caused by SendMediaRequest)")


class _FakeMissingPartClient:
    async def send_file(self, *args, **kwargs):
        raise FilePartMissingError(
            "Part 33 of the file is missing from storage (caused by SendMediaRequest)"
        )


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


def test_filepart_missing_nonzero_part_is_self_healing_transient():
    transport = _transport()
    transport._client = _FakeMissingPartClient()
    with pytest.raises(TransientTransportError) as excinfo:
        asyncio.run(transport._send(123, Path("/tmp/part.edz"), "part.edz", ""))
    assert excinfo.value.retry_after == 5
