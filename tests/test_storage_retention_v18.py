"""Offline, report-only retention policy tests."""
import os
import tempfile
import unittest
from pathlib import Path

from edzbot.storage_retention_v18 import backup_report, image_report, IMAGE_REPO, RC17_TAG


class StorageRetentionV18(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.acceptance=self.root/"acceptance-backups"
        self.weekly=self.root/"data"/"backups"
        self.acceptance.mkdir()
        self.weekly.mkdir(parents=True)
        self.now=1800000000

    def file(self,directory,name,age):
        path=directory/name
        path.write_bytes(b"test")
        os.utime(path,(self.now-age*86400,self.now-age*86400))
        return path

    def rows(self):
        return {Path(r["path"]).name:r for r in backup_report(self.root,now=self.now)}

    def test_acceptance_keeps_latest_five_and_recent(self):
        files=[self.file(self.acceptance,f"before-production-202611{i+1:02d}T120000Z.sqlite3",20-i)
               for i in range(7)]
        rows=self.rows()
        self.assertEqual([p.name for p in files if rows[p.name]["decision"]=="review"],
                         [p.name for p in files[:2]])
        self.assertTrue(all(p.exists() for p in files))

    def test_weekly_keeps_latest_four_and_age_window(self):
        files=[self.file(self.weekly,f"2026-W{i+1:02d}.sqlite3",60-i)
               for i in range(6)]
        rows=self.rows()
        self.assertEqual(sum(rows[p.name]["decision"]=="review" for p in files),2)
        self.assertTrue(all(p.exists() for p in files))

    def test_never_select_recent_backups(self):
        for i in range(7):
            self.file(self.acceptance,f"before-production-20261201T12000{i}Z.sqlite3",1)
        self.assertTrue(all(r["decision"]=="keep" for r in self.rows().values()))

    def test_recovery_unknown_links_sidecars_and_live_database(self):
        for i in range(6):
            self.file(self.acceptance,f"before-production-20261201T12000{i}Z.sqlite3",30+i)
        special=self.file(self.acceptance,"before-rc17-recovery-20261207T135332Z.sqlite3",100)
        invalid=self.file(self.acceptance,"before-production-20269999T120000Z.sqlite3",100)
        side=self.file(self.acceptance,"before-production-20261101T120000Z.sqlite3",100)
        self.file(self.acceptance,side.name+"-wal",100)
        live=self.file(self.root/"data","state-v2.sqlite3",100)
        link=self.acceptance/"link.sqlite3"
        link.symlink_to(live)
        hard=self.acceptance/"before-production-20261001T120000Z.sqlite3"
        os.link(live,hard)
        rows=self.rows()
        for p in (special,invalid,side):
            self.assertEqual(rows[p.name]["decision"],"keep")
        for p in (live,link,hard):
            self.assertNotIn(p.name,rows)
            self.assertTrue(p.exists())

    def test_unsafe_directory_rejected(self):
        self.weekly.rmdir()
        self.weekly.symlink_to(self.acceptance,target_is_directory=True)
        with self.assertRaises(ValueError):
            backup_report(self.root,now=self.now)

    def test_images_protect_referenced_rollback_recent_and_other_tags(self):
        def image(i,tags):
            return dict(Id="sha256:"+f"{i:064x}",RepoTags=tags,
                        Created=f"2026-12-{i:02d}T00:00:00Z",Size=100)
        images=[image(i,[IMAGE_REPO+":"+f"{i:012x}"]) for i in range(1,9)]
        images[0]["RepoTags"].append(RC17_TAG)
        images[1]["RepoTags"].append("other:latest")
        rows={r["id"]:r for r in image_report(images,[images[2]["Id"]])}
        for i in (0,1,2,5,6,7):
            self.assertEqual(rows[images[i]["Id"]]["decision"],"keep")
        for i in (3,4):
            self.assertEqual(rows[images[i]["Id"]]["decision"],"review")

    def test_unknown_container_identity_fails_closed(self):
        with self.assertRaises(ValueError):
            image_report([],["shortid"])
