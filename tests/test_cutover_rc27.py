"""RC27 cutover preflight tests; no Docker daemon, production data or Telegram calls."""
import contextlib
import importlib.util
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

path=Path(__file__).resolve().parents[1]/"scripts"/"cutover_rc27.py"
spec=importlib.util.spec_from_file_location("cutover_rc27",path)
cutover=importlib.util.module_from_spec(spec)
spec.loader.exec_module(cutover)


class CutoverRC27Tests(unittest.TestCase):
    def test_candidate_env_changes_only_pythonpath(self):
        original=[
            "EDZ_ACK_COMMIT_V24=true",
            "EDZ_UPLOAD_PART_KIB_V25=512",
            "EDZ_UPLOAD_METRICS_V25=true",
            "EDZ_BOT_INTERVAL_SECONDS=0.5",
            "EDZ_MIN_SEND_INTERVAL_SECONDS=3",
            "UNRELATED=preserve",
            "MULTILINE=first\nsecond",
        ]
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            actual=cutover.candidate_env({"Config":{"Env":["PYTHONPATH=/app-rc26",*original]}})
        self.assertEqual(actual,[*original,"PYTHONPATH=/app-rc27"])
        self.assertNotIn("first",output.getvalue())

    def test_exact_rc26_and_rc27_image_revisions(self):
        self.assertEqual(cutover.OLD_REV,"929f309589da8a1225dc1db6ca7d2016907fa0bb")
        self.assertEqual(cutover.REV,"3d3c630b092958cb692578ce82c59fbb7b753fc0")
        self.assertNotEqual(cutover.OLD_REV,cutover.REV)
        self.assertEqual(cutover.OLD,"edz-v2-production-rc26-rollback")
        self.assertEqual(cutover.NEW,"edz-v2-production-rc27-candidate")

    def test_all_previous_rollback_containers_are_distinct(self):
        names={
            cutover.LIVE,cutover.OLD,cutover.NEW,cutover.LEGACY25,
            cutover.LEGACY24,cutover.LEGACY23,cutover.LEGACY22,
            cutover.LEGACY21,cutover.LEGACY20,cutover.LEGACY19,
            cutover.LEGACY18,cutover.LEGACY,
        }
        self.assertEqual(len(names),12)

    def test_preflight_rejects_running_rc25_rollback(self):
        legacy={"HostConfig":{"RestartPolicy":{"Name":"unless-stopped"}}}
        with patch.object(cutover,"inspect",return_value=legacy), \
             patch.object(cutover,"assert_layout"), \
             patch.object(cutover,"docker") as docker:
            with self.assertRaisesRegex(RuntimeError,"RC25 rollback must remain stopped"):
                cutover.preflight()
            docker.assert_not_called()

    def test_preflight_verifies_exact_images_and_does_not_start_runtime(self):
        cutover.OLD_IMAGE="sha256:"+"1"*64
        cutover.NEW_IMAGE="sha256:"+"2"*64
        legacy={"HostConfig":{"RestartPolicy":{"Name":"no"}}}
        old={"Id":"old-container","Image":cutover.OLD_IMAGE,
             "Config":{"Env":["EDZ_ACK_COMMIT_V24=true"]}}
        new={"Id":"new-container","Image":cutover.NEW_IMAGE,
             "Config":{"Labels":{"org.opencontainers.image.revision":cutover.REV},
                       "WorkingDir":"/app-rc27"}}
        old_image={"Id":cutover.OLD_IMAGE,
                   "Config":{"Labels":{"org.opencontainers.image.revision":cutover.OLD_REV},
                             "WorkingDir":"/app-rc26"}}
        new_image={"Id":cutover.NEW_IMAGE,
                   "Config":{"Labels":{"org.opencontainers.image.revision":cutover.REV},
                             "WorkingDir":"/app-rc27"}}

        def fake_docker(*args):
            if args[:2]==("image","inspect") and args[2]==cutover.OLD_IMAGE:
                return json.dumps([old_image])
            if args[:2]==("image","inspect") and args[2]==cutover.NEW_IMAGE:
                return json.dumps([new_image])
            raise AssertionError("Unexpected Docker call: "+repr(args))

        inspections=[legacy]*9+[old,None,new]
        with patch.object(cutover,"inspect",side_effect=inspections), \
             patch.object(cutover,"assert_layout"), \
             patch.object(cutover,"assert_no_other_owner"), \
             patch.object(cutover.shutil,"disk_usage") as disk, \
             patch.object(cutover,"docker",side_effect=fake_docker), \
             patch.object(cutover,"validate_candidate") as validate, \
             patch.object(cutover,"status"), \
             patch.object(cutover,"create_candidate") as create:
            disk.return_value.free=30*1024**3
            cutover.preflight()
            validate.assert_called_once_with(old,new)
            create.assert_not_called()

    def test_candidate_with_wrong_source_label_is_rejected(self):
        cutover.NEW_IMAGE="sha256:"+"2"*64
        candidate={
            "Image":cutover.NEW_IMAGE,
            "State":{"Running":False,"Status":"created"},
            "Config":{
                "WorkingDir":"/app-rc27",
                "Labels":{"org.opencontainers.image.revision":cutover.OLD_REV},
                "Env":["PYTHONPATH=/app-rc27"],
                "Cmd":["python","-m","edzbot.production_runtime_v2"],
                "Entrypoint":[],
                "User":"10001:10001",
            },
            "HostConfig":{},
            "Mounts":[],
        }
        with patch.object(cutover,"assert_layout"), \
             patch.object(cutover,"candidate_env",return_value=["PYTHONPATH=/app-rc27"]), \
             patch.object(cutover,"equivalent_env",return_value=True):
            with self.assertRaisesRegex(RuntimeError,"Wrong candidate source revision"):
                cutover.validate_candidate(
                    {"Config":{"Env":["PYTHONPATH=/app-rc26"]}},
                    candidate,
                )


if __name__=="__main__":
    unittest.main()
