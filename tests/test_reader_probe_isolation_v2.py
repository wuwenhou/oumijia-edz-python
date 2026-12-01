import asyncio
import json
from types import SimpleNamespace
import pytest

from edzbot.read_cli_v2 import probe_peers, diagnostic_reason
from edzbot.state_v2 import StateError


class FakeRead:
    def __init__(self, errors=None):
        self.errors=errors or {}
        self.calls=[]

    async def source_access(self, chat):
        if isinstance(self.errors.get(chat),StateError) and str(self.errors[chat])=="Protected channel is not eligible":
            return False
        return True

    async def source_latest(self, chat):
        if isinstance(self.errors.get(chat),StateError) and str(self.errors[chat])=="Protected channel is not eligible":
            self.calls.append(chat)
            return [SimpleNamespace(id=7)]
        return await self.get_messages(chat,limit=1)

    async def get_messages(self, chat, *, limit):
        assert limit == 1
        self.calls.append(chat)
        if chat in self.errors:
            raise self.errors[chat]
        return [SimpleNamespace(id=7)]


@pytest.mark.parametrize("reason", [
    "Protected message",
    "Channel membership required",
])
def test_held_source_does_not_hide_other_source_or_destination(reason,capsys):
    t=FakeRead({-101:StateError(reason)})
    assert asyncio.run(probe_peers(t,(-101,-102),-103,slot=1)) == [-101]
    assert t.calls == [-101,-102,-103]
    rows=[json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["read_access"] for r in rows] == ["held","ok","ok"]
    assert rows[0]["reason"] == diagnostic_reason(StateError(reason))


def test_destination_protection_stays_strict():
    t=FakeRead({-103:StateError("Protected channel is not eligible")})
    with pytest.raises(StateError):
        asyncio.run(probe_peers(t,(-101,-102),-103,slot=2))


def test_unexpected_source_failure_stays_strict():
    t=FakeRead({-101:StateError("Message chat identity mismatch")})
    with pytest.raises(StateError):
        asyncio.run(probe_peers(t,(-101,-102),-103,slot=2))
    assert t.calls == [-101]


def test_all_eligible():
    t=FakeRead()
    assert asyncio.run(probe_peers(t,(-101,-102),-103,slot=2)) == []


def test_channel_flag_reported_without_local_source_rejection(capsys):
    t=FakeRead({-101:StateError("Protected channel is not eligible")})
    assert asyncio.run(probe_peers(t,(-101,-102),-103,slot=1)) == []
    rows=[json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0]["channel_protected"] is True
    assert rows[0]["download_eligibility"] == "not_tested"
    assert rows[1]["read_access"] == "ok"
    assert t.calls == [-101,-102,-103]
