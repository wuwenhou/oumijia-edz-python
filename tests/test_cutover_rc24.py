"""Offline cutover configuration tests; never contact a Docker daemon."""
import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from unittest.mock import patch

path=Path(__file__).resolve().parents[1]/"scripts"/"cutover_rc24.py"
spec=importlib.util.spec_from_file_location("cutover_rc24",path)
cutover=importlib.util.module_from_spec(spec)
spec.loader.exec_module(cutover)


class CutoverEnvironment(unittest.TestCase):
    def test_multiline_and_duplicate_environment_preserved(self):
        old={"Config":{"Env":["SECRET=line1\nline2\r","A=first","A=second",
                              "EMPTY=","EQUALS=a=b","EDZ_HASH_CONTEXT_V18=false",
                              "EDZ_HASH_CONTEXT_V18=true"]}}
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            actual=cutover.candidate_env(old)
        self.assertEqual(actual[:5],old["Config"]["Env"][:5])
        self.assertEqual([e for e in actual if e.startswith("EDZ_HASH_CONTEXT_V18=")],
                         ["EDZ_HASH_CONTEXT_V18=false","EDZ_HASH_CONTEXT_V18=true"])
        self.assertNotIn("SECRET",output.getvalue())
        self.assertNotIn("line1",output.getvalue())
        self.assertNotIn("second",output.getvalue())
        self.assertIn("duplicate_keys= 2",output.getvalue())
        self.assertIn("multiline_values= 1",output.getvalue())

    def test_identical_duplicates_can_be_normalized(self):
        self.assertTrue(cutover.equivalent_env(["A=x","B=y","A=x"],["B=y","A=x"]))

    def test_conflicting_duplicates_or_mutated_values_rejected(self):
        original=["A=x","A=y","B=first\nsecond"]
        for changed in (["A=y","B=first\nsecond"],
                        ["A=y","A=x","B=first\nsecond"],
                        ["A=x","A=y","B=firstsecond"]):
            self.assertFalse(cutover.equivalent_env(original,changed))

    def test_malformed_entries_rejected_without_values(self):
        for entry in ("invalid","=secret","A=secret\x00"):
            with self.assertRaises(RuntimeError) as exc:
                cutover.environment_groups([entry])
            self.assertNotIn("secret",str(exc.exception))

    def test_preflight_does_not_stop_or_start_runtime(self):
        old={"Id":"old"}
        legacy={"HostConfig":{"RestartPolicy":{"Name":"no"}}}
        candidate={"Id":"new"}
        image=[{"Id":cutover.NEW_IMAGE,"Config":{"Labels":{"org.opencontainers.image.revision":cutover.REV},"WorkingDir":"/app-rc24"}}]
        with patch.object(cutover,"inspect",side_effect=[legacy,legacy,legacy,legacy,legacy,legacy,old,None,candidate]), \
             patch.object(cutover,"assert_layout"), \
             patch.object(cutover,"assert_no_other_owner"), \
             patch.object(cutover.shutil,"disk_usage") as disk, \
             patch.object(cutover,"docker",return_value=cutover.json.dumps(image)) as docker, \
             patch.object(cutover,"validate_candidate") as validate, \
             patch.object(cutover,"status"), \
             patch.object(cutover,"create_candidate") as create:
            disk.return_value.free=30*1024**3
            cutover.preflight()
            validate.assert_called_once_with(old,candidate)
            create.assert_not_called()
            docker.assert_called_once_with("image","inspect",cutover.NEW_IMAGE)

    def test_literal_backslash_sequences_remain_valid(self):
        entries=[r"A=literal\x00",r"B=literal\n",r"C=literal\r"]
        old={"Config":{"Env":entries}}
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            actual=cutover.candidate_env(old)
        self.assertEqual(actual[:3],entries)
        self.assertIn("multiline_values= 0",output.getvalue())

    def test_oom_unset_and_false_are_equivalent(self):
        for a,b in ((None,False),(False,None),(None,None),(False,False),(True,True)):
            with self.subTest(a=a,b=b):
                self.assertEqual(cutover.host_config_differences(
                    {"OomKillDisable":a},{"OomKillDisable":b}),[])
        self.assertEqual(cutover.host_config_differences({},{"OomKillDisable":False}),[])

    def test_oom_policy_changes_are_rejected(self):
        for a,b in ((None,True),(False,True),(True,False),(True,None),(False,0),(False,"false")):
            with self.subTest(a=a,b=b):
                self.assertEqual(cutover.host_config_differences(
                    {"OomKillDisable":a},{"OomKillDisable":b}),["OomKillDisable"])

    def test_other_host_settings_are_not_normalized(self):
        self.assertEqual(cutover.host_config_differences(
            {"OomKillDisable":None,"Memory":5368709120,"ReadonlyRootfs":True},
            {"OomKillDisable":False,"Memory":1073741824,"ReadonlyRootfs":False}),
            ["Memory","ReadonlyRootfs"])


    def test_rc24_flags_and_rollback_names(self):
        old={"Config":{"Env":["PYTHONPATH=/app-rc23","EDZ_CLEANUP_SLICE_V19=true",
                              "UNRELATED=keep","EDZ_UPLOAD_ADAPTIVE_V23=true","EDZ_MIN_SEND_INTERVAL_SECONDS=3",
                              "EDZ_ACK_COMMIT_V24=false","EDZ_BOT_INTERVAL_SECONDS=2",
                              "EDZ_V2_DISK_RESERVE_GIB=20","EDZ_V2_PROCESS_HEADROOM_GIB=8"]}}
        actual=cutover.candidate_env(old)
        self.assertIn("PYTHONPATH=/app-rc24",actual)
        self.assertIn("EDZ_CLEANUP_SLICE_V19=true",actual)
        self.assertIn("UNRELATED=keep",actual)
        self.assertIn("EDZ_UPLOAD_ADAPTIVE_V23=false",actual)
        self.assertIn("EDZ_ACK_COMMIT_V24=true",actual)
        self.assertIn("EDZ_BOT_INTERVAL_SECONDS=0.5",actual)
        self.assertIn("EDZ_MIN_SEND_INTERVAL_SECONDS=3",actual)
        self.assertIn("EDZ_V2_DISK_RESERVE_GIB=20",actual)
        self.assertIn("EDZ_V2_PROCESS_HEADROOM_GIB=8",actual)
        self.assertNotIn("EDZ_UPLOAD_ADAPTIVE_V23=true",actual)
        self.assertNotIn("EDZ_ACK_COMMIT_V24=false",actual)
        self.assertEqual(len({cutover.LIVE,cutover.OLD,cutover.NEW,cutover.LEGACY,cutover.LEGACY18,cutover.LEGACY19,cutover.LEGACY20,cutover.LEGACY21,cutover.LEGACY22}),9)
        self.assertEqual(cutover.OLD,"edz-v2-production-rc23-rollback")
        self.assertEqual(cutover.LEGACY,"edz-v2-production-rc17-rollback")

    def test_preflight_rejects_legacy_restart_policy(self):
        legacy={"HostConfig":{"RestartPolicy":{"Name":"unless-stopped"}}}
        with patch.object(cutover,"inspect",return_value=legacy), \
             patch.object(cutover,"assert_layout"), \
             patch.object(cutover,"docker") as docker:
            with self.assertRaisesRegex(RuntimeError,"RC22 rollback must remain stopped"):
                cutover.preflight()
            docker.assert_not_called()
