import asyncio
import json
import pytest
from edzbot.read_cli_v2 import checked_probe, diagnostic_reason
from edzbot.state_v2 import StateError


@pytest.mark.parametrize("message,reason", [
    ("Protected channel is not eligible", "PROTECTED_CHANNEL"),
    ("Protected message", "PROTECTED_MESSAGE"),
    ("Reader identity mismatch", "IDENTITY_MISMATCH"),
    ("Channel membership required", "MEMBERSHIP_REQUIRED"),
    ("Reader login required", "LOGIN_REQUIRED"),
    ("secret arbitrary text", "STATE_ERROR"),
])
def test_state_diagnostic_allowlist(message, reason):
    assert diagnostic_reason(StateError(message)) == reason


def test_probe_reports_reader_and_chat_without_secrets(capsys):
    async def fail():
        raise StateError("Protected channel is not eligible")
    with pytest.raises(StateError):
        asyncio.run(checked_probe(fail(),slot=2,stage="source",chat=-100123))
    assert json.loads(capsys.readouterr().err) == {
        "reader_slot":2,"stage":"source","reason":"PROTECTED_CHANNEL","chat_id":-100123
    }


def test_unexpected_value_error_is_redacted(capsys):
    async def fail():
        raise ValueError("secret phone and token")
    with pytest.raises(ValueError):
        asyncio.run(checked_probe(fail(),slot=1,stage="account"))
    result=capsys.readouterr().err
    assert "secret" not in result
    assert json.loads(result)["reason"] == "VALUE_ERROR"
