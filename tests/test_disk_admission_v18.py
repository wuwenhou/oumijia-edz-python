"""Offline admission checks for RC18-03; no Telegram or production paths."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from edzbot.limits_v2 import GIB, storage_limits
from edzbot.disk_admission_v18 import snapshot, note_blocked, _LAST
from edzbot.state_v2 import StateV2
from edzbot.download_manager import DownloadManager
from edzbot.processor_v2 import Processor


class DiskAdmissionV18(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        self.db=StateV2(self.root/"state.sqlite3")
        self.addCleanup(self.db.close)
        self.db.add_source(-101)
        self.db.conn.execute("UPDATE runtime_control SET paused=0 WHERE id=1")
        self.incoming=self.root/"incoming"
        self.incoming.mkdir()
        self.free=27*GIB
        self.addCleanup(_LAST.clear)
        _LAST.clear()

    def test_default_and_explicit_limits(self):
        self.assertEqual(storage_limits({}),(20*GIB,8*GIB))
        self.assertEqual(storage_limits({"EDZ_V2_DISK_RESERVE_GIB":"15",
                                        "EDZ_V2_PROCESS_HEADROOM_GIB":"12"}),(15*GIB,12*GIB))

    def test_invalid_configuration_rejected(self):
        for name,value in [("EDZ_V2_DISK_RESERVE_GIB","14"),("EDZ_V2_DISK_RESERVE_GIB","129"),
                           ("EDZ_V2_DISK_RESERVE_GIB","NaN"),("EDZ_V2_DISK_RESERVE_GIB","15.5"),
                           ("EDZ_V2_PROCESS_HEADROOM_GIB","7"),("EDZ_V2_PROCESS_HEADROOM_GIB","65")]:
            with self.subTest(name=name,value=value), self.assertRaises(ValueError):
                storage_limits({name:value})

    def test_snapshot_matches_observed_budget(self):
        a=snapshot(self.db,self.free,reserve=20*GIB,headroom=8*GIB)
        self.assertEqual(a["download_available_bytes"],-GIB)
        self.assertEqual(a["processor_available_bytes"],7*GIB)
        self.assertTrue(a["download_budget_exhausted"])
        self.assertTrue(a["processor_budget_exhausted"])

    def test_download_refusal_and_explicit_lower_reserve(self):
        self.db.scan_batch(-101,[(1,"a.edz","edz",GIB)],1)
        m=DownloadManager(self.db,None,self.incoming,free_bytes=lambda:self.free,reserve_bytes=20*GIB)
        with patch("edzbot.download_manager.note_blocked") as note:
            self.assertIsNone(m.claim())
            note.assert_called_once_with("download",-GIB,GIB)
        self.assertEqual(self.db.conn.execute("SELECT state FROM jobs").fetchone()[0],"queued")
        m=DownloadManager(self.db,None,self.incoming,free_bytes=lambda:self.free,reserve_bytes=15*GIB)
        self.assertEqual(m.claim()["message_id"],1)
        a=snapshot(self.db,self.free,reserve=15*GIB,headroom=8*GIB)
        self.assertEqual(a["active_download_bytes"],GIB)
        self.assertEqual(a["download_available_bytes"],3*GIB)

    def test_processor_refuses_before_claim(self):
        self.db.scan_batch(-101,[(1,"a.edz","edz",GIB)],1)
        self.db.conn.execute("UPDATE jobs SET state='done' WHERE stage='download'")
        self.db.queue_process(-101,1)
        p=Processor(self.db,self.incoming,self.root/"work",free_bytes=lambda:self.free,
                    reserve_bytes=20*GIB,budget_bytes=8*GIB)
        with patch("edzbot.processor_v2.note_blocked") as note:
            self.assertIsNone(p.claim())
            note.assert_called_once_with("process",7*GIB,8*GIB)
        self.assertEqual(self.db.conn.execute("SELECT state FROM jobs WHERE stage='process'").fetchone()[0],"queued")
        self.free=29*GIB
        self.assertIsNotNone(p.claim())
        a=snapshot(self.db,self.free,reserve=20*GIB,headroom=8*GIB)
        self.assertEqual(a["active_process_bytes"],8*GIB)
        self.assertEqual(a["download_available_bytes"],GIB)

    def test_multipart_reservation_not_removed(self):
        self.db.scan_batch(-101,[(1,"a.7z.001","volume",2*GIB),
                                (2,"a.7z.002","volume",2*GIB)],2)
        self.db.conn.execute("INSERT INTO source_scan_status(chat_id,initial_complete) VALUES(-101,1)")
        self.free=40*GIB
        m=DownloadManager(self.db,None,self.incoming,free_bytes=lambda:self.free)
        m.plan_volumes(-101,"a.7z",2)
        self.assertIsNotNone(m.claim())
        a=snapshot(self.db,self.free,reserve=20*GIB,headroom=8*GIB)
        self.assertEqual(a["active_download_bytes"],2*GIB)
        self.assertEqual(a["group_reserved_bytes"],2*GIB)
        self.assertEqual(a["download_available_bytes"],8*GIB)

    def test_blocked_logs_rate_limited(self):
        with patch("edzbot.disk_admission_v18.time.monotonic",side_effect=[10,11,71]), patch("edzbot.disk_admission_v18._LOG.warning") as warn:
            for _ in range(3):
                note_blocked("download",0,1)
            self.assertEqual(warn.call_count,2)
