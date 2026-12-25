import json
import os
import time
import unittest
from unittest import mock

from helpers import Machine

from steward import updates as up
from steward import updating as ug


def item(kind, name, current="1.0.0", latest="1.0.1", level="patch", decision="auto"):
    return {"id": f"{kind}:{name}", "kind": kind, "name": name, "current": current, "latest": latest, "level": level,
            "decision": decision, "how": "", "since": "2026-12-18T00:00:00+00:00"}


class Fake(ug.Batch):
    log = []
    fail_verify = False
    fail_prepare = False
    fail_rollback = False

    def prepare(self):
        if Fake.fail_prepare:
            raise ug.Failed("cannot save")
        Fake.log.append("prepare")

    def apply(self):
        Fake.log.append("apply")

    def verify(self):
        Fake.log.append("verify")
        if Fake.fail_verify:
            raise ug.Failed("version did not change")

    def rollback(self):
        Fake.log.append("rollback")
        if Fake.fail_rollback:
            raise ug.Failed("old version gone")


HEALTHY = {"failed": [], "running": ["app", "coolify"], "troubled": []}


class UpdatingCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        patch = mock.patch.dict(os.environ, {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                                             "STEWARD_ADMIN_HOME": str(self.machine.home),
                                             "STEWARD_BACKUPS": str(self.machine.backups)})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.machine.close)
        (self.machine.etc / "config").mkdir(parents=True, exist_ok=True)
        Fake.log, Fake.fail_verify, Fake.fail_prepare, Fake.fail_rollback = [], False, False, False
        kinds = mock.patch.dict(ug.KINDS, {k: Fake for k in ug.KINDS})
        kinds.start()
        self.addCleanup(kinds.stop)


class BatchTest(UpdatingCase):
    def test_order_and_grouping(self):
        items = [item("platform", "coolify"), item("apt", "docker-ce"), item("apt", "gnupg"), item("npm", "a"),
                 item("npm", "b"), item("apt", "containerd.io"), item("steward", "steward"), item("platform", "authelia")]
        self.assertEqual([(p, [i["name"] for i in group]) for p, group in ug.batches(items)],
                         [("steward", ["steward"]), ("npm", ["a"]), ("npm", ["b"]), ("apt", ["gnupg"]),
                          ("docker", ["docker-ce", "containerd.io"]), ("authelia", ["authelia"]), ("coolify", ["coolify"])])

    def test_a_good_update_is_installed(self):
        outcomes = ug.run_batch("npm", [item("npm", "a")], "20261218T030000Z", look=lambda: HEALTHY, settle_seconds=0)
        self.assertEqual(outcomes, [{"id": "npm:a", "result": "installed", "from": "1.0.0", "to": "1.0.1"}])
        self.assertEqual(Fake.log, ["prepare", "apply", "verify"])
        self.assertTrue((self.machine.backups / "updates" / "npm" / "20261218T030000Z").is_dir())

    def test_a_failed_update_is_rolled_back_and_held(self):
        Fake.fail_verify = True
        outcomes = ug.run_batch("npm", [item("npm", "a")], "s", look=lambda: HEALTHY, settle_seconds=0)
        self.assertEqual(outcomes[0]["result"], "failed")
        self.assertEqual(outcomes[0]["undo"], "rolled back")
        self.assertEqual(Fake.log, ["prepare", "apply", "verify", "rollback"])
        hold = up.settings()["hold"]["npm:a"]
        self.assertEqual(hold["version"], "1.0.1")
        self.assertIn("version did not change", hold["why"])
        self.assertEqual(up.decide(item("npm", "a"), up.settings()), "held")
        self.assertEqual(up.decide(item("npm", "a", latest="1.0.2"), up.settings()), "auto")

    def test_a_container_that_stops_fails_the_update(self):
        states = iter([HEALTHY, {**HEALTHY, "running": ["coolify"]}, HEALTHY])
        outcomes = ug.run_batch("docker", [item("apt", "docker-ce")], "s", look=lambda: next(states), settle_seconds=0)
        self.assertIn("container app stopped", outcomes[0]["why"])
        self.assertIn("rollback", Fake.log)

    def test_only_containers_that_docker_restarts_count(self):
        """2026-12-21: four toolbox runs ended during the nightly update, and Docker was rolled back for it."""
        policies = {"app": "false unless-stopped\n", "db": "false always\n", "agitated_leakey": "true no\n",
                    "one-off": "false no\n", "gone": "", "unset": "false \n"}

        def fake(command, *_args, **_kwargs):
            return "\n".join(policies) if command[1] == "ps" else policies[command[-1]]
        with mock.patch.object(ug, "sh", fake):
            self.assertEqual(ug.lasting_containers(), ["app", "db"])

    def test_no_way_back_means_no_update(self):
        Fake.fail_prepare = True
        outcomes = ug.run_batch("npm", [item("npm", "a")], "s", look=lambda: HEALTHY, settle_seconds=0)
        self.assertEqual(outcomes[0]["result"], "skipped")
        self.assertEqual(Fake.log, [])

    def test_a_failed_rollback_is_said_loudly(self):
        Fake.fail_verify = Fake.fail_rollback = True
        outcomes = ug.run_batch("npm", [item("npm", "a")], "s", look=lambda: HEALTHY, settle_seconds=0)
        self.assertIn("ROLLBACK FAILED", outcomes[0]["undo"])


class SpaceTest(UpdatingCase):
    def test_two_per_part_two_weeks_and_a_cap(self):
        root = self.machine.backups / "updates"
        now = time.time()
        for part, ages in (("coolify", (1, 3, 5)), ("apt", (1, 20))):
            for age in ages:
                run = root / part / f"run{age}"
                run.mkdir(parents=True)
                (run / "file").write_bytes(b"x" * 10)
                os.utime(run, (now - age * 86400, now - age * 86400))
        removed = ug.prune(now)
        self.assertEqual(sorted(p.name for p in removed), ["run20", "run5"])
        self.assertEqual(sorted(p.name for p in (root / "coolify").iterdir()), ["run1", "run3"])
        with mock.patch.object(ug, "CAP_BYTES", 15):
            ug.prune(now)
        left = sorted(p.parent.name + "/" + p.name for p in root.glob("*/*"))
        self.assertEqual(len(left), 1, left)


class RunTest(UpdatingCase):
    def found(self, items):
        return lambda: {"checked": "2026-12-18T03:00:00+00:00", "items": items, "errors": {}}

    def test_only_auto_updates_run_at_night_and_majors_need_the_operator(self):
        items = [item("npm", "a"), item("npm", "big", "1.0.0", "2.0.0", "major", "ask"), item("recipe", "x", decision="ask")]
        with mock.patch.object(up, "check", self.found(items)):
            self.assertEqual(ug.run(dry_run=True)["plan"], [("npm", ["npm:a"])])
            with self.assertRaisesRegex(Exception, "operator-approved"):
                ug.run(["npm:big"], dry_run=True)
            self.assertEqual(ug.run(["npm:big"], dry_run=True, approved="yes, go")["plan"], [("npm", ["npm:big"])])
            with self.assertRaisesRegex(Exception, "change in files"):
                ug.run(["recipe:x"], dry_run=True, approved="yes")

    def test_a_full_disk_skips_everything(self):
        with mock.patch.object(up, "check", self.found([item("npm", "a")])), \
                mock.patch.object(ug, "free_ratio", return_value=0.05), \
                mock.patch.object(ug, "commit_settings", return_value=""):
            report = ug.run()
        self.assertEqual(report["outcomes"][0]["result"], "skipped")
        self.assertEqual(Fake.log, [])
        self.assertEqual(ug.last_run()["started"], report["started"])

    def test_the_run_records_and_commits(self):
        with mock.patch.object(up, "check", self.found([item("npm", "a")])), \
                mock.patch.object(ug, "free_ratio", return_value=0.5), \
                mock.patch.object(ug, "snapshot", return_value=HEALTHY), \
                mock.patch.object(ug, "settle", return_value=[]), \
                mock.patch.object(ug, "commit_settings", return_value="") as committed:
            report = ug.run()
        self.assertEqual(report["outcomes"][0]["result"], "installed")
        self.assertIn("1 installed", committed.call_args.args[0])


class UnpackTest(UpdatingCase):
    def test_single_file_archives(self):
        import bz2
        archive = self.machine.home / "tool_1.0_linux.bz2"
        archive.write_bytes(bz2.compress(b"#!/bin/sh\n"))
        target = self.machine.home / "out"
        target.mkdir()
        ug.unpack(archive, target)
        self.assertEqual((target / "tool_1.0_linux").read_bytes(), b"#!/bin/sh\n")


if __name__ == "__main__":
    unittest.main()
