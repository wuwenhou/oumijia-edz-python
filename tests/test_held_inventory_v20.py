import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from edzbot.held_inventory_v20 import audit


class HeldInventoryV20(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name).resolve()
        self.case=self.base/"held"/"source_123_msg_539"
        self.case.mkdir(parents=True)
        for name in ("incoming","work"):
            (self.base/"data"/name).mkdir(parents=True)

    def pair(self,name,raw=b"abc",original=b"abc",listed=True,sha=None):
        sha=sha or hashlib.sha256(raw).hexdigest()
        rel=Path("work","1",sha,name)
        p=self.case/rel
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(raw)
        o=self.base/"data"/"work"/"1"/name
        o.parent.mkdir(parents=True,exist_ok=True)
        if original is not None:
            o.write_bytes(original)
        if listed:
            manifest=self.case/"manifest.json"
            m=json.loads(manifest.read_text()) if manifest.exists() else {"files":[]}
            m["files"].append({"path":rel.as_posix(),"sha256":sha,"bytes":len(raw)})
            manifest.write_text(json.dumps(m))
        return p,o

    def test_unlisted_historical_copy_is_inventoried(self):
        p,o=self.pair("old.edz",listed=False)
        self.pair("current.edz")
        d=audit(self.base,12)["total"]
        self.assertEqual(d["files"],2)
        self.assertEqual(d["verified_duplicate_files"],2)
        self.assertEqual(d["unlisted_allocated_bytes"],p.stat().st_blocks*512)
        self.assertTrue(p.exists() and o.exists())

    def test_missing_original_is_protected(self):
        p,_=self.pair("missing.edz",original=None)
        d=audit(self.base,100)["total"]
        self.assertEqual(d["missing_original_bytes"],p.stat().st_blocks*512)
        self.assertEqual(d.get("verified_duplicate_files",0),0)
        self.assertTrue(p.exists())

    def test_same_size_different_hash(self):
        p,_=self.pair("bad.edz",original=b"xyz")
        d=audit(self.base,6)["total"]
        self.assertEqual(d["hash_mismatch_files"],1)
        self.assertEqual(d.get("verified_duplicate_files",0),0)
        self.assertTrue(p.exists())

    def test_hash_budget_and_filter(self):
        self.pair("a.edz")
        self.pair("b.edz")
        d=audit(self.base,6,539)
        self.assertEqual(d["hash_read_bytes"],6)
        self.assertEqual(d["total"]["verified_duplicate_files"],1)
        self.assertEqual(d["total"]["hash_deferred_files"],1)
        self.assertEqual(audit(self.base,6,999)["hash_read_bytes"],0)
        self.assertEqual(audit(self.base)["hash_read_bytes"],0)

    def test_manifest_hash_must_match_both_files(self):
        self.pair("badsha.edz",sha="0"*64)
        d=audit(self.base,6)["total"]
        self.assertEqual(d["hash_mismatch_files"],1)

    def test_symlink_and_unknown_files_are_not_verified(self):
        p,o=self.pair("link.edz")
        p.unlink()
        p.symlink_to(o)
        (self.case/"unknown.bin").write_bytes(b"abc")
        d=audit(self.base,100)
        self.assertEqual(d["total"]["unknown_or_unsafe_files"],2)
        self.assertEqual(d["hash_read_bytes"],0)

    def test_manifest_stale_entry_reported(self):
        p,_=self.pair("gone.edz")
        p.unlink()
        self.assertEqual(audit(self.base)["total"]["manifest_entries_missing"],1)


    def test_only_case_excludes_other_case_metadata(self):
        self.pair("a.edz")
        other=self.base/"held"/"source_123_msg_12"
        other.mkdir()
        (other/"unrelated.bin").write_bytes(b"abc")
        d=audit(self.base,6,539,only_case=True)
        self.assertEqual(len(d["cases"]),1)
        self.assertEqual(d["scope"],"selected_case")
        self.assertEqual(d["total"]["verified_duplicate_files"],1)

    def test_file_limit_returns_partial_without_missing_claims(self):
        self.pair("a.edz")
        self.pair("b.edz")
        d=audit(self.base,0,539,only_case=True,max_files=1)
        self.assertFalse(d["scan_complete"])
        self.assertEqual(d["stop_reason"],"file_limit")
        self.assertEqual(d["files_visited"],1)
        self.assertNotIn("manifest_entries_missing",d["cases"][0])

    def test_time_limit_during_hash_is_not_verification(self):
        from unittest.mock import patch
        from edzbot import held_inventory_v20 as mod
        self.pair("a.edz")
        with patch.object(mod,"digest",side_effect=mod.ScanLimit("time_limit")):
            d=audit(self.base,6,539,only_case=True,max_seconds=30)
        self.assertFalse(d["scan_complete"])
        self.assertEqual(d["stop_reason"],"time_limit")
        self.assertEqual(d["total"].get("verified_duplicate_files",0),0)

    def test_interrupt_returns_partial(self):
        from unittest.mock import patch
        from edzbot import held_inventory_v20 as mod
        self.pair("a.edz")
        with patch.object(mod,"digest",side_effect=KeyboardInterrupt):
            d=audit(self.base,6,539,only_case=True)
        self.assertFalse(d["scan_complete"])
        self.assertEqual(d["stop_reason"],"interrupted")
        self.assertEqual(d["total"].get("verified_duplicate_files",0),0)
