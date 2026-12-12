"""SQLite prototype regression tests for the D1 catalog schema candidate v0.3.

These are SQLite-level logic/syntax tests only. They are NOT Cloudflare D1
evidence: D1-specific behavior (partial indexes, CHECK, composite FKs, views,
triggers, batch semantics) remains BLOCKED until a disposable D1 database is
explicitly authorized by the owner.
"""
import pathlib
import sqlite3
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SQL_PATH = ROOT / "docs" / "proposals" / "d1-r2-v0.3" / "d1" / "0002_catalog_schema_v0.3.sql"
DTO_PATH = ROOT / "docs" / "proposals" / "d1-r2-v0.3" / "API_DTO_CONTRACT_v0.3.md"

SHA = "a" * 64
SHA2 = "b" * 64
VER = "0.8.0.8"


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
        self.db.execute("INSERT INTO client_versions VALUES('0.8.0.8',0,8,0,8)")
        self.db.execute("INSERT INTO client_versions VALUES('2.0.0.0',2,0,0,0)")
        self.db.execute("INSERT INTO catalog_schema_cohorts VALUES(3,'cohort-3','0.8.0.8','2.0.0.0',1,1,'2026-01-01')")

    def register_version(self, version):
        parts = [int(x) for x in version.split(".")]
        self.db.execute("INSERT INTO client_versions VALUES(?,?,?,?,?)", (version, *parts))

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
                ack_msg=None, ack_part=None, ack_sha=None, ack_size=None,
                src_state="posted", src_stage="posted", src_origin="upload", src_output=None):
        am = ack_msg if ack_msg is not None else msg
        self.db.execute("""INSERT INTO publication_evidence(evidence_id,version_id,publication_id,evidence_kind,
            evidence_state,observed_destination_id,observed_message_id,observed_part_key,verified_sha256,
            verified_size_bytes,source_ref,verified_at,created_at)
            VALUES(?, 'v1','pub1','ACK_V24',?,-100,?,?,?,?,'publish_ack_v24:t1','2026-01-01','2026-01-01')""",
            (evidence, state, msg, part, sha, size))
        self.db.execute("""INSERT INTO evidence_ack_v24 VALUES(?,?,?,?,?,?,?,?,?,?,'2026-01-01',?,?,?,?,?,'rc27.ack-publish-attempt-receipt-output.v1')""",
            (evidence, "t" + evidence, -100, am, "o1", ack_part if ack_part is not None else part,
             "@edz-file:x.edz", ack_sha if ack_sha is not None else sha,
             ack_size if ack_size is not None else size, "x.edz",
             src_state, src_stage, am, src_origin, src_output if src_output is not None else "o1"))

    def add_legacy(self, evidence="e2", *, sha=SHA, size=1000, msg=500, part="SIE.1", state="VERIFIED",
                   ev_sha=None, ev_size=None, src_state="posted", src_stage="posted", src_origin="upload",
                   src_candidate=None, src_output="o1", src_publish_output="o1", src_part=None,
                   src_sha=None, src_size=None):
        self.db.execute("""INSERT INTO publication_evidence(evidence_id,version_id,publication_id,evidence_kind,
            evidence_state,observed_destination_id,observed_message_id,observed_part_key,verified_sha256,
            verified_size_bytes,source_ref,verified_at,created_at)
            VALUES(?, 'v1','pub1','LEGACY_UPLOAD_PROOF',?,-100,?,?,?,?,'upload_proofs:-100:500:SIE.1','2026-01-01','2026-01-01')""",
            (evidence, state, msg, part, ev_sha if ev_sha is not None else sha, ev_size if ev_size is not None else size))
        self.db.execute("""INSERT INTO evidence_legacy_upload VALUES(?,-100,?,?,?,?,'2026-01-01',?,?,?,?,?,?,?,?,?,'rc27.receipt-publish-attempt-output-proof.v1')""",
                        (evidence, msg, part, sha, size,
                         src_state, src_stage, src_candidate if src_candidate is not None else msg, src_origin,
                         src_output, src_publish_output, src_part if src_part is not None else part,
                         src_sha if src_sha is not None else sha, src_size if src_size is not None else size))

    def add_origin(self, evidence="s1", *, version="v1", sha=SHA, generated=0, kind="PROVEN_V2_EQUIVALENT",
                   ov_sha=None, result="PASS", at="2026-01-01"):
        self.db.execute("""INSERT INTO source_origin_evidence VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (evidence, version, sha, generated, kind, ov_sha, result, "ref", "performer", at))

    def add_validation(self, evidence="val1", *, version="v1", sha=SHA, vtype="STRUCTURAL", result="PASS",
                       role="RUNTIME_STRUCTURAL", env="env", ref="ref", target=None, eplan_ver=None,
                       eplan_build=None, at="2026-01-01"):
        self.db.execute("""INSERT INTO validation_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (evidence, version, sha, vtype, result, role, "tool", "1", env, ref, "runner",
                         target, eplan_ver, eplan_build, at))

    def snapshot(self, sid, *, watermark=0, minver=VER, state="READY", generated_at=None, schema=3):
        """Default fixture flow: INSERT BUILDING, then UPDATE to the requested state."""
        ts = generated_at or ("2026-01-01 " + sid)
        self.db.execute("INSERT INTO catalog_snapshots VALUES(?,?,?,0,NULL,?,0,?,?,'BUILDING')",
                        (sid, schema, ts, watermark, "0" * 64, minver))
        if state and state != "BUILDING":
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state=? WHERE snapshot_id=?", (state, sid))

    def add_second(self):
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
        db.execute("""INSERT INTO evidence_ack_v24 VALUES('e3','t3',-100,501,'o3','SIE.1','@edz-file:y.edz',?,2000,'y.edz',
            '2026-01-01','posted','posted',501,'upload','o3','rc27.ack-publish-attempt-receipt-output.v1')""", (SHA2,))
        db.execute("""INSERT INTO source_origin_evidence VALUES('s2','v2',?,0,'PROVEN_V2_EQUIVALENT',NULL,'FAIL','ref','performer','2026-01-01')""", (SHA2,))


class Evidence(Base):
    def test_T01_evidence_mirror_identity_mismatch_blocks(self):
        self.base()
        self.assertEqual(len(self.searchable()), 1)
        # A second ACK evidence whose mirror message differs from the observed tuple.
        self.add_ack(evidence="e2", ack_msg=501)
        self.assertEqual(self.searchable(), [])

    def test_T02a_ack_and_legacy_agree(self):
        self.base()
        self.add_legacy()
        self.assertEqual(len(self.searchable()), 1)
        row = self.q("SELECT valid_kind_count, valid_sha_count, valid_size_count, has_bad FROM v_publication_proof_status WHERE version_id='v1'")[0]
        self.assertGreaterEqual(row[0], 2)
        self.assertEqual(row[1], 1)
        self.assertEqual(row[2], 1)
        self.assertEqual(row[3], 0)

    def test_T02b_ack_and_legacy_disagree(self):
        self.base()
        self.add_legacy(sha=SHA2, ev_sha=SHA)
        self.assertEqual(self.searchable(), [])

    def test_T03_wrong_branch_size_blocks(self):
        self.base()
        self.add_ack(evidence="e2", ack_size=999)
        self.assertEqual(self.searchable(), [])

    def test_T13_evidence_size_fk(self):
        self.base()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO publication_evidence(evidence_id,version_id,publication_id,evidence_kind,
                evidence_state,observed_destination_id,observed_message_id,observed_part_key,verified_sha256,
                verified_size_bytes,source_ref,created_at)
                VALUES('e9','v1','pub1','ACK_V24','UNVERIFIED',-100,500,'SIE.1',?,999,'ref','2026-01-01')""", (SHA,))

    def test_T19_wrong_kind_mirror_rejected(self):
        self.base()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO evidence_legacy_upload VALUES('e1',-100,500,'SIE.1',?,1000,'2026-01-01','posted','posted',500,'upload','o1','o1','SIE.1',?,1000,'rc27.receipt-publish-attempt-output-proof.v1')""", (SHA, SHA))

    def test_T20_missing_mirror_invalid(self):
        self.base()
        self.db.execute("""INSERT INTO publication_evidence(evidence_id,version_id,publication_id,evidence_kind,
            evidence_state,observed_destination_id,observed_message_id,observed_part_key,verified_sha256,
            verified_size_bytes,source_ref,verified_at,created_at)
            VALUES('e4','v1','pub1','ACK_V24','VERIFIED',-100,500,'SIE.1',?,1000,'ref','2026-01-01','2026-01-01')""", (SHA,))
        self.assertEqual(self.searchable(), [])

    def test_T21_dual_mirror_rejected(self):
        self.base()
        self.add_legacy()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO evidence_ack_v24 VALUES('e2','t2',-100,500,'o2','SIE.1','@edz-file:x.edz',?,1000,'x.edz',
                '2026-01-01','posted','posted',500,'upload','o2','rc27.ack-publish-attempt-receipt-output.v1')""", (SHA,))

    def test_T22_rc27_source_predicates(self):
        self.base()
        for i, kwargs in enumerate(({"src_state": "claimed"}, {"src_stage": "sending"},
                                    {"src_origin": "inventory"}, {"src_output": "o9"})):
            with self.subTest(branch="ack", **kwargs), self.assertRaises(sqlite3.IntegrityError):
                self.add_ack(evidence=f"e5{i}", **kwargs)
        legacy = ({"src_state": "claimed"}, {"src_stage": "sending"}, {"src_origin": "inventory"},
                  {"src_candidate": 999}, {"src_output": "o9"}, {"src_publish_output": "o9"},
                  {"src_part": "SIE.9"}, {"src_sha": SHA2}, {"src_size": 999}, {"src_output": None})
        for i, kwargs in enumerate(legacy):
            with self.subTest(branch="legacy", **kwargs), self.assertRaises(sqlite3.IntegrityError):
                self.add_legacy(evidence=f"e6{i}", **kwargs)

    def test_T28_legacy_output_linkage(self):
        self.base()
        # A matching legacy branch remains fully valid after the added join fields.
        self.add_legacy(evidence="legacy-ok")
        self.assertEqual(len(self.searchable()), 1)
        row = self.q("""SELECT source_output_id, source_publish_output_id, source_output_part_key,
            source_output_sha256, source_output_size FROM evidence_legacy_upload WHERE evidence_id='legacy-ok'""")[0]
        self.assertEqual(tuple(row), ("o1", "o1", "SIE.1", SHA, 1000))


class SourceOriginal(Base):
    def test_T04_source_original_needs_origin_provenance(self):
        self.base()
        self.add_second()
        self.assertEqual(self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v2'")[0][0], "GENERATED_UNVERIFIED")
        self.add_validation("val1", version="v2", sha=SHA2)
        self.assertNotEqual(self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v2'")[0][0], "SOURCE_ORIGINAL")
        self.add_origin(evidence="s3", version="v2", sha=SHA2, kind="OUTPUT_VALIDATION", ov_sha=SHA2)
        self.assertEqual(self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v2'")[0][0], "SOURCE_ORIGINAL")


class Quarantine(Base):
    def _block(self, entity_type, entity_id):
        self.db.execute("INSERT INTO catalog_quarantine(quarantine_id,entity_type,entity_id,reason_code,created_at) VALUES(?,?,?,'ACTUAL_HASH_MISMATCH','2026-01-01')",
                        ("q-" + entity_type + entity_id, entity_type, entity_id))
        self.assertEqual(self.searchable(), [], entity_type + ":" + entity_id)
        self.db.execute("DELETE FROM catalog_quarantine WHERE quarantine_id=?", ("q-" + entity_type + entity_id,))
        self.assertEqual(len(self.searchable()), 1)

    def test_T05_quarantine_all_six_entity_types(self):
        self.base()
        for entity_type, entity_id in (("artifact", "a1"), ("publication", "pub1"), ("version", "v1"),
                                       ("evidence", "e1"), ("product", "p1"), ("metadata", "a1")):
            with self.subTest(entity_type=entity_type):
                self._block(entity_type, entity_id)

    def test_T23_quarantine_validation_and_source_origin_evidence(self):
        self.base()
        self.add_validation("valq", result="INCONCLUSIVE", ref=None)
        self._block("evidence", "valq")
        self._block("evidence", "s1")


class Selection(Base):
    def test_T06_wrong_product_selection(self):
        self.base()
        self.db.execute("INSERT INTO products(product_id,eplan_part_key,created_at,updated_at) VALUES('p2','SIE.2','2026-01-01','2026-01-01')")
        self.db.execute("INSERT INTO product_current_selection VALUES('p2','v1','SELECTED',1,NULL,'2026-01-01')")
        self.db.execute("INSERT INTO product_current_selection VALUES('p1','v1','SELECTED',1,NULL,'2026-01-01')")
        self.assertEqual(tuple(self.q("SELECT selection_state, selected_version_id FROM v_product_current_selection WHERE product_id='p2'")[0]), ("REVIEW_REQUIRED", None))
        self.assertEqual(tuple(self.q("SELECT selection_state, selected_version_id FROM v_product_current_selection WHERE product_id='p1'")[0]), ("SELECTED", "v1"))

    def test_T07_selection_to_quarantined_version(self):
        self.base()
        self.db.execute("INSERT INTO product_current_selection VALUES('p1','v1','SELECTED',1,NULL,'2026-01-01')")
        self.db.execute("INSERT INTO catalog_quarantine(quarantine_id,entity_type,entity_id,reason_code,created_at) VALUES('qv','version','v1','PUBLICATION_EVIDENCE_CONFLICT','2026-01-01')")
        self.assertEqual(tuple(self.q("SELECT selection_state, selected_version_id FROM v_product_current_selection WHERE product_id='p1'")[0]), ("REVIEW_REQUIRED", None))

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
        self.add_validation("val-pass", version="v2", sha=SHA2, at="2026-01-01")
        self.add_validation("val-fail", version="v2", sha=SHA2, result="FAIL", at="2026-01-02")
        self.assertEqual(self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v2'")[0][0], "GENERATED_UNVERIFIED")
        self.assertEqual(self.q("SELECT count(*) FROM validation_evidence WHERE version_id='v2'")[0][0], 2)

    def test_T09_label_policy_versions(self):
        self.base()
        self.add_second()
        self.add_validation("val-pass", version="v2", sha=SHA2)
        self.db.execute("""INSERT INTO validation_label_policy VALUES('pol1','STRUCTURAL_ONLY','Package structure checked',1,'op','2026-01-01',1,NULL)""")
        self.assertEqual(self.q("SELECT validation_level FROM v_validation_visible WHERE version_id='v2'")[0][0], "STRUCTURAL_ONLY")
        self.db.execute("""INSERT INTO validation_label_policy VALUES('pol2','STRUCTURAL_ONLY','Package structure checked (v2)',2,'op','2026-02-01',0,NULL)""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO validation_label_policy VALUES('pol3','STRUCTURAL_ONLY','dup active',3,'op','2026-03-01',1,NULL)""")
        self.db.execute("UPDATE validation_label_policy SET active=0, retired_at='2026-02-01' WHERE policy_id='pol1'")
        self.db.execute("UPDATE validation_label_policy SET active=1 WHERE policy_id='pol2'")
        self.assertEqual(self.q("SELECT count(*) FROM validation_label_policy WHERE validation_level='STRUCTURAL_ONLY'")[0][0], 2)

    def test_T16_writer_roles_and_target(self):
        self.base()
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_validation("bad1", role="AUTHORIZED_OPERATOR")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_validation("bad2", vtype="EPLAN_IMPORT", role="RUNTIME_STRUCTURAL")
        self.db.execute("""INSERT INTO eplan_supported_targets VALUES('t1','EPLAN 2026','b1','prod','ACTIVE','op','2026-01-01',NULL,NULL)""")
        self.add_validation("ok1", vtype="EPLAN_IMPORT", role="AUTHORIZED_OPERATOR", env="prod", target="t1",
                            eplan_ver="EPLAN 2026", eplan_build="b1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_validation("bad3", vtype="EPLAN_IMPORT", role="AUTHORIZED_OPERATOR", env="dev", target="t1",
                                eplan_ver="EPLAN 2026", eplan_build="b1")
        self.db.execute("UPDATE eplan_supported_targets SET target_state='RETIRED', retired_at='2026-02-01' WHERE target_id='t1'")
        self.assertNotEqual(self.q("SELECT validation_level FROM v_validation_level WHERE version_id='v1'")[0][0], "EPLAN_APPROVED")

    def test_T27_pass_requires_evidence_ref(self):
        self.base()
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_validation("noref", ref=None)


class Sync(Base):
    def test_T11_client_version_format_sql(self):
        self.assertGreater(version_tuple("0.10.0.0"), version_tuple("0.8.0.8"))
        bad = ["1a.2.3.4", "1.2x.3.4", "1.2.3", "1.2.3.4.5", ".1.2.3", "1.2.3.", "1..2.3", "1.2.3.-4"]
        for i, value in enumerate(bad):
            with self.subTest(value=value), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO catalog_snapshots VALUES(?,3,'now',0,NULL,0,0,?,?,'BUILDING')", (f"s{i}", "0" * 64, value))
        self.snapshot('s-ok', minver=VER)
        self.assertEqual(self.q("SELECT minimum_client_version FROM catalog_snapshots WHERE snapshot_id='s-ok'")[0][0], VER)

    def test_T12_T14_delta_replay_and_membership(self):
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',1,'UPSERT','{}',3,'2026-01-01')"""
        self.db.execute(ins, ("ev1",))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(ins, ("ev1-replay",))
        self.db.execute(ins.replace("'a1',1", "'a1',2"), ("ev2",))
        seqs = [r[0] for r in self.q("SELECT event_seq FROM catalog_sync_events ORDER BY event_seq")]
        self.snapshot('s1', watermark=seqs[1])
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('bat1','s1',?,?,3,'0.8.0.8',1,0,?,'2026-01-01')", (seqs[0], seqs[1], "0" * 64))
        self.assertEqual(self.q("SELECT count(*) FROM v_delta_batch_events WHERE batch_id='bat1'")[0][0], 1)
        # wrong event_count
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_delta_batches VALUES('bat2','s1',?,?,3,'0.8.0.8',2,0,?,'2026-01-01')", (seqs[0], seqs[1], "0" * 64))
        # invalid range
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_delta_batches VALUES('bat3','s1',?,?,3,'0.8.0.8',1,0,?,'2026-01-01')", (seqs[1], seqs[1], "0" * 64))
        # beyond snapshot watermark
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_delta_batches VALUES('bat4','s1',?,?,3,'0.8.0.8',0,0,?,'2026-01-01')", (seqs[1], seqs[1] + 10, "0" * 64))

    def test_T25_watermark_monotonic_and_no_reuse(self):
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        self.db.execute(ins, ("ev1", 1))
        seq1 = self.q("SELECT event_seq FROM catalog_sync_events")[0][0]
        self.assertEqual(self.q("SELECT high_watermark_seq FROM catalog_sync_state")[0][0], seq1)
        self.db.execute(ins, ("ev2", 2))
        seq2 = self.q("SELECT MAX(event_seq) FROM catalog_sync_events")[0][0]
        self.assertGreater(seq2, seq1)
        self.assertEqual(self.q("SELECT high_watermark_seq FROM catalog_sync_state")[0][0], seq2)
        # Newest event cannot be deleted, so its sequence cannot be reused implicitly.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seq2,))
        # Explicit reuse of the high watermark is rejected.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO catalog_sync_events(event_seq,event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                VALUES(?, 'ev-reuse','catalog_artifact','a1',3,'UPSERT','{}',3,'2026-01-01')""", (seq2,))
        # Zero/negative sequences are rejected.
        for bad in (0, -1):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("""INSERT INTO catalog_sync_events(event_seq,event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                    VALUES(?, ?, 'catalog_artifact','a1',4,'UPSERT','{}',3,'2026-01-01')""", (bad, f"ev-bad{bad}"))
        # An existing event sequence cannot be changed.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_sync_events SET event_seq=99 WHERE event_seq=?", (seq2,))
        # Low-end prune is a marked-prefix transaction: marker first, then delete.
        self.db.execute("UPDATE catalog_sync_state SET pruned_through_seq=?", (seq1,))
        self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seq1,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO catalog_sync_events(event_seq,event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                VALUES(?, 'ev-old','catalog_artifact','a1',5,'UPSERT','{}',3,'2026-01-01')""", (seq1,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_sync_state SET high_watermark_seq=?", (seq1,))

    def test_T33_delta_batch_immutable(self):
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        self.db.execute(ins, ("ev1", 1))
        self.db.execute(ins, ("ev2", 2))
        self.db.execute("""INSERT INTO catalog_sync_events(event_seq,event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
            VALUES(4,'ev4','catalog_artifact','a1',3,'UPSERT','{}',3,'2026-01-01')""")
        self.snapshot('s1', watermark=4)
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('bat1','s1',2,4,3,'0.8.0.8',1,0,?,'2026-01-01')", ("0" * 64,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_delta_batches SET event_count=2 WHERE batch_id='bat1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM catalog_delta_batches WHERE batch_id='bat1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=4")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO catalog_sync_events(event_seq,event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                VALUES(3,'ev-gap','catalog_artifact','a1',4,'UPSERT','{}',3,'2026-01-01')""")

    def test_T29_prune_prefix_transaction(self):
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        for i in (1, 2, 3):
            self.db.execute(ins, (f"ev{i}", i))
        seqs = [r[0] for r in self.q("SELECT event_seq FROM catalog_sync_events ORDER BY event_seq")]
        # (1) middle-event deletion without a prune marker is rejected.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seqs[1],))
        # (2) marker + delete in one transaction; a deliberate failure rolls both back.
        self.db.commit()
        self.db.execute("UPDATE catalog_sync_state SET pruned_through_seq=?", (seqs[0],))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seqs[1],))
        self.db.rollback()
        self.assertEqual(self.q("SELECT pruned_through_seq FROM catalog_sync_state")[0][0], 0)
        self.assertEqual(self.q("SELECT count(*) FROM catalog_sync_events")[0][0], 3)
        # (3) successful marked-prefix transaction.
        self.db.execute("UPDATE catalog_sync_state SET pruned_through_seq=?", (seqs[0],))
        self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seqs[0],))
        self.db.commit()
        # (4) explicit reuse of a pruned sequence is rejected.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""INSERT INTO catalog_sync_events(event_seq,event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                VALUES(?,'ev-reuse','catalog_artifact','a1',9,'UPSERT','{}',3,'2026-01-01')""", (seqs[0],))
        # (5) reverse-order deletion inside a multi-event marked prefix succeeds.
        self.db.execute("UPDATE catalog_sync_state SET pruned_through_seq=?", (seqs[1],))
        self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seqs[1],))
        self.assertEqual(self.q("SELECT count(*) FROM catalog_sync_events")[0][0], 1)
        # (6) a delta after prune is valid when it starts at the marker.
        self.snapshot('s1', watermark=seqs[2])
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b1','s1',?,?,3,'0.8.0.8',1,0,?,'2026-01-01')", (seqs[1], seqs[2], "0" * 64))
        self.assertEqual(self.q("SELECT count(*) FROM v_delta_batch_events WHERE batch_id='b1'")[0][0], 1)

    def test_T34_delta_retention_lifecycle(self):
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        for i in (1, 2, 3):
            self.db.execute(ins, (f"ev{i}", i))
        seqs = [r[0] for r in self.q("SELECT event_seq FROM catalog_sync_events ORDER BY event_seq")]
        self.snapshot('s1', watermark=seqs[2], generated_at='t1')
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b1','s1',?,?,3,'0.8.0.8',2,0,?,'2026-01-01')", (seqs[0], seqs[2], "0" * 64))
        # (1) an ACTIVE batch protects its range.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_sync_state SET pruned_through_seq=?", (seqs[1],))
        # a batch whose base snapshot is serving cannot be retired.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO delta_batch_retirement VALUES('ret0','b1','t','op','POLICY_EXPIRED',1,NULL)")
        # (2) snapshot retirement requires a covering READY snapshot.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s1'")
        self.snapshot('s2', watermark=seqs[2], generated_at='t2')
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s1'")
        # (3) the batch is expired and no longer blocks pruning.
        self.assertEqual(self.q("SELECT serving_state FROM v_delta_batch_serving WHERE batch_id='b1'")[0][0], "EXPIRED")
        self.db.execute("UPDATE catalog_sync_state SET pruned_through_seq=?", (seqs[1],))
        # (4) retirement record is append-only; batch history and manifest remain.
        self.db.execute("INSERT INTO delta_batch_retirement VALUES('ret1','b1','t','op','BASE_SNAPSHOT_RETIRED',1,NULL)")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM delta_batch_retirement WHERE retirement_id='ret1'")
        self.assertEqual(self.q("SELECT manifest_sha256 FROM catalog_delta_batches WHERE batch_id='b1'")[0][0], "0" * 64)
        # (5) an expired cursor must receive 410 SNAPSHOT_REQUIRED (DTO contract).
        self.assertIn("410 SNAPSHOT_REQUIRED", DTO_PATH.read_text(encoding="utf-8"))
        # (6) another ACTIVE batch still protects its own range.
        for i in (4, 5):
            self.db.execute(ins, (f"ev{i}", i))
        seqs2 = [r[0] for r in self.q("SELECT event_seq FROM catalog_sync_events ORDER BY event_seq")]
        self.snapshot('s3', watermark=seqs2[-1], generated_at='t3')
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b2','s3',?,?,3,'0.8.0.8',3,0,?,'2026-01-02')", (seqs[1], seqs2[-1], "0" * 64))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_sync_state SET pruned_through_seq=?", (seqs2[-1] - 1,))

    def test_T30_high_watermark_integrity(self):
        self.db.execute("""INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
            VALUES('ev1','catalog_artifact','a1',1,'UPSERT','{}',3,'2026-01-01')""")
        self.db.execute("""INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
            VALUES('ev2','catalog_artifact','a1',2,'UPSERT','{}',3,'2026-01-01')""")
        high = self.q("SELECT high_watermark_seq FROM catalog_sync_state")[0][0]
        mx = self.q("SELECT MAX(event_seq) FROM catalog_sync_events")[0][0]
        self.assertEqual(high, mx)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_sync_state SET high_watermark_seq=?", (high + 5,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_sync_state SET high_watermark_seq=?", (high - 1,))

    def test_T31_snapshot_watermark_integrity(self):
        self.db.execute("""INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
            VALUES('ev1','catalog_artifact','a1',1,'UPSERT','{}',3,'2026-01-01')""")
        high = self.q("SELECT high_watermark_seq FROM catalog_sync_state")[0][0]
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s-bad',3,'now',0,NULL,?,0,?,?,'BUILDING')", (high + 1, "0" * 64, VER))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s-bad'")
        self.snapshot('s-ok', watermark=high)
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s-build',3,'now',0,NULL,?,0,?,?,'BUILDING')", (high + 1, "0" * 64, VER))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s-build'")

    def test_T29b_reverse_order_prefix(self):
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        for i in (1, 2, 3):
            self.db.execute(ins, (f"ev{i}", i))
        seqs = [r[0] for r in self.q("SELECT event_seq FROM catalog_sync_events ORDER BY event_seq")]
        # Prefix marker covers two events.
        self.db.execute("UPDATE catalog_sync_state SET pruned_through_seq=?", (seqs[1],))
        self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seqs[1],))  # higher first
        self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seqs[0],))  # lower second
        self.assertEqual(self.q("SELECT count(*) FROM catalog_sync_events")[0][0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM catalog_sync_events WHERE event_seq=?", (seqs[2],))

    def test_T35_snapshot_state_machine(self):
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s1',3,'t',0,NULL,0,0,?,'0.8.0.8','BUILDING')", ("0" * 64,))
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s1'")
        # READY cannot be flipped to FAILED to disable delta protection.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='FAILED' WHERE snapshot_id='s1'")
        # READY freezes manifest identity, watermark and immutable fields.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET manifest_sha256=? WHERE snapshot_id='s1'", ("1" * 64,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET data_watermark_seq=1 WHERE snapshot_id='s1'")
        # READY -> RETIRED requires a covering READY snapshot.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s1'")
        self.snapshot('s2')
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s1'")
        # RETIRED is terminal.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s1'")
        # FAILED is terminal too.
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s3',3,'t3',0,NULL,0,0,?,'0.8.0.8','BUILDING')", ("0" * 64,))
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='FAILED' WHERE snapshot_id='s3'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s3'")

    def test_T36_ready_only_delta_serving(self):
        self.db.execute("""INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
            VALUES('ev1','catalog_artifact','a1',1,'UPSERT','{}',3,'2026-01-01')""")
        seq = self.q("SELECT event_seq FROM catalog_sync_events")[0][0]
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s1',3,'t',0,NULL,?,0,?,'0.8.0.8','BUILDING')", (seq, "0" * 64))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_delta_batches VALUES('b1','s1',0,?,3,'0.8.0.8',1,0,?,'2026-01-01')", (seq, "0" * 64))
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='FAILED' WHERE snapshot_id='s1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_delta_batches VALUES('b2','s1',0,?,3,'0.8.0.8',1,0,?,'2026-01-01')", (seq, "0" * 64))
        self.snapshot('s2', watermark=seq)
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b3','s2',0,?,3,'0.8.0.8',1,0,?,'2026-01-01')", (seq, "0" * 64))
        self.assertEqual(self.q("SELECT serving_state FROM v_delta_batch_serving WHERE batch_id='b3'")[0][0], "ACTIVE")
        self.snapshot('s3', watermark=seq)
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s2'")
        self.assertEqual(self.q("SELECT serving_state FROM v_delta_batch_serving WHERE batch_id='b3'")[0][0], "EXPIRED")

    def test_T37_snapshot_insert_guard(self):
        for i, state in enumerate(("READY", "RETIRED", "FAILED")):
            with self.subTest(state=state), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO catalog_snapshots VALUES(?,3,'now',0,NULL,0,0,?,?,'" + state + "')",
                                (f"x{i}", "0" * 64, VER))
        self.db.execute("INSERT INTO catalog_snapshots VALUES('ok',3,'now',0,NULL,0,0,?,?,'BUILDING')", ("0" * 64, VER))
        self.assertEqual(self.q("SELECT snapshot_state FROM catalog_snapshots WHERE snapshot_id='ok'")[0][0], "BUILDING")

    def test_T38_snapshot_ready_conditions_and_immutability(self):
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s1',3,'now',5,NULL,0,100,?,?,'BUILDING')", ("0" * 64, VER))
        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s1',0,'k0',?,60,3)", ("0" * 64,))
        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s1',1,'k1',?,40,2)", ("0" * 64,))
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s1'")
        # Inconsistent shard totals are rejected at the READY transition.
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s2',3,'now',9,NULL,0,100,?,?,'BUILDING')", ("0" * 64, VER))
        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s2',0,'k2',?,90,9)", ("0" * 64,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s2'")
        # Every immutable field is frozen after READY.
        for column, value in (("manifest_sha256", "1" * 64), ("data_watermark_seq", 1),
                              ("minimum_client_version", "0.9.0.0"), ("record_count", 6),
                              ("total_bytes", 99), ("previous_snapshot_id", "s2")):
            with self.subTest(column=column), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(f"UPDATE catalog_snapshots SET {column}=? WHERE snapshot_id='s1'", (value,))

    def test_T39_shard_immutability(self):
        def snap(sid, state="BUILDING"):
            self.db.execute("INSERT INTO catalog_snapshots VALUES(?,3,?,0,NULL,0,0,?,?,'BUILDING')", (sid, "t " + sid, "0" * 64, VER))
            if state != "BUILDING":
                self.db.execute("UPDATE catalog_snapshots SET snapshot_state=? WHERE snapshot_id=?", (state, sid))

        def assert_mutations_blocked(parent):
            for op in ("insert", "update", "delete"):
                with self.subTest(parent=parent, op=op), self.assertRaises(sqlite3.IntegrityError):
                    if op == "insert":
                        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES(?,9,'kx',?,5,0)", (parent, "0" * 64))
                    elif op == "update":
                        self.db.execute("UPDATE catalog_snapshot_shards SET size_bytes=5 WHERE snapshot_id=? AND shard_number=0", (parent,))
                    else:
                        self.db.execute("DELETE FROM catalog_snapshot_shards WHERE snapshot_id=? AND shard_number=0", (parent,))

        # BUILDING: positive INSERT/UPDATE/DELETE.
        snap("s1")
        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s1',0,'k0',?,10,1)", ("0" * 64,))
        self.db.execute("UPDATE catalog_snapshot_shards SET sha256=?, size_bytes=11 WHERE snapshot_id='s1' AND shard_number=0", ("1" * 64,))
        self.db.execute("DELETE FROM catalog_snapshot_shards WHERE snapshot_id='s1' AND shard_number=0")
        # One shard each for READY s2, FAILED s3, BUILDING s5; s4 is a covering READY; s7 is BUILDING.
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s2',3,'t2',1,NULL,0,10,?,?,'BUILDING')", ("0" * 64, VER))
        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s2',0,'k',?,10,1)", ("0" * 64,))
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s2'")
        snap("s3")
        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s3',0,'k3',?,10,1)", ("0" * 64,))
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='FAILED' WHERE snapshot_id='s3'")
        snap("s4", "READY")
        snap("s5")
        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s5',0,'k5',?,10,1)", ("0" * 64,))
        snap("s7")
        # READY rejects INSERT/UPDATE/DELETE and any move out of it.
        assert_mutations_blocked("s2")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshot_shards SET snapshot_id='s5' WHERE snapshot_id='s2' AND shard_number=0")
        # FAILED rejects INSERT/UPDATE/DELETE and any move out of it.
        assert_mutations_blocked("s3")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshot_shards SET snapshot_id='s5' WHERE snapshot_id='s3' AND shard_number=0")
        # BUILDING shard cannot move into READY or FAILED.
        for target in ("s2", "s3", "s4"):
            with self.subTest(target=target), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE catalog_snapshot_shards SET snapshot_id=? WHERE snapshot_id='s5' AND shard_number=0", (target,))
        # Moving between two BUILDING snapshots is allowed.
        self.db.execute("UPDATE catalog_snapshot_shards SET snapshot_id='s7' WHERE snapshot_id='s5' AND shard_number=0")
        # RETIRED rejects INSERT/UPDATE/DELETE and moves out of it.
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s2'")
        assert_mutations_blocked("s2")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshot_shards SET snapshot_id='s7' WHERE snapshot_id='s2' AND shard_number=0")
        # Moving FROM a BUILDING snapshot INTO a RETIRED one is rejected.
        with self.subTest(destination="RETIRED"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE catalog_snapshot_shards SET snapshot_id='s2', shard_number=5 WHERE snapshot_id='s7' AND shard_number=0")
        # The failed move did not alter either inventory.
        self.assertEqual(self.q("SELECT count(*) FROM catalog_snapshot_shards WHERE snapshot_id='s7'")[0][0], 1)
        self.assertEqual(self.q("SELECT count(*) FROM catalog_snapshot_shards WHERE snapshot_id='s2'")[0][0], 1)
        # Published shard inventory and aggregate remain consistent.
        self.assertEqual(self.q("SELECT count(*) FROM catalog_snapshot_shards WHERE snapshot_id='s2'")[0][0], 1)
        row = self.q("""SELECT s.total_bytes, s.record_count,
            (SELECT SUM(size_bytes) FROM catalog_snapshot_shards WHERE snapshot_id=s.snapshot_id),
            (SELECT SUM(row_count) FROM catalog_snapshot_shards WHERE snapshot_id=s.snapshot_id)
            FROM catalog_snapshots s WHERE s.snapshot_id='s2'""")[0]
        self.assertEqual(row[0], row[2])
        self.assertEqual(row[1], row[3])

    def _ready_with_shards(self, sid, record_count, total_bytes, shards):
        self.db.execute("INSERT INTO catalog_snapshots VALUES(?,3,?,?,NULL,0,?,?,?,'BUILDING')",
                        (sid, sid, record_count, total_bytes, "0" * 64, VER))
        for i, (size, rows) in enumerate(shards):
            self.db.execute("INSERT INTO catalog_snapshot_shards VALUES(?,?,?,?,?,?)",
                            (sid, i, f"k{sid}{i}", "0" * 64, size, rows))
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id=?", (sid,))

    def test_T40_shard_aggregate_validation(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self._ready_with_shards("a", 5, 0, [])
        with self.assertRaises(sqlite3.IntegrityError):
            self._ready_with_shards("b", 0, 10, [])
        self._ready_with_shards("c", 0, 0, [])                 # empty snapshot supported
        self._ready_with_shards("d", 5, 100, [(60, 3), (40, 2)])
        with self.assertRaises(sqlite3.IntegrityError):
            self._ready_with_shards("e", 5, 100, [(60, 3), (30, 2)])   # wrong size total
        with self.assertRaises(sqlite3.IntegrityError):
            self._ready_with_shards("f", 5, 100, [(60, 1), (40, 2)])   # wrong row total

    def test_T41_shard_sha_format(self):
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s1',3,'t',0,NULL,0,0,?,?,'BUILDING')", ("0" * 64, VER))
        self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s1',0,'k0',?,1,0)", ("a" * 64,))
        for i, bad in enumerate(("A" * 64, "g" * 64, "a" * 63, "a" * 65)):
            with self.subTest(length=len(bad)), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO catalog_snapshot_shards VALUES('s1',?,?,?,1,0)", (i + 1, f"k{i}", bad))

    def test_T42_manifest_sha_format(self):
        bad = ("A" * 64, "g" * 64, "a" * 63, "a" * 65)
        for i, value in enumerate(bad):
            with self.subTest(column="catalog_snapshots", value=value[:5]), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO catalog_snapshots VALUES(?,3,'t',0,NULL,0,0,?,?,'BUILDING')",
                                (f"m{i}", value, VER))
        self.db.execute("INSERT INTO catalog_snapshots VALUES('m-ok',3,'t',0,NULL,0,0,?,?,'BUILDING')", ("a" * 64, VER))
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        self.db.execute(ins, ("ev1", 1))
        self.db.execute(ins, ("ev2", 2))
        seqs = [r[0] for r in self.q("SELECT event_seq FROM catalog_sync_events ORDER BY event_seq")]
        self.db.execute("INSERT INTO catalog_snapshots VALUES('s1',3,'t',0,NULL,?,0,?,?,'BUILDING')", (seqs[1], "a" * 64, VER))
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='READY' WHERE snapshot_id='s1'")
        for i, value in enumerate(bad):
            with self.subTest(column="catalog_delta_batches", value=value[:5]), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO catalog_delta_batches VALUES(?,'s1',?,?,3,?,1,0,?,'2026-01-01')",
                                (f"b{i}", seqs[0], seqs[1], VER, value))
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b-ok','s1',?,?,3,?,1,0,?,'2026-01-01')",
                        (seqs[0], seqs[1], VER, "a" * 64))

    def test_T43_client_version_registry(self):
        self.register_version("1.2.0.0")
        cases = [("01.2.0.0", (1, 2, 0, 0)), ("1.3.0.0", (1, 2, 0, 0)),
                 ("1.2.0.0", (1, 2, 0, 2147483648))]
        for version, comps in cases:
            with self.subTest(version=version, comps=comps), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO client_versions VALUES(?,?,?,?,?)", (version, *comps))
        # A snapshot cannot reference a version that is not in the canonical registry.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_snapshots VALUES('sfk',3,'t',0,NULL,0,0,?,?,'BUILDING')", ("0" * 64, "9.9.9.9"))
        # Fractional components are rejected for every column (INTEGER affinity alone is not enough).
        for index, column in enumerate(("major", "minor", "patch", "build")):
            comps = [0, 0, 0, 0]
            comps[index] = 1.5
            with self.subTest(column=column), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO client_versions VALUES('9.9.9.9',?,?,?,?)", tuple(comps))
        # A REAL that would render consistently is still rejected by the typeof check.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO client_versions VALUES('1.5.0.0.0',1.5,0,0,0)")
        # Boundary values are accepted.
        self.db.execute("INSERT INTO client_versions VALUES('0.0.0.0',0,0,0,0)")
        self.db.execute("INSERT INTO client_versions VALUES('2147483647.2147483647.2147483647.2147483647',2147483647,2147483647,2147483647,2147483647)")

    def test_T44_delta_minimum_not_below_snapshot(self):
        self.register_version("0.9.0.0")
        self.register_version("0.7.0.0")
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        self.db.execute(ins, ("ev1", 1))
        self.db.execute(ins, ("ev2", 2))
        self.snapshot("s1", watermark=2)
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b-eq','s1',1,2,3,?,1,0,?,'2026-01-01')", (VER, "0" * 64))
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b-hi','s1',1,2,3,'0.9.0.0',1,0,?,'2026-01-01')", ("0" * 64,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_delta_batches VALUES('b-lo','s1',1,2,3,'0.7.0.0',1,0,?,'2026-01-01')", ("0" * 64,))

    def test_T45_snapshot_coverage_numeric(self):
        self.db.execute("INSERT INTO catalog_schema_cohorts VALUES(4,'cohort-4','0.8.0.8','2.0.0.0',1,1,'2026-01-01')")
        for v in ("0.9.0.0", "1.0.0.0", "0.0.0.1"):
            self.register_version(v)
        self.snapshot("s1", minver="0.9.0.0", generated_at="t1")
        # A numerically higher minimum does not cover.
        self.snapshot("s3", minver="1.0.0.0", generated_at="t3")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s1'")
        # A different schema cohort does not cover.
        self.snapshot("s6", minver=VER, schema=4, generated_at="t6")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s1'")
        # The lowest version cannot be retired without a lower-or-equal cover.
        self.snapshot("s5", minver="0.0.0.1", generated_at="t5")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s5'")
        # A lower minimum on the same schema covers the snapshot.
        self.snapshot("s2", minver=VER, generated_at="t2")
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s1'")

    def test_T46_delta_retirement_coverage(self):
        for v in ("0.9.0.0", "1.0.0.0"):
            self.register_version(v)
        self.db.execute("INSERT INTO catalog_schema_cohorts VALUES(4,'cohort-4','0.8.0.8','2.0.0.0',1,1,'2026-01-01')")
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        self.db.execute(ins, ("ev1", 1))
        self.db.execute(ins, ("ev2", 2))
        self.snapshot("s1", watermark=2, minver="0.9.0.0", generated_at="t1")
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b1','s1',1,2,3,'0.9.0.0',1,0,?,'2026-01-01')", ("0" * 64,))
        # Higher minimum does not cover.
        self.snapshot("s2", watermark=2, minver="1.0.0.0", generated_at="t2")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO delta_batch_retirement VALUES('r1','b1','t','op','SUPERSEDED_BY_SNAPSHOT',1,NULL)")
        # Insufficient watermark does not cover.
        self.snapshot("s3", watermark=1, minver=VER, generated_at="t3")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO delta_batch_retirement VALUES('r2','b1','t','op','SUPERSEDED_BY_SNAPSHOT',1,NULL)")
        # Lower minimum with sufficient watermark covers.
        self.snapshot("s4", watermark=2, minver=VER, generated_at="t4")
        self.db.execute("INSERT INTO delta_batch_retirement VALUES('r3','b1','t','op','SUPERSEDED_BY_SNAPSHOT',1,NULL)")
        # Same schema cohort is required: a schema-4 batch is not covered by schema-3 snapshots.
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b2','s1',1,2,4,'0.9.0.0',1,0,?,'2026-01-02')", ("0" * 64,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO delta_batch_retirement VALUES('r4','b2','t','op','SUPERSEDED_BY_SNAPSHOT',1,NULL)")

    def test_T47_cohort_immutable(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE catalog_schema_cohorts SET policy_revision=2 WHERE catalog_schema_version=3")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM catalog_schema_cohorts WHERE catalog_schema_version=3")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_schema_cohorts VALUES(3,'cohort-3b','0.8.0.8','2.0.0.0',2,1,'2026-01-01')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_snapshots VALUES('sx',99,'t',0,NULL,0,0,?,?,'BUILDING')", ("0" * 64, VER))
        # Numeric [min, max) ordering: increasing accepted, equal and reversed rejected.
        self.db.execute("INSERT INTO catalog_schema_cohorts VALUES(5,'cohort-5','0.8.0.8','2.0.0.0',1,1,'2026-01-01')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_schema_cohorts VALUES(6,'cohort-6','0.8.0.8','0.8.0.8',1,1,'2026-01-01')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_schema_cohorts VALUES(7,'cohort-7','2.0.0.0','0.8.0.8',1,1,'2026-01-01')")

    def test_T48_delta_retirement_schema_bypass(self):
        self.register_version("0.9.0.0")
        self.db.execute("INSERT INTO catalog_schema_cohorts VALUES(4,'cohort-4','0.8.0.8','2.0.0.0',1,1,'2026-01-01')")
        ins = """INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                 VALUES(?, 'catalog_artifact','a1',?,'UPSERT','{}',3,'2026-01-01')"""
        self.db.execute(ins, ("ev1", 1))
        self.db.execute(ins, ("ev2", 2))
        self.snapshot("s-base", watermark=2, minver="0.9.0.0", generated_at="t1")
        self.db.execute("INSERT INTO catalog_delta_batches VALUES('b4','s-base',1,2,4,'0.9.0.0',1,0,?,'2026-01-01')", ("0" * 64,))
        # A delta schema must reference a registered immutable cohort.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO catalog_delta_batches VALUES('b5','s-base',1,2,5,'0.9.0.0',1,0,?,'2026-01-03')", ("0" * 64,))
        self.snapshot("s-rep3", watermark=2, minver=VER, generated_at="t2")
        self.db.execute("UPDATE catalog_snapshots SET snapshot_state='RETIRED' WHERE snapshot_id='s-base'")
        # A RETIRED base snapshot does not authorize retiring the schema-4 delta.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO delta_batch_retirement VALUES('r-bad','b4','t','op','SUPERSEDED_BY_SNAPSHOT',1,NULL)")
        # A schema-4 covering snapshot authorizes it.
        self.snapshot("s-rep4", watermark=2, minver=VER, schema=4, generated_at="t3")
        self.db.execute("INSERT INTO delta_batch_retirement VALUES('r-ok','b4','t','op','SUPERSEDED_BY_SNAPSHOT',1,NULL)")

    def test_T26_concurrent_event_allocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "sync.db"
            setup = sqlite3.connect(path)
            setup.executescript(SQL_PATH.read_text(encoding="utf-8"))
            setup.commit()
            setup.close()
            errors = []

            def writer(worker):
                conn = sqlite3.connect(path, timeout=30)
                conn.execute("PRAGMA busy_timeout=30000")
                try:
                    for i in range(10):
                        conn.execute("""INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                            VALUES(?,'catalog_artifact',?,?,'UPSERT','{}',3,'2026-01-01')""", (f"w{worker}-{i}", f"a{worker}", i + 1))
                        conn.commit()
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)
                finally:
                    conn.close()

            threads = [threading.Thread(target=writer, args=(w,)) for w in (1, 2)]
            for t in threads: t.start()
            for t in threads: t.join()
            self.assertEqual(errors, [])
            check = sqlite3.connect(path)
            count, distinct, mx = check.execute("SELECT count(*), count(DISTINCT event_seq), MAX(event_seq) FROM catalog_sync_events").fetchone()
            watermark = check.execute("SELECT high_watermark_seq FROM catalog_sync_state").fetchone()[0]
            check.close()
            self.assertEqual(count, 20)
            self.assertEqual(distinct, 20)
            self.assertEqual(watermark, mx)


class Guards(Base):
    def test_T24_append_only_evidence(self):
        self.base()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE evidence_ack_v24 SET ack_size_bytes=999 WHERE evidence_id='e1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM evidence_ack_v24 WHERE evidence_id='e1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE publication_evidence SET source_ref='changed' WHERE evidence_id='e1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM source_origin_evidence WHERE evidence_id='s1'")
        self.add_validation("valx", result="INCONCLUSIVE", ref=None)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM validation_evidence WHERE evidence_id='valx'")
        # Terminal publication evidence cannot regress or change verified fields.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE publication_evidence SET evidence_state='INCOMPLETE' WHERE evidence_id='e1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE publication_evidence SET evidence_state='UNVERIFIED' WHERE evidence_id='e1'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE publication_evidence SET verified_sha256=? WHERE evidence_id='e1'", (SHA2,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM publication_evidence WHERE evidence_id='e1'")
        # The one allowed transition: UNVERIFIED -> VERIFIED.
        self.add_ack(evidence="e10", state="UNVERIFIED")
        self.db.execute("UPDATE publication_evidence SET evidence_state='VERIFIED' WHERE evidence_id='e10'")
        self.assertEqual(self.q("SELECT evidence_state FROM publication_evidence WHERE evidence_id='e10'")[0][0], "VERIFIED")


class DownloadPrecedence(Base):
    def test_T18_searchable_before_downloadable(self):
        self.base()
        self.assertEqual(len(self.q("SELECT version_id FROM v_catalog_downloadable")), 1)
        self.db.execute("""UPDATE blob_objects SET object_state='UPLOAD_PENDING', verified_sha256=NULL,
            verified_size_bytes=NULL, verified_at=NULL WHERE blob_id='b1'""")
        # Eligible but bytes pending: searchable yes, downloadable no -> CACHE_PENDING reachable.
        self.assertEqual(len(self.q("SELECT version_id FROM v_catalog_searchable")), 1)
        self.assertEqual(self.q("SELECT version_id FROM v_catalog_downloadable"), [])
        self.db.execute("INSERT INTO catalog_quarantine(quarantine_id,entity_type,entity_id,reason_code,created_at) VALUES('qx','version','v1','PUBLICATION_EVIDENCE_CONFLICT','2026-01-01')")
        # Ineligible: neither searchable nor downloadable -> NOT_DOWNLOADABLE.
        self.assertEqual(self.q("SELECT version_id FROM v_catalog_searchable"), [])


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
        steps = ["1. Authenticate and authorize", "2. Version exists", "3. Catalog eligibility/searchability",
                 "4. Availability", "5. If `PENDING_CACHE`", "6. If `UNAVAILABLE`",
                 "7. If `AVAILABLE` and SHA/size verified", "8. After a successful reserve"]
        for step in steps:
            self.assertIn(step, section)
        positions = [section.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        # Availability is evaluated before the License Server reservation.
        self.assertLess(section.index("4. Availability"), section.index("7. If `AVAILABLE` and SHA/size verified"))


if __name__ == "__main__":
    unittest.main()
