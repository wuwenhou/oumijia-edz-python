import asyncio
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from edzbot.hash_proof_v6 import compare_ranges, HashUnavailable, verify_document
from edzbot.telegram_publish_transport_v2 import TelegramPublisherTransport
from edzbot.publisher_v2 import PublishHeld

class FloodPremiumWaitError(Exception):
    seconds=45

def entry(offset,data):
    return NS(offset=offset,limit=len(data),hash=hashlib.sha256(data).digest())

class HashProof(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"A.edz"
        self.data=b"abcdef"
        self.path.write_bytes(self.data)
        self.sha=hashlib.sha256(self.data).hexdigest()
        self.token="a"*32
        self.doc=NS(id=123,access_hash=456,file_reference=b"ref",size=6)
        self.msg=NS(id=100,chat_id=-2001,noforwards=False,document=self.doc,file=NS(name="A.edz"),
            raw_text=f"EPLAN EDZ\nPart: A\nFile: A.edz\nSHA-256: {self.sha}\nRequest: {self.token}")
        self.reader=NS(get_messages=AsyncMock(return_value=self.msg))
        self.gate=NS(check_cooldown=lambda:None)
        self.adapter=TelegramPublisherTransport(None,None,self.reader,-2001,self.gate,hash_proof=True)
        self.adapter.verify=AsyncMock(return_value="legacy")
    def tearDown(self): self.tmp.cleanup()
    def compare(self,fetch,expected=None):
        return asyncio.run(compare_ranges(fetch,self.path,6,expected or self.sha,lambda:None))
    def local(self):
        return asyncio.run(self.adapter.verify_local(-2001,100,self.path,self.sha,6,self.token))
    def test_complete_ranges(self):
        fetch=AsyncMock(side_effect=[[entry(0,b"abc")],[entry(3,b"def")]])
        self.compare(fetch)
        self.assertEqual([c.args[0] for c in fetch.call_args_list],[0,3])
    def test_repeated_prefix_and_progress(self):
        self.compare(AsyncMock(side_effect=[[entry(0,b"abc")],[entry(0,b"abc"),entry(3,b"def")]]))
    def test_gap_overlap_and_empty_rejected(self):
        for ranges in ([entry(1,b"bc")],[entry(0,b"abc"),entry(2,b"cdef")],[],[entry(0,b"abcdefg")]):
            with self.subTest(ranges=ranges),self.assertRaises(HashUnavailable):
                self.compare(AsyncMock(return_value=ranges))
    def test_no_progress_rejected(self):
        with self.assertRaises(HashUnavailable):
            self.compare(AsyncMock(return_value=[entry(0,b"abc")]))
    def test_hash_mismatch_rejected(self):
        with self.assertRaises(PublishHeld): self.compare(AsyncMock(return_value=[entry(0,b"xxxxxx")]))
    def test_full_local_sha_required(self):
        with self.assertRaises(PublishHeld): self.compare(AsyncMock(return_value=[entry(0,self.data)]),"0"*64)
    def test_flood_propagates(self):
        fetch=AsyncMock(side_effect=[[entry(0,b"abc")],FloodPremiumWaitError()])
        with self.assertRaises(FloodPremiumWaitError): self.compare(fetch)
        self.assertEqual(fetch.await_count,2)
    def test_real_request_type_and_location(self):
        async def wait(op): return await op
        client=AsyncMock(return_value=[entry(0,self.data)])
        reader=NS(client=client,_wait=wait)
        asyncio.run(verify_document(reader,self.doc,self.path,6,self.sha,lambda:None))
        request=client.call_args.args[0]
        self.assertEqual((request.location.id,request.location.access_hash,request.offset),(123,456,0))
    def test_receipt_without_download(self):
        with patch("edzbot.hash_proof_v6.verify_document",new=AsyncMock()):
            receipt=self.local()
        self.assertEqual((receipt.message_id,receipt.sha256,receipt.request_token),(100,self.sha,self.token))
        self.adapter.verify.assert_not_awaited()
    def test_missing_hash_fallback(self):
        with patch("edzbot.hash_proof_v6.verify_document",new=AsyncMock(side_effect=HashUnavailable())):
            self.assertEqual(self.local(),"legacy")
        self.adapter.verify.assert_awaited_once()
    def test_flood_and_corruption_no_fallback(self):
        for exc in (FloodPremiumWaitError(),PublishHeld("mismatch"),ConnectionError()):
            with patch("edzbot.hash_proof_v6.verify_document",new=AsyncMock(side_effect=exc)):
                with self.assertRaises(type(exc)): self.local()
        self.adapter.verify.assert_not_awaited()
    def test_wrong_token_rejected_before_rpc(self):
        self.msg.raw_text=self.msg.raw_text.replace(self.token,"b"*32)
        with patch("edzbot.hash_proof_v6.verify_document",new=AsyncMock()) as probe:
            with self.assertRaises(PublishHeld): self.local()
            probe.assert_not_awaited()
    def test_remote_change_rejected(self):
        changed=NS(**vars(self.msg))
        changed.document=NS(id=999,size=6)
        self.reader.get_messages.side_effect=[self.msg,changed]
        with patch("edzbot.hash_proof_v6.verify_document",new=AsyncMock()):
            with self.assertRaises(PublishHeld): self.local()
        self.adapter.verify.assert_not_awaited()
    def test_disabled_uses_legacy(self):
        self.adapter.hash_proof=False
        self.assertEqual(self.local(),"legacy")
    def test_protected_rejected(self):
        self.msg.noforwards=True
        with patch("edzbot.hash_proof_v6.verify_document",new=AsyncMock()) as probe:
            with self.assertRaises(PublishHeld): self.local()
            probe.assert_not_awaited()

    def test_hybrid_verified_prefix_and_exact_tail(self):
        prefix=b"a"*(128*1024)
        tail=b"b"*3987
        data=prefix+tail
        self.path.write_bytes(data)
        fetch=AsyncMock(side_effect=[[entry(0,prefix)],[]])
        offsets=[]
        async def suffix(offset):
            offsets.append(offset)
            yield tail[:1000]
            yield tail[1000:]
        asyncio.run(compare_ranges(fetch,self.path,len(data),hashlib.sha256(data).hexdigest(),lambda:None,tail=suffix))
        self.assertEqual(offsets,[len(prefix)])
        self.assertEqual(fetch.await_count,2)

    def test_hybrid_short_tail_mismatch_truncation_overrun(self):
        for chunks in ((b"xxx",),(b"de",),(b"defg",),(b"def",b"x")):
            async def suffix(offset):
                self.assertEqual(offset,3)
                for chunk in chunks:
                    yield chunk
            with self.subTest(chunks=chunks),self.assertRaises(PublishHeld):
                asyncio.run(compare_ranges(AsyncMock(side_effect=[[entry(0,b"abc")],[]]),self.path,6,self.sha,lambda:None,tail=suffix))

    def test_hybrid_flood_does_not_fetch_tail_or_retry(self):
        calls=[]
        async def suffix(offset):
            calls.append(offset)
            yield b"def"
        fetch=AsyncMock(side_effect=[[entry(0,b"abc")],FloodPremiumWaitError()])
        with self.assertRaises(FloodPremiumWaitError):
            asyncio.run(compare_ranges(fetch,self.path,6,self.sha,lambda:None,tail=suffix))
        self.assertEqual(calls,[])
        async def limited(offset):
            calls.append(offset)
            yield b"d"
            raise FloodPremiumWaitError()
        with self.assertRaises(FloodPremiumWaitError):
            asyncio.run(compare_ranges(AsyncMock(side_effect=[[entry(0,b"abc")],[]]),self.path,6,self.sha,lambda:None,tail=limited))
        self.assertEqual(calls,[3])

    def test_hybrid_no_prefix_or_large_missing_range_no_tail(self):
        calls=[]
        async def suffix(offset):
            calls.append(offset)
            yield b"def"
        with self.assertRaises(HashUnavailable):
            asyncio.run(compare_ranges(AsyncMock(return_value=[]),self.path,6,self.sha,lambda:None,tail=suffix))
        data=b"a"+b"b"*(1024*1024+1)
        self.path.write_bytes(data)
        with self.assertRaises(HashUnavailable):
            asyncio.run(compare_ranges(AsyncMock(side_effect=[[entry(0,b"a")],[]]),self.path,len(data),hashlib.sha256(data).hexdigest(),lambda:None,tail=suffix))
        self.assertEqual(calls,[])

    def test_hybrid_transport_actual_offset_and_remote_identity(self):
        async def wait(op): return await op
        self.reader._wait=wait
        self.reader.client=AsyncMock(side_effect=[[entry(0,b"abc")],[]])
        offsets=[]
        async def chunks(dest,mid,doc,offset):
            offsets.append((dest,mid,doc,offset))
            yield b"def"
        self.reader.chunks=chunks
        receipt=self.local()
        self.assertEqual(offsets,[(-2001,100,123,3)])
        self.assertEqual(receipt.sha256,self.sha)
        self.adapter.verify.assert_not_awaited()
        self.assertEqual(self.reader.get_messages.await_count,2)

    def test_hybrid_transport_tail_flood_never_full_download(self):
        async def wait(op): return await op
        self.reader._wait=wait
        self.reader.client=AsyncMock(side_effect=[[entry(0,b"abc")],[]])
        async def chunks(dest,mid,doc,offset):
            yield b"d"
            raise FloodPremiumWaitError()
        self.reader.chunks=chunks
        with self.assertRaises(FloodPremiumWaitError): self.local()
        self.adapter.verify.assert_not_awaited()
