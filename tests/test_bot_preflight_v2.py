import pytest
from edzbot.bot_preflight_v2 import probe_bots, PreflightError

TOKENS=["first","second","third","fourth"]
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
            assert kw["chat_id"]==DEST or (token=="fourth" and kw["chat_id"]==CONTROL)
            user=kw["user_id"]
            return {"user":{"id":user},"status":"administrator" if user==uid or self.admin else "member","can_post_messages":self.post}
        raise AssertionError("Unexpected API method")

def probe(fake):
    return probe_bots(TOKENS,DEST,CONTROL,[99],call=fake)

def test_four_bots_five_roles():
    assert [r["role"] for r in probe(Fake())]==["publisher1","publisher2","publisher3","publisher4","control"]
    rows=probe(Fake())
    assert rows[3]["bot_id"]==rows[4]["bot_id"]
    assert rows[3]["chat_id"]==DEST and rows[4]["chat_id"]==CONTROL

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
    env={"PUBLISHER_BOT_TOKEN_1":"private-invalid-value","PUBLISHER_BOT_TOKEN_2":"2:abc",
         "PUBLISHER_BOT_TOKEN_3":"3:xyz","PUBLISHER_BOT_TOKEN_4":"4:xyz","EDZ_NOTIFY_BOT_TOKEN":"4:xyz","DEST_CHAT":"-100123","EDZ_INBOX_CHAT":"-100456",
         "EDZ_INBOX_USER_IDS":"99"}
    with pytest.raises(PreflightError,match="Invalid token format: PUBLISHER_BOT_TOKEN_1") as e:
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


def test_fourth_bot_token_required():
    from edzbot.bot_preflight_v2 import configuration
    env={"PUBLISHER_BOT_TOKEN_1":"1:abc","PUBLISHER_BOT_TOKEN_2":"2:abc",
         "PUBLISHER_BOT_TOKEN_3":"3:abc","EDZ_NOTIFY_BOT_TOKEN":"4:abc","DEST_CHAT":"-100123",
         "EDZ_INBOX_CHAT":"-100456","EDZ_INBOX_USER_IDS":"99"}
    with pytest.raises(PreflightError,match="Missing configuration: PUBLISHER_BOT_TOKEN_4"):
        configuration(env)


def test_shared_control_token_required():
    from edzbot.bot_preflight_v2 import configuration
    env={f"PUBLISHER_BOT_TOKEN_{i}":f"{i}:abc" for i in range(1,5)}
    env.update(EDZ_NOTIFY_BOT_TOKEN="5:abc",DEST_CHAT="-100123",EDZ_INBOX_CHAT="-100456",EDZ_INBOX_USER_IDS="99")
    with pytest.raises(PreflightError,match="must equal PUBLISHER_BOT_TOKEN_4"):
        configuration(env)
    env["EDZ_NOTIFY_BOT_TOKEN"]="4:abc"
    assert configuration(env)[0]==["1:abc","2:abc","3:abc","4:abc"]


def test_fourth_requires_post_and_control_membership():
    def call(token,method,**kw):
        result=Fake()(token,method,**kw)
        if token=="fourth" and method=="getChatMember" and kw["chat_id"]==DEST:
            result["can_post_messages"]=False
        return result
    with pytest.raises(PreflightError,match="publisher4: missing channel posting permission"):
        probe_bots(TOKENS,DEST,CONTROL,[99],call=call)
