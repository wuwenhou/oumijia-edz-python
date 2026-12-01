import pytest
from edzbot.bot_preflight_v2 import probe_bots, PreflightError

TOKENS=["first","second","control"]
DEST=-100123
CONTROL=-100456

class Fake:
    def __init__(self):
        self.ids=dict(zip(TOKENS,[1,2,3]))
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
    assert [r["role"] for r in probe(Fake())]==["publisher1","publisher2","control"]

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
