import pytest
from edzbot.bot_preflight_v2 import probe_bots, PreflightError

TOKENS=["first","second","third","control"]
DEST=-100123
CONTROL=-100456

class Fake:
    def __init__(self):
        self.ids=dict(zip(TOKENS,[1,2,3,4]))
        self.post=True
        self.webhook=""
        self.admin=True
    def __call__(self,token,method,**kw):
        uid=self.ids[token]
        if method=="getMe":
            return {"id":uid,"is_bot":True}
        if method=="getWebhookInfo":
            return {"url":self.webhook}
        if method=="getChatMember":
            assert kw["chat_id"]==(DEST if token!="control" else CONTROL)
            user=kw["user_id"]
            return {"user":{"id":user},"status":"administrator" if user==uid or self.admin else "member","can_post_messages":self.post}
        raise AssertionError("Unexpected API method")

def probe(fake):
    return probe_bots(TOKENS,DEST,CONTROL,[99],call=fake)

def test_all_three_bots():
    assert [r["role"] for r in probe(Fake())]==["publisher1","publisher2","publisher3","control"]

def test_duplicate_account():
    f=Fake()
    f.ids["second"]=1
    with pytest.raises(PreflightError):
        probe(f)

def test_missing_post_permission():
    f=Fake()
    f.post=False
    with pytest.raises(PreflightError):
        probe(f)

def test_existing_webhook():
    f=Fake()
    f.webhook="https://example.invalid"
    with pytest.raises(PreflightError):
        probe(f)

def test_unprivileged_admin():
    f=Fake()
    f.admin=False
    with pytest.raises(PreflightError):
        probe(f)


def test_missing_configuration_reports_names_not_values():
    from edzbot.bot_preflight_v2 import configuration
    with pytest.raises(PreflightError,match="Missing configuration:"):
        configuration({})


def test_invalid_configuration_does_not_expose_token():
    from edzbot.bot_preflight_v2 import configuration
    env={"PUBLISHER1_BOT_TOKEN":"private-invalid-value","PUBLISHER2_BOT_TOKEN":"2:abc",
         "PUBLISHER3_BOT_TOKEN":"3:xyz","EDZ_NOTIFY_BOT_TOKEN":"4:xyz","DEST_CHAT":"-100123","EDZ_INBOX_CHAT":"-100456",
         "EDZ_INBOX_USER_IDS":"99"}
    with pytest.raises(PreflightError,match="Invalid token format: PUBLISHER1_BOT_TOKEN") as e:
        configuration(env)
    assert "private-invalid-value" not in str(e.value)


def test_diagnostic_identifies_publisher():
    f=Fake()
    f.post=False
    with pytest.raises(PreflightError,match="publisher1: missing channel posting permission"):
        probe(f)


def test_http_error_does_not_expose_token_url(monkeypatch):
    from urllib.error import HTTPError
    from edzbot.bot_preflight_v2 import api
    def fail(req,**kw):
        raise HTTPError(req.full_url,401,"Unauthorized",{},None)
    monkeypatch.setattr("urllib.request.urlopen",fail)
    with pytest.raises(PreflightError,match="HTTP 401") as e:
        api("123:secret-value","getMe")
    assert "secret-value" not in str(e.value)


def test_third_bot_token_required():
    from edzbot.bot_preflight_v2 import configuration
    env={"PUBLISHER1_BOT_TOKEN":"1:abc","PUBLISHER2_BOT_TOKEN":"2:abc",
         "EDZ_NOTIFY_BOT_TOKEN":"4:abc","DEST_CHAT":"-100123",
         "EDZ_INBOX_CHAT":"-100456","EDZ_INBOX_USER_IDS":"99"}
    with pytest.raises(PreflightError,match="Missing configuration: PUBLISHER3_BOT_TOKEN"):
        configuration(env)
