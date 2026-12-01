import pytest
from unittest.mock import patch
from edzbot.config import Config


@pytest.mark.parametrize("env,expected",[
    ({"PUBLISHER_BOT_TOKEN_4":"4:abc"},"4:abc"),
    ({"PUBLISHER_BOT_TOKEN_4":"4:abc","EDZ_NOTIFY_BOT_TOKEN":"5:old"},"4:abc"),
    ({"PUBLISHER_BOT_TOKEN_4":"","EDZ_NOTIFY_BOT_TOKEN":"5:old"},""),
    ({"EDZ_NOTIFY_BOT_TOKEN":"5:old"},"5:old"),
])
def test_notify_token_precedence(env,expected):
    with patch("edzbot.config.load_dotenv",return_value=None):
        with patch.dict("os.environ",env,clear=True):
            assert Config.load(require_telegram=False).notify_bot_token==expected
