import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from edzbot import hash_proof_v6 as proof
from edzbot.publisher_v2 import PublishHeld, ProofSliceYield


class Checkpoint:
    saved = None

    def load(self):
        return self.saved

    def save(self, *args):
        self.saved = args

    def clear(self):
        self.saved = None


class Meter:
    def __init__(self, stream, counter):
        self.stream = stream
        self.counter = counter

    def __enter__(self):
        self.stream.__enter__()
        return self

    def __exit__(self, *args):
        return self.stream.__exit__(*args)

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def read(self, size):
        data = self.stream.read(size)
        self.counter[0] += len(data)
        return data


class HashContextV18(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'test.edz'
        self.data = bytes(range(24))
        self.path.write_bytes(self.data)
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.cp = Checkpoint()
        self.read = [0]
        self.offsets = []
        proof._LOCAL_CONTEXTS.clear()
        self.addCleanup(proof._LOCAL_CONTEXTS.clear)
        # Exercise cache logic with tiny fixtures; separate test checks the production threshold.
        minimum=patch.object(proof,'_MIN_CONTEXT_BYTES',0)
        minimum.start()
        self.addCleanup(minimum.stop)
        real_open = open
        self.patcher = patch.object(proof, 'open', lambda *a, **kw: Meter(real_open(*a, **kw), self.read), create=True)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    async def fetch(self, offset):
        self.offsets.append(offset)
        data = self.data[offset:offset+3]
        return [SimpleNamespace(offset=offset, limit=len(data), hash=hashlib.sha256(data).digest())]

    async def turn(self):
        await proof.compare_ranges(self.fetch,self.path,len(self.data),self.sha,lambda:None,
                                   checkpoint=self.cp,slice_budget=1)

    async def finish(self):
        for _ in range(8):
            try:
                await self.turn()
                return
            except ProofSliceYield:
                pass
        self.fail('proof did not complete')

    async def test_enabled_reads_twice_not_repeated_prefix(self):
        with patch.dict(os.environ, {'EDZ_HASH_CONTEXT_V18':'true'}):
            await self.finish()
        self.assertEqual(self.read[0],48)
        self.assertEqual(self.offsets,list(range(0,24,3)))
        self.assertIsNone(self.cp.load())

    async def test_disabled_legacy_reads(self):
        with patch.dict(os.environ, {'EDZ_HASH_CONTEXT_V18':'false'}):
            await self.finish()
        self.assertEqual(self.read[0],108)

    async def test_cache_loss_rebuilds_durable_prefix(self):
        with patch.dict(os.environ, {'EDZ_HASH_CONTEXT_V18':'true'}):
            with self.assertRaises(ProofSliceYield):
                await self.turn()
            proof._LOCAL_CONTEXTS.clear()
            with self.assertRaises(ProofSliceYield):
                await self.turn()
            self.assertEqual(self.read[0],9)
            await self.finish()
        self.assertEqual(self.offsets,list(range(0,24,3)))

    async def test_modified_local_prefix_rejected(self):
        with patch.dict(os.environ, {'EDZ_HASH_CONTEXT_V18':'true'}):
            with self.assertRaises(ProofSliceYield):
                await self.turn()
            self.path.write_bytes(b'X'+self.data[1:])
            with self.assertRaises(PublishHeld):
                await self.turn()
        self.assertIsNone(self.cp.load())

    async def test_final_sha_required_even_with_cache_hit(self):
        with patch.dict(os.environ, {'EDZ_HASH_CONTEXT_V18':'true'}), patch.object(proof,'fingerprint',return_value=(1,2,24,3,4)):
            with self.assertRaises(ProofSliceYield):
                await self.turn()
            self.path.write_bytes(b'X'+self.data[1:])
            with self.assertRaises(PublishHeld):
                await self.finish()
        self.assertIsNone(self.cp.load())

    async def test_cache_is_bounded(self):
        for i in range(100):
            proof._remember_context(i,hashlib.sha256(b'a'))
        self.assertEqual(len(proof._LOCAL_CONTEXTS),64)
        self.assertNotIn(0,proof._LOCAL_CONTEXTS)

    async def test_small_file_uses_legacy_even_when_enabled(self):
        with patch.dict(os.environ, {'EDZ_HASH_CONTEXT_V18':'true'}), patch.object(proof,'_MIN_CONTEXT_BYTES',32*1024**2):
            await self.finish()
        self.assertEqual(self.read[0],108)
        self.assertEqual(len(proof._LOCAL_CONTEXTS),0)
        self.assertEqual(self.offsets,list(range(0,24,3)))
        self.assertIsNone(self.cp.load())
