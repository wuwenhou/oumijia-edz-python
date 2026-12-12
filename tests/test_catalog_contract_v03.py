"""SQLite prototype regression tests for the D1 catalog schema candidate v0.3.

These are SQLite-level logic/syntax tests only. They are NOT Cloudflare D1
evidence: D1-specific behavior (partial indexes, CHECK, composite FKs, view
plans, batch semantics) remains BLOCKED until a disposable D1 database is
explicitly authorized by the owner.
"""
import pathlib
import sqlite3
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SQL_PATH = ROOT / "docs" / "proposals" / "d1-r2-v0.3" / "d1" / "0002_catalog_schema_v0.3.sql"
DTO_PATH = ROOT / "docs" / "proposals" / "d1-r2-v0.3" / "API_DTO_CONTRACT_v0.3.md"

SHA = "a" * 64
SHA2 = "b" * 64


def version_tuple(text):
    """Canonical client version: MAJOR.MINOR.PATCH.BUILD, compared numerically."""
    parts = [int(x) for x in text.split(".")]
    if len(parts) != 4:
        raise ValueError("expected four numeric parts")
    return tuple(parts)


class Base(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SQL_PATH.read_text(encoding="utf-8"))

    def tearDown(self):
        self.db.close()

    def q(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    def searchable(self, version="v1"):
        return self.q("SELECT version_id FROM v_catalog_searchable WHERE version_id=?", (version,))

    def base(self, *, part="SIE.1", sha=SHA, size=1000):
        db = self.db
        db.execute("INSERT INTO manufacturers VALUES('m1','Siemens','siemens','2026-01-01')")
        db.execute("INSERT INTO products(product_id,eplan_part_key,manufacturer_id,created_at,updated_at) VALUES('p1',?,'m1','2026-01-01','2026-01-01')", (part,))
        db.execute("INSERT INTO catalog_artifacts VALUES('a1','EDZ','x.edz','@edz-file:x.edz','ACTIVE','2026-01-01','2026-01-01')")
        db.execute("""INSERT INTO catalog_publications(publication_id,catalog_artifact_id,destination_id,destination_message_id,
            publication_state,published_at,published_at_source,created_at,updated_at)
            VALUES('pub1','a1',-100,500,'RECORDED','2026-01-01T00:00:00Z','ACK_V24_ACK_AT','2026-01-01','2026-01-01')""")
        db.execute("INSERT INTO artifact_product_links VALUES('a1','p1','PRIMARY',NULL)")
        db.execute("""INSERT INTO blob_objects(blob_id,sha256,size_bytes,object_key,object_state,
            verified_sha256,verified_size_bytes,verified_at,created_at,updated_at)
            VALUES('b1',?,?,'edz/sha256/aa/x.edz','AVAILABLE',?,?,'2026-01-01','2026-01-01','2026-01-01')""", (sha, size, sha, size))
        db.execute("""INSERT INTO artifact_versions(version_id,catalog_artifact_id,blob_id,sha256,size_bytes,version_state,created_at)
            VALUES('v1','a1','b1',?,?,'ACTIVE','2026-01-01')""", (sha, size))
        self.add_ack()
        self.add_origin()

    def add_ack(self, evidence="e1", *, msg=500, part="SIE.1", sha=SHA, size=1000, state="VERIFIED",
                ack_msg=None, ack_part=None, ack_sha=None, ack_size=None):
        self.db.execute("""INSERT INTO publication_evidence(evidence_id,version_id,publication_id,evidence_kind,
            evidence_state,observed_destination_id,observed_message_id,observed_part_key,verified_sha256,
            verified_size_bytes,source_ref,verified_at,created_at)
            VALUES(?, 'v1','pub1','ACK_V24',?,-100,?,?,?,?,'publish_ack_v24:t1','2026-01-01','2026-01-01')""",
            (evidence, state, msg, part, sha, size))
        self.db.execute("""INSERT INTO evidence_ack_v24 VALUES(?,?,?,?,?,?,?,?,?,?, '2026-01-01')""",
            (evidence, "t" + evidence, -100, ack_msg if ack_msg is not None else msg,
             "o1", ack_part if ack_part is not None else part,
             "@edz-file:x.edz", ack_sha if ack_sha is not None else sha,
             ack_size if ack_size is not None else size, "x.edz"))

    def add_legacy(self, evidence="e2", *, sha=SHA, size=1000, msg=500, part="SIE.1", state="VERIFIED",
                   ev_sha=None, ev_size=None):
        self.db.execute("""INSERT INTO publication_evidence(evidence_id,version_id,publication_id,evidence_kind,
            evidence_state,observed_destination_id,observed_message_id,observed_part_key,verified_sha256,
            verified_size_bytes,source_ref,verified_at,created_at)
            VALUES(?, 'v1','pub1','LEGACY_UPLOAD_PROOF',?,-100,?,?,?,?,'upload_proofs:-100:500:SIE.1','2026-01-01','2026-01-01')""",
            (evidence, state, msg, part, ev_sha if ev_sha is not None else sha, ev_size if ev_size is not None else size))
        self.db.execute("INSERT INTO evidence_legacy_upload VALUES(?,-100,?,?,?,?, '2026-01-01')",
                        (evidence, msg, part, sha, size))

    def add_origin(self, evidence="s1", *, version="v1", sha=SHA, generated=0, kind="PROVEN_V2_EQUIVALENT",
                   ov_sha=None, result="PASS", at="2026-01-01"):
        self.db.execute("""INSERT INTO source_origin_evidence VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (evidence, version, sha, generated, kind, ov_sha, result, "ref", "performer", at))

    def add_second(self):
        """Second artifact/version for isolation tests (same product)."""
        db = self.db
        db.execute("INSERT INTO catalog_artifacts VALUES('a2','EDZ','y.edz','@edz-file:y.edz','ACTIVE','2026-01-01','2026-01-01')")
        db.execute("""INSERT INTO catalog_publications(publication_id,catalog_artifact_id,destination_id,destination_message_id,
            publication_state,created_at,updated_at) VALUES('pub2','a2',-100,501,'RECORDED','2026-01-01','2026-01-01')""")
        db.execute("INSERT INTO artifact_product_links VALUES('a2','p1','PRIMARY',NULL)")
        db.execute("""INSERT INTO blob_objects(blob_id,sha256,size_bytes,object_key,object_state,
            verified_sha256,verified_size_bytes,verified_at,created_at,updated_at)
            VALUES('b2',?,2000,'edz/sha256/bb/y.edz','AVAILABLE',?,2000,'2026-01-01','2026-01-01','2026-01-01')""", (SHA2, SHA2))
        db.execute("""INSERT INTO artifact_versions(version_id,catalog_artifact_id,blob_id,sha256,size_bytes,version_state,created_at)
            VALUES('v2','a2','b2',?,2000,'ACTIVE','2026-01-01')""", (SHA2,))
        db.execute("""INSERT INTO publication_evidence(evidence_id,version_id,publication_id,evidence_kind,
            evidence_state,observed_destination_id,observed_message_id,observed_part_key,verified_sha256,
            verified_size_bytes,source_ref,verified_at,created_at)
            VALUES('e3','v2','pub2','ACK_V24','VERIFIED',-100,501,'SIE.1',?,2000,'publish_ack_v24:t3','2026-01-01','2026-01-01')""", (SHA2,))
        db.execute("INSERT INTO evidence_ack_v24 VALUES('e3','t3',-100,501,'o3','SIE.1','@edz-file:y.edz',?,2000,'y.edz','2026-01-01')", (SHA2,))
        db.execute("""INSERT INTO source_origin_evidence VALUES('s2','v2',?,0,'PROVEN_V2_EQUIVALENT',NULL,'FAIL','ref','performer','2026-01-01')""", (SHA2,))


class Evidence(Base):
    def test_T01_evidence_identity_mismatch_blocks(self):
        self.base()
        self.assertEqual(len(self.searchable()), 1)
        self.db.execute("UPDATE evidence_ack_v24 SET ack_message_id=501 WHERE evidence_id='e1'")
        self.assertEqual(self.searchable(), [])

    def test_T02a_ack_and_legacy_agree(self):
        self.base()
        self.add_legacy()
        self.assertEqual(len(self.searchable()), 1)
        row = self.q("SELECT valid_kind_count, valid_sha_count, valid_size_count, has_bad FROM v_publication_proof_status WHERE version_id='v1'")[0]
        self.assertGreaterEqual(row[0], 2)
        self.assertEqual(row[1], 1)
        self.assertEqual(row[2], 1)

    def test_T02b_ack_and_legacy_disagree(self):
        self.base()
        self.add_legacy(sha=SHA2, ev_sha=SHA)
        self.assertEqual(self.searchable(), [])

    def test_T03_wrong_branch_size_blocks(self):
        self.base()
        self.db.execute("UPDATE evidence_ack_v24 SET ack_size_bytes=999 WHERE evidence_id='e1'")
        self.assertEqual(self.searchable(), [])

    def test_T13_evidence_size_fk(self):
        self.base()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO publication_evidence(evidence_id,version_id,publication_id,evidence_kind,
                evidence_state,observed_destination_id,observed_message_id,observed_part_key,verified_sha256,
                verified_size_bytes,source_ref,created_at)
                VALUES('e9','v1','pub1','ACK_V24','UNVERIFIED',-100,500,'SIE.1',?,999,'ref','2026-01-01')""", (SHA,))


class SourceOriginal(Base):
    def test_T04_source_original_needs_origin_provenance(self):
        self.base()
        self.add_second()
        self.assertEqual(self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v2'")[0][0], "GENERATED_UNVERIFIED")
        # A generic PASS validation row must not grant SOURCE_ORIGINAL.
        self.db.execute("""INSERT INTO validation_evidence VALUES('val1','v2',?,'STRUCTURAL','PASS','RUNTIME_STRUCTURAL',
            'edzsplit','1','env','ref','runner',NULL,'2026-01-01')""", (SHA2,))
        level = self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v2'")[0][0]
        self.assertNotEqual(level, "SOURCE_ORIGINAL")
        # With a matching output-validation provenance it becomes assignable.
        self.add_origin(evidence="s3", version="v2", sha=SHA2, kind="OUTPUT_VALIDATION", ov_sha=SHA2)
        self.assertEqual(self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v2'")[0][0], "SOURCE_ORIGINAL")


class Quarantine(Base):
    def _block(self, entity_type, entity_id):
        self.db.execute("INSERT INTO catalog_quarantine(quarantine_id,entity_type,entity_id,reason_code,created_at) VALUES(?,?,?,'ACTUAL_HASH_MISMATCH','2026-01-01')",
                        ("q-" + entity_type, entity_type, entity_id))
        self.assertEqual(self.searchable(), [], entity_type)
        self.db.execute("DELETE FROM catalog_quarantine WHERE quarantine_id=?", ("q-" + entity_type,))
        self.assertEqual(len(self.searchable()), 1, entity_type)

    def test_T05_quarantine_all_six_entity_types(self):
        self.base()
        for entity_type, entity_id in (("artifact", "a1"), ("publication", "pub1"), ("version", "v1"),
                                       ("evidence", "e1"), ("product", "p1"), ("metadata", "a1")):
            with self.subTest(entity_type=entity_type):
                self._block(entity_type, entity_id)


class Selection(Base):
    def test_T06_wrong_product_selection(self):
        self.base()
        self.db.execute("INSERT INTO products(product_id,eplan_part_key,created_at,updated_at) VALUES('p2','SIE.2','2026-01-01','2026-01-01')")
        self.db.execute("INSERT INTO product_current_selection VALUES('p2','v1','SELECTED',1,NULL,'2026-01-01')")
        self.db.execute("INSERT INTO product_current_selection VALUES('p1','v1','SELECTED',1,NULL,'2026-01-01')")
        p2 = self.q("SELECT selection_state, selected_version_id FROM v_product_current_selection WHERE product_id='p2'")[0]
        p1 = self.q("SELECT selection_state, selected_version_id FROM v_product_current_selection WHERE product_id='p1'")[0]
        self.assertEqual(tuple(p2), ("REVIEW_REQUIRED", None))
        self.assertEqual(tuple(p1), ("SELECTED", "v1"))

    def test_T07_selection_to_quarantined_version(self):
        self.base()
        self.db.execute("INSERT INTO product_current_selection VALUES('p1','v1','SELECTED',1,NULL,'2026-01-01')")
        self.db.execute("INSERT INTO catalog_quarantine(quarantine_id,entity_type,entity_id,reason_code,created_at) VALUES('qv','version','v1','PUBLICATION_EVIDENCE_CONFLICT','2026-01-01')")
        row = self.q("SELECT selection_state, selected_version_id FROM v_product_current_selection WHERE product_id='p1'")[0]
        self.assertEqual(tuple(row), ("REVIEW_REQUIRED", None))

    def test_T15_operator_timestamp_not_auto_trusted(self):
        self.base()
        self.assertEqual(len(self.q("SELECT version_id FROM v_selection_candidates")), 1)
        self.db.execute("""UPDATE catalog_publications SET published_at_source='OPERATOR_RECORDED_APPROVED',
            published_at_approved_by='op', published_at_approved_at='2026-01-02' WHERE publication_id='pub1'""")
        self.assertEqual(self.q("SELECT version_id FROM v_selection_candidates"), [])


class Validation(Base):
    def test_T08_pass_then_fail_supersedes(self):
        self.base()
        self.add_second()
        self.db.execute("""INSERT INTO validation_evidence VALUES('val-pass','v2',?,'STRUCTURAL','PASS','RUNTIME_STRUCTURAL',
            'edzsplit','1','env','ref','runner',NULL,'2026-01-01')""", (SHA2,))
        self.db.execute("""INSERT INTO validation_evidence VALUES('val-fail','v2',?,'STRUCTURAL','FAIL','RUNTIME_STRUCTURAL',
            'edzsplit','1','env','ref','runner',NULL,'2026-01-02')""", (SHA2,))
        self.assertEqual(self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v2'")[0][0], "GENERATED_UNVERIFIED")
        # History is retained, both rows exist.
        self.assertEqual(self.q("SELECT count(*) FROM validation_evidence WHERE version_id='v2'")[0][0], 2)

    def test_T09_label_policy_versions(self):
        self.base()
        self.add_second()
        self.db.execute("""INSERT INTO validation_evidence VALUES('val-pass','v2',?,'STRUCTURAL','PASS','RUNTIME_STRUCTURAL',
            'edzsplit','1','env','ref','runner',NULL,'2026-01-01')""", (SHA2,))
        self.db.execute("""INSERT INTO validation_label_policy VALUES('pol1','STRUCTURAL_ONLY','Package structure checked',1,'op','2026-01-01',1,NULL)""")
        self.assertEqual(self.q("SELECT validation_level FROM v_validation_visible WHERE version_id='v2'")[0][0], "STRUCTURAL_ONLY")
        self.db.execute("""INSERT INTO validation_label_policy VALUES('pol2','STRUCTURAL_ONLY','Package structure checked (v2)',2,'op','2026-02-01',0,NULL)""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO validation_label_policy VALUES('pol3','STRUCTURAL_ONLY','dup active',3,'op','2026-03-01',1,NULL)""")
        self.db.execute("UPDATE validation_label_policy SET active=0, retired_at='2026-02-01' WHERE policy_id='pol1'")
        self.db.execute("UPDATE validation_label_policy SET active=1 WHERE policy_id='pol2'")
        self.assertEqual(self.q("SELECT count(*) FROM validation_label_policy WHERE validation_level='STRUCTURAL_ONLY'")[0][0], 2)

    def test_T16_writer_roles(self):
        self.base()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO validation_evidence VALUES('bad1','v1',?,'STRUCTURAL','PASS','AUTHORIZED_OPERATOR',
                'edzsplit','1','env','ref','op',NULL,'2026-01-01')""", (SHA,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO validation_evidence VALUES('bad2','v1',?,'EPLAN_IMPORT','PASS','RUNTIME_STRUCTURAL',
                'EPLAN','2026','env','ref','runner',NULL,'2026-01-01')""", (SHA,))
        self.db.execute("""INSERT INTO eplan_supported_targets VALUES('t1','EPLAN 2026','b1','prod','ACTIVE','op','2026-01-01',NULL,NULL)""")
        self.db.execute("""INSERT INTO validation_evidence VALUES('ok1','v1',?,'EPLAN_IMPORT','PASS','AUTHORIZED_OPERATOR',
            'EPLAN','2026','env','ref','op','t1','2026-01-01')""", (SHA,))


class Sync(Base):
    def test_T11_client_version_format(self):
        self.assertGreater(version_tuple("0.10.0.0"), version_tuple("0.8.0.8"))
        self.assertEqual(version_tuple("0.8.0.8"), version_tuple("0.8.0.8"))
        with self.assertRaises(ValueError):
            version_tuple("0.8.0")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO catalog_snapshots VALUES('s-bad',3,'now',0,NULL,0,0,?,'1', 'READY')""", ("0" * 64,))
        self.db.execute("""INSERT INTO catalog_snapshots VALUES('s1',3,'now',0,NULL,0,0,?,'0.8.0.8','READY')""", ("0" * 64,))

    def test_T12_T14_delta_replay_and_membership(self):
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',1,'UPSERT','{}',3,'2026-01-01')"""
        self.db.execute(ins, ("ev1",))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(ins, ("ev1-replay",))
        self.db.execute(ins.replace("'a1',1", "'a1',2"), ("ev2",))
        seqs = [r[0] for r in self.q("SELECT event_seq FROM catalog_sync_events ORDER BY event_seq")]
        self.db.execute("""INSERT INTO catalog_snapshots VALUES('s1',3,'now',0,NULL,0,0,?,'0.8.0.8','READY')""", ("0" * 64,))
        self.db.execute("""INSERT INTO catalog_delta_batches VALUES('bat1','s1',?,?,3,'0.8.0.8',2,0,?,'2026-01-01')""", (seqs[0], seqs[1], "0" * 64))
        self.assertEqual(self.q("SELECT count(*) FROM v_delta_batch_events WHERE batch_id='bat1'")[0][0], 1)


class Docs(unittest.TestCase):
    def test_T10_snapshot_shard_privacy(self):
        text = DTO_PATH.read_text(encoding="utf-8")
        section = text.split("## 8. Snapshot manifest")[1].split("## 9.")[0]
        self.assertNotIn("object_key", section)
        self.assertIn("/shards/{shard_number}", section)
        self.assertIn('"minimum_client_version": "0.8.0.8"', section)

    def test_T17_download_sequence_precedence(self):
        text = DTO_PATH.read_text(encoding="utf-8")
        section = text.split("### 6.1 Create")[1].split("### 6.2")[0]
        for step in ("1. Reject unknown/invalid key", "2. Authenticate", "3. Unknown version",
                     "4. Eligibility/availability", "5. License Server reserve", "6. If the blob is",
                     "7. Otherwise reserve quota"):
            self.assertIn(step, section)


if __name__ == "__main__":
    unittest.main()
