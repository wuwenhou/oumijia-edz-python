"""Official Bot API fallback for authenticated bots; cloud limit 50 MiB.

Only sends to the configured destination/control through normal Telegram API.
No token URLs or remote exception bodies are logged.
"""
from __future__ import annotations
import asyncio
import http.client
import json
import re
import uuid
from urllib.parse import urlencode
from .archive import sha256_file
from .destination_inventory import verified_manifest_keys
from .publisher_v2 import PublishHeld, NoSendRetry
from .telegram_publish_transport_v2 import TelegramPublisherTransport
from .filename_inventory_v2 import file_key, publication_filename

class FloodWaitError(RuntimeError):
    def __init__(self,seconds):
        self.seconds=max(1,int(seconds))
        super().__init__("Telegram rate limit")

class BotAPI:
    def __init__(self,token):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+",token):
            raise ValueError("Invalid bot token")
        self.token=token
    def _result(self,response):
        try:
            body=json.loads(response.read(16*1024**2))
        except Exception:
            raise PublishHeld("Malformed Bot API reply") from None
        if response.status==429 or body.get("error_code")==429:
            raise FloodWaitError(body.get("parameters",{}).get("retry_after",60))
        if not body.get("ok"):
            raise PublishHeld("Bot API request rejected")
        return body["result"]
    def call(self,method,**params):
        if method not in ("getUpdates","sendMessage","answerCallbackQuery"):
            raise ValueError("Unsupported Bot API method")
        conn=http.client.HTTPSConnection("api.telegram.org",timeout=60)
        try:
            conn.request("POST","/bot"+self.token+"/"+method,urlencode(params).encode(),{"Content-Type":"application/x-www-form-urlencoded"})
            return self._result(conn.getresponse())
        except (PublishHeld,FloodWaitError):
            raise
        except Exception:
            raise PublishHeld("Bot API connection failure") from None
        finally:
            conn.close()
    def document(self,chat,path,caption,filename):
        if not 0<path.stat().st_size<=50*1024**2:
            raise PublishHeld("File exceeds cloud Bot API limit")
        boundary="oumijia-"+uuid.uuid4().hex
        def form(name,value):
            return (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n").encode()
        # Use an ASCII-safe filename in the MIME header. Part identity is in caption.
        ascii_name=re.sub(r"[^A-Za-z0-9._-]","_",filename)
        head=form("chat_id",chat)+form("caption",caption)+(f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{ascii_name}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        tail=f"\r\n--{boundary}--\r\n".encode()
        conn=http.client.HTTPSConnection("api.telegram.org",timeout=300)
        try:
            conn.putrequest("POST","/bot"+self.token+"/sendDocument")
            conn.putheader("Content-Type","multipart/form-data; boundary="+boundary)
            conn.putheader("Content-Length",str(len(head)+path.stat().st_size+len(tail)))
            conn.endheaders()
            conn.send(head)
            with path.open("rb") as stream:
                while chunk:=stream.read(256*1024):
                    conn.send(chunk)
            conn.send(tail)
            return self._result(conn.getresponse())
        except (PublishHeld,FloodWaitError):
            raise
        except Exception:
            raise PublishHeld("Bot API upload connection failure") from None
        finally:
            conn.close()

class BotAPIPublisher(TelegramPublisherTransport):
    def __init__(self,api,reader,destination,pacer):
        super().__init__(None,None,reader,destination,pacer)
        self.api=api
    async def send_ack_prepared(self,destination,prepared,token):
        return await self.send_prepared(destination,prepared,token,return_ack=True)

    async def send_prepared(self,destination,prepared,token,*,return_ack=False):
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        await asyncio.to_thread(prepared.check)
        filename=prepared.filename
        if not re.fullmatch(r"[A-Za-z0-9._-]+",filename):
            raise PublishHeld("Filename requires MTProto")
        caption=prepared.caption(token)
        try:
            await self.pacer.wait(validate=prepared.check)
        except Exception as exc:
            if type(exc).__name__=="ScanCooldown":
                raise NoSendRetry(exc) from exc
            raise
        prepared.check_identity()
        sent=await asyncio.to_thread(self.api.document,destination,prepared.path,caption,filename)
        if sent.get("chat",{}).get("id")!=destination or sent.get("document",{}).get("file_size")!=prepared.size:
            raise PublishHeld("Upload acknowledgement mismatch")
        if return_ack:
            from .ack_commit_v24 import SendAck
            return SendAck(sent.get("chat",{}).get("id"),sent.get("message_id"),
                           sent.get("document",{}).get("file_name"),
                           sent.get("document",{}).get("file_size"),sent.get("caption"))
        return sent["message_id"]

    async def send(self,destination,path,token):
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        keys=await asyncio.to_thread(verified_manifest_keys,path)
        if len(keys)!=1:
            raise PublishHeld("Expected one Part")
        key=keys[0]
        sha=await asyncio.to_thread(sha256_file,path)
        filename=publication_filename(key,path)
        if not re.fullmatch(r"[A-Za-z0-9._-]+",filename):
            raise PublishHeld("Filename requires MTProto")
        caption=f"EPLAN EDZ\nPart: {key}\nFile: {filename}\nSHA-256: {sha}\nRequest: {token}"
        if len(caption)>1024:
            raise PublishHeld("Caption exceeds Telegram limit")
        try:
            await self.pacer.wait()
        except Exception as exc:
            if type(exc).__name__=="ScanCooldown":
                raise NoSendRetry(exc) from exc
            raise
        sent=await asyncio.to_thread(self.api.document,destination,path,caption,filename)
        if sent.get("chat",{}).get("id")!=destination or sent.get("document",{}).get("file_size")!=path.stat().st_size:
            raise PublishHeld("Upload acknowledgement mismatch")
        return sent["message_id"]

    async def send_original(self,destination,path,token):
        if destination!=self.dest:
            raise PublishHeld("Destination mismatch")
        filename=path.name
        file_key(filename)
        # Cloud Bot API fallback cannot silently rename a manufacturer's file.
        if not re.fullmatch(r"[A-Za-z0-9._-]+",filename):
            raise PublishHeld("Original filename requires MTProto")
        sha=await asyncio.to_thread(sha256_file,path)
        caption=f"EPLAN EDZ\nMode: original-edz\nFile: {filename}\nSHA-256: {sha}\nRequest: {token}"
        if len(caption)>1024:
            raise PublishHeld("Caption exceeds Telegram limit")
        try:
            await self.pacer.wait()
        except Exception as exc:
            if type(exc).__name__=="ScanCooldown":
                raise NoSendRetry(exc) from exc
            raise
        sent=await asyncio.to_thread(self.api.document,destination,path,caption,filename)
        if sent.get("chat",{}).get("id")!=destination or sent.get("document",{}).get("file_size")!=path.stat().st_size:
            raise PublishHeld("Upload acknowledgement mismatch")
        return sent["message_id"]
