"""Read-only preflight for the four publisher bots, with publisher 4 also the control bot.

No send, getUpdates, webhook modification, or change to Telegram permissions.
Credentials remain in the local environment; errors never contain token URLs.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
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
    except urllib.error.HTTPError as exc:
        # Never echo HTTPError, response text, or the URL containing the token.
        code=exc.code
        hint={400:"invalid request or chat ID",401:"invalid or revoked token",403:"bot access denied",
              404:"invalid API endpoint or token",429:"rate limited; stop and respect Telegram cooldown"}.get(code,"HTTP failure")
        raise PreflightError(f"{method}: HTTP {code} ({hint})") from None
    except Exception:
        raise PreflightError("Bot API connection or response failure: "+method) from None
    if not isinstance(result,dict) or not result.get("ok") or not isinstance(result.get("result"),dict):
        raise PreflightError("Bot API rejected or malformed response: "+method)
    return result["result"]


def probe_bots(tokens,destination,control_chat,admins,*,call=api):
    if len(tokens)!=4 or len(set(tokens))!=4 or destination>=0 or control_chat>=0 or destination==control_chat:
        raise PreflightError("Four distinct bot tokens and two distinct chats required")
    if not admins or any(type(x) is not int or x<=0 for x in admins):
        raise PreflightError("Explicit control admin IDs required")
    results=[]
    ids=set()
    for index,token in enumerate(tokens):
        role=f"publisher{index+1}"
        def request(method, **params):
            try:
                return call(token,method,**params)
            except PreflightError as exc:
                raise PreflightError(role+": "+str(exc)) from None
        me=request("getMe")
        uid=me.get("id")
        if type(uid) is not int or uid<=0 or not me.get("is_bot") or uid in ids:
            raise PreflightError(role+": bot identity not distinct")
        ids.add(uid)
        chat=destination
        member=request("getChatMember",chat_id=chat,user_id=uid)
        if member.get("user",{}).get("id")!=uid or member.get("status") not in ("administrator","creator"):
            raise PreflightError(role+": bot administrator membership required")
        if member.get("status")!="creator" and member.get("can_post_messages") is not True:
            raise PreflightError(role+": missing channel posting permission")
        results.append({"role":role,"bot_id":uid,"chat_id":destination,"permission_probe":"ok"})
        if index==3:
            role="control"
            chat=control_chat
            control_member=request("getChatMember",chat_id=chat,user_id=uid)
            if control_member.get("user",{}).get("id")!=uid or control_member.get("status") not in ("administrator","creator"):
                raise PreflightError("control: bot administrator membership required")
            if request("getWebhookInfo").get("url"):
                raise PreflightError(role+": existing webhook; operator review required")
            for admin in admins:
                a=request("getChatMember",chat_id=chat,user_id=admin)
                if a.get("user",{}).get("id")!=admin or a.get("status") not in ("administrator","creator"):
                    raise PreflightError(role+": whitelisted user must be group administrator")
            results.append({"role":"control","bot_id":uid,"chat_id":chat,"permission_probe":"ok"})
    return results


TOKEN_NAMES=tuple(f"PUBLISHER_BOT_TOKEN_{slot}" for slot in range(1,5))


def configuration(env):
    required=(*TOKEN_NAMES,"EDZ_NOTIFY_BOT_TOKEN","DEST_CHAT","EDZ_INBOX_CHAT","EDZ_INBOX_USER_IDS")
    missing=[key for key in required if not env.get(key,"").strip()]
    if missing:
        raise PreflightError("Missing configuration: "+", ".join(missing))
    tokens=[env[key].strip() for key in TOKEN_NAMES]
    for key,token in zip(TOKEN_NAMES,tokens):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+",token):
            raise PreflightError("Invalid token format: "+key)
    if len(set(tokens))!=4:
        raise PreflightError("Four publisher tokens must be distinct")
    if env["EDZ_NOTIFY_BOT_TOKEN"].strip()!=tokens[3]:
        raise PreflightError("EDZ_NOTIFY_BOT_TOKEN must equal PUBLISHER_BOT_TOKEN_4")
    chats=[]
    for key in ("DEST_CHAT","EDZ_INBOX_CHAT"):
        raw=env[key].strip()
        if not re.fullmatch(r"-[1-9][0-9]*",raw):
            raise PreflightError("Expected negative numeric chat ID: "+key)
        chats.append(int(raw))
    if chats[0]==chats[1]:
        raise PreflightError("Destination and control chat must differ")
    raw=env["EDZ_INBOX_USER_IDS"].split(",")
    if any(not re.fullmatch(r"[1-9][0-9]*",item.strip()) for item in raw):
        raise PreflightError("Expected positive comma-separated IDs: EDZ_INBOX_USER_IDS")
    return tokens,*chats,[int(item.strip()) for item in raw]


def main():
    try:
        tokens,dest,control,admins=configuration(os.environ)
        for row in probe_bots(tokens,dest,control,admins):
            print(json.dumps(row),flush=True)
    except PreflightError as exc:
        # All PreflightError messages above are static or contain only safe
        # variable names, fixed role/method names and numeric HTTP status.
        print("BOT_PREFLIGHT_STOPPED: "+str(exc),flush=True)
        raise SystemExit(1) from None
    except Exception as exc:
        print("BOT_PREFLIGHT_STOPPED: "+type(exc).__name__,flush=True)
        raise SystemExit(1) from None


if __name__=="__main__":
    main()
