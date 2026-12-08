"""Exact-output proof policy regression. No Telegram or real storage."""
import sqlite3
import unittest

from edzbot.held_reclaim_v20 import tracked

PATH="/data/work/1/part.edz"
SHA="a"*64


class VerifiedHeldReclaim(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE outputs(id INTEGER,part_key TEXT,chat_id INTEGER,message_id INTEGER,path TEXT,sha256 TEXT);
            CREATE TABLE jobs(id INTEGER,chat_id INTEGER,message_id INTEGER,stage TEXT,state TEXT,path TEXT);
            CREATE TABLE download_state(job_id INTEGER,final_sha TEXT,durable_bytes INTEGER);
            CREATE TABLE source_files(chat_id INTEGER,message_id INTEGER,size_bytes INTEGER);
            CREATE TABLE cleanup_journal(path TEXT);
            CREATE TABLE member_parts(job_id INTEGER,ordinal INTEGER,part_key TEXT,output_id INTEGER);
            CREATE TABLE process_members(job_id INTEGER,ordinal INTEGER,state TEXT,reason TEXT);
            CREATE TABLE output_validation(output_id INTEGER,sha256 TEXT);
            CREATE TABLE destination(chat_id INTEGER);
            CREATE TABLE publisher_v4_names(output_id INTEGER,name_key TEXT);
            CREATE TABLE publish(part_key TEXT,destination_id INTEGER,output_id INTEGER,state TEXT,token TEXT);
            CREATE TABLE publish_attempts(token TEXT,stage TEXT,candidate_message_id INTEGER);
            CREATE TABLE upload_proofs(destination_id INTEGER,message_id INTEGER,part_key TEXT,sha256 TEXT,size_bytes INTEGER);
            CREATE TABLE receipts(destination_id INTEGER,message_id INTEGER,part_key TEXT,origin TEXT);
            CREATE TABLE update_requests(chat_id INTEGER,message_id INTEGER,part_key TEXT,output_id INTEGER);
            INSERT INTO jobs VALUES(1,-123,539,'process','held',NULL);
            INSERT INTO member_parts VALUES(1,0,'PART.1',10);
            INSERT INTO process_members VALUES(1,0,'held','ProcessingHeld: Insufficient processing headroom');
            INSERT INTO destination VALUES(-456);
            INSERT INTO publisher_v4_names VALUES(10,'@edz-file:part.edz');
            INSERT INTO publish VALUES('PART.1',-456,10,'posted','token1');
            INSERT INTO publish_attempts VALUES('token1','posted',100);
            INSERT INTO receipts VALUES(-456,100,'PART.1','upload');
        """)
        self.db.execute("INSERT INTO outputs VALUES(10,'PART.1',-123,539,?,?)",(PATH,SHA))
        self.db.execute("INSERT INTO output_validation VALUES(10,?)",(SHA,))
        self.db.execute("INSERT INTO upload_proofs VALUES(-456,100,'PART.1',?,123)",(SHA,))

    def eligible(self):
        return tracked(self.db,PATH,SHA,123,allow_verified_held=True)

    def test_exact_upload_requires_opt_in(self):
        self.assertFalse(tracked(self.db,PATH,SHA,123))
        self.assertTrue(self.eligible())

    def test_no_proof_or_filename_receipt_is_not_enough(self):
        self.db.execute("DELETE FROM upload_proofs")
        self.db.execute("UPDATE receipts SET origin='inventory'")
        self.assertFalse(self.eligible())

    def test_proof_wrong_sha_or_size(self):
        self.db.execute("UPDATE upload_proofs SET size_bytes=124")
        self.assertFalse(self.eligible())
        self.db.execute("UPDATE upload_proofs SET size_bytes=123,sha256='wrong'")
        self.assertFalse(self.eligible())

    def test_wrong_output_id_or_candidate_message(self):
        self.db.execute("UPDATE publish SET output_id=11")
        self.assertFalse(self.eligible())
        self.db.execute("UPDATE publish SET output_id=10")
        self.db.execute("UPDATE publish_attempts SET candidate_message_id=101")
        self.assertFalse(self.eligible())

    def test_same_filename_uncertainty_blocks(self):
        self.db.execute("INSERT INTO publisher_v4_names VALUES(11,'@edz-file:part.edz')")
        self.db.execute("INSERT INTO publish VALUES('PART.2',-456,11,'ambiguous','token2')")
        self.assertFalse(self.eligible())

    def test_owner_update_blocks(self):
        self.db.execute("INSERT INTO update_requests VALUES(-123,539,'PART.1',10)")
        self.assertFalse(self.eligible())

    def test_cleanup_journal_blocks(self):
        self.db.execute("INSERT INTO cleanup_journal VALUES(?)",(PATH,))
        self.assertFalse(self.eligible())

    def test_other_held_error_blocks(self):
        self.db.execute("INSERT INTO process_members VALUES(1,1,'held','Invalid EDZ')")
        self.assertFalse(self.eligible())

    def test_duplicate_path_blocks(self):
        self.db.execute("INSERT INTO outputs VALUES(11,'PART.2',-123,539,?,?)",(PATH,SHA))
        self.assertFalse(self.eligible())

    def test_validation_or_member_reference_required(self):
        self.db.execute("DELETE FROM output_validation")
        self.assertFalse(self.eligible())
        self.db.execute("INSERT INTO output_validation VALUES(10,?)",(SHA,))
        self.db.execute("DELETE FROM member_parts")
        self.assertFalse(self.eligible())
