"""Read-only preflight for the two publisher bots and control bot.

No send, getUpdates, webhook modification, or change to Telegram permissions.
Credentials remain in the local environment; errors never contain token URLs.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request


class PreflightError(RuntimeError):
    pass


def api(token, method, **params):
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+",token or ""):
        raise PreflightError("Missing or invalid bot token")
    if method not in {"getMe","getChatMember","getWebhookInfo"}:
        raise PreflightError("Read-only Bot API method required")
    req=urllib.request.Request(
        "https://api.telegram.org/bot"+token+"/"+method,
        data=urllib.parse.urlencode(params).encode(),method="POST")
    try:
        with urllib.request.urlopen(req,timeout=45) as reply:
            result=json.load(reply)
    except Exception:
        raise PreflightError("Bot API request failed: "+method) from None
    if not result.get("ok"):
        raise PreflightError("Bot API rejected "+method)
    return result["result"]


def probe_bots(tokens,destination,control_chat,admins,*,call=api):
    if len(tokens)!=3 or len(set(tokens))!=3 or destination>=0 or control_chat>=0 or destination==control_chat:
        raise PreflightError("Three distinct bot tokens and two distinct chats required")
    if not admins or any(type(x) is not int or x<=0 for x in admins):
        raise PreflightError("Explicit control admin IDs required")
    results=[]
    ids=set()
    for index,token in enumerate(tokens):
        me=call(token,"getMe")
        uid=me.get("id")
        if type(uid) is not int or uid<=0 or not me.get("is_bot") or uid in ids:
            raise PreflightError("Bot identity not distinct")
        ids.add(uid)
        chat=destination if index<2 else control_chat
        member=call(token,"getChatMember",chat_id=chat,user_id=uid)
        if member.get("user",{}).get("id")!=uid or member.get("status") not in ("administrator","creator"):
            raise PreflightError("Bot administrator membership required")
        if index<2 and member.get("status")!="creator" and member.get("can_post_messages") is not True:
            raise PreflightError("Publisher lacks channel posting permission")
        if index==2:
            if call(token,"getWebhookInfo").get("url"):
                raise PreflightError("Control bot already has webhook; operator review required")
            for admin in admins:
                a=call(token,"getChatMember",chat_id=chat,user_id=admin)
                if a.get("user",{}).get("id")!=admin or a.get("status") not in ("administrator","creator"):
                    raise PreflightError("Whitelisted user must be control group administrator")
        results.append({"role":f"publisher{index+1}" if index<2 else "control","bot_id":uid,
                        "chat_id":chat,"permission_probe":"ok"})
    return results


def main():
    try:
        tokens=[os.environ.get(k,"") for k in ("PUBLISHER1_BOT_TOKEN","PUBLISHER2_BOT_TOKEN","EDZ_NOTIFY_BOT_TOKEN")]
        dest=int(os.environ["DEST_CHAT"])
        control=int(os.environ["EDZ_INBOX_CHAT"])
        admins=[int(x.strip()) for x in os.environ["EDZ_INBOX_USER_IDS"].split(",") if x.strip()]
        for row in probe_bots(tokens,dest,control,admins):
            print(json.dumps(row),flush=True)
    except Exception as exc:
        print("BOT_PREFLIGHT_STOPPED: "+type(exc).__name__)
        raise SystemExit(1)


if __name__=="__main__":
    main()
