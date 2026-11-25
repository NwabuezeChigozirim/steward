import json
import os
import time
import unittest
from datetime import date

from helpers import Machine

from steward import EXIT_USAGE, exposure
from steward import artifacts as af
from steward.config import ConfigError

HOST = "library.example.com"


class ArtifactCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(
            json.dumps({"name": "t", "role": "host", "capabilities": ["artifact-delivery"]}))
        self.library = self.machine.workspaces / "library"
        self.dynamic = self.machine.state.parent / "dynamic"
        self.dynamic.mkdir()
        self.machine.config("artifacts", json.dumps({"library": str(self.library), "url": f"https://{HOST}",
                                                     "share_service": "https-0-lib@docker"}))
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_TRAEFIK_DYNAMIC": str(self.dynamic), "STEWARD_WORKSPACES": str(self.machine.workspaces)}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.source = self.machine.home / "app.apk"
        self.source.write_bytes(b"apk bytes")
        self.config = af.settings()

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class PublishTest(ArtifactCase):
    def test_settings(self):
        for bad, fragment in (({"url": "http://x"}, "https"), ({"default_days": 0}, "default_days"),
                              ({"share_service": "nope"}, "share_service"), ({"library": "rel"}, "absolute")):
            self.machine.config("artifacts", json.dumps(bad))
            with self.assertRaisesRegex(ConfigError, fragment):
                af.settings()

    def test_publish_records_and_never_replaces(self):
        record = af.publish(self.config, "shop", self.source, "app.apk", "test build", 7, today=date(2026, 1, 1))
        target = self.library / "shop" / "app.apk"
        self.assertEqual(target.read_bytes(), b"apk bytes")
        self.assertEqual(oct(target.stat().st_mode & 0o777), "0o644")
        self.assertEqual(record["expires"], "2026-01-08")
        self.assertEqual(len(record["sha256"]), 64)
        self.assertEqual(af.find("shop/app.apk")["why"], "test build")
        with self.assertRaisesRegex(ConfigError, "already published"):
            af.publish(self.config, "shop", self.source, "app.apk", "again", 7)
        for project, name in (("Shop", "x"), ("shop", ".hidden"), ("shop", "a/b"), ("shop", "_share")):
            with self.assertRaises(ConfigError):
                af.publish(self.config, project, self.source, name, "x", 7)
        link = self.machine.home / "link.apk"
        link.symlink_to(self.source)
        with self.assertRaisesRegex(ConfigError, "symlink"):
            af.publish(self.config, "shop", link, "link.apk", "x", 7)

    def test_expiry_adopt_extend_remove(self):
        af.publish(self.config, "shop", self.source, "old.apk", "old build", 1, today=date(2026, 1, 1))
        af.publish(self.config, "shop", self.source, "kept.apk", "release", None)
        self.assertEqual([r["name"] for r in af.expired(date(2026, 1, 5))], ["old.apk"])
        (self.library / "shop" / "stray.zip").write_text("x")
        self.assertEqual([p.name for p in af.unrecorded(self.config)], ["stray.zip"])
        af.adopt(self.config, "shop/stray.zip", "found in the library", 30)
        self.assertEqual(af.unrecorded(self.config), [])
        af.extend("shop/old.apk", 30, today=date(2026, 1, 5))
        self.assertEqual(af.expired(date(2026, 1, 5)), [])
        af.remove(self.config, "shop/old.apk")
        self.assertFalse((self.library / "shop" / "old.apk").exists())
        with self.assertRaisesRegex(ConfigError, "no publish record"):
            af.find("shop/old.apk")

    def test_cli(self):
        published = self.machine.run("artifact", "publish", "shop", str(self.source), "--why", "test", "--days", "3",
                                     extra_env=self.env)
        self.assertEqual(published.returncode, 0, published.stderr)
        self.assertIn(f"https://{HOST}/shop/app.apk", published.stdout)
        self.assertIn("shop/app.apk", self.machine.run("artifact", "list", extra_env=self.env).stdout)
        no_approval = self.machine.run("artifact", "share", "shop/app.apk", "--for", "24h", extra_env=self.env)
        self.assertEqual(no_approval.returncode, EXIT_USAGE)
        dry = self.machine.run("artifact", "share", "shop/app.apk", "--for", "24h", "--operator-approved", "yes",
                               "--dry-run", extra_env=self.env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(list(self.dynamic.iterdir()), [])


class ShareTest(ArtifactCase):
    def setUp(self):
        super().setUp()
        af.publish(self.config, "shop", self.source, "app.apk", "test build", 7)
        self.machine.config("exposure", json.dumps({"hosts": [
            {"host": HOST, "class": "private", "why": "library", "owner": "operator"}]}))

    def problems(self):
        routes, _ = exposure.routes_from_files(self.dynamic)
        gated = exposure.Route("https-0-lib", "container:lib", [HOST], [], ["https"], ["authentik-forward-auth@file"], 0)
        return exposure.evaluate(exposure.load(), [gated, *routes], date.today())

    def test_share_opens_exactly_one_folder_until_it_expires(self):
        entry = af.share(self.config, "shop/app.apk", 24)
        linked = self.library / "_share" / entry["token"] / "app.apk"
        self.assertEqual(linked.stat().st_ino, (self.library / "shop" / "app.apk").stat().st_ino)
        route = af.route_file(entry["token"]).read_text()
        self.assertIn(f"Host(`{HOST}`) && PathPrefix(`/_share/{entry['token']}/`)", route)
        self.assertNotIn("authentik", route)
        self.assertEqual(self.problems(), [])
        self.assertEqual(af.leftover_shares(self.config), [])
        later = time.time() + 25 * 3600
        self.assertEqual(af.active_share_paths(later), [])
        self.assertEqual([s["token"] for s in af.expire_shares(self.config, now=later)], [entry["token"]])
        self.assertFalse(linked.exists())
        self.assertFalse(af.route_file(entry["token"]).exists())
        self.assertTrue((self.library / "shop" / "app.apk").exists())

    def test_expired_share_route_is_flagged_by_exposure(self):
        entry = af.share(self.config, "shop/app.apk", 1)
        data = json.loads(af.shares_file().read_text())
        data[0]["expires"] = time.time() - 60
        af.shares_file().write_text(json.dumps(data))
        self.assertTrue(any("without the login gate" in p[1] for p in self.problems()))
        result = self.machine.run("doctor", "share-links", extra_env=self.env)
        self.assertIn("past its expiry", result.stdout)
        self.assertIn(entry["token"], result.stdout)

    def test_limits_and_leftovers(self):
        with self.assertRaisesRegex(ConfigError, "1 to 168 hours"):
            af.share(self.config, "shop/app.apk", 500)
        (self.library / "_share" / "stray").mkdir(parents=True)
        (self.dynamic / "steward-share-stray.yaml").write_text("http: {}\n")
        self.assertEqual(len(af.leftover_shares(self.config)), 2)

    def test_remove_closes_its_shares(self):
        entry = af.share(self.config, "shop/app.apk", 24)
        af.remove(self.config, "shop/app.apk")
        self.assertEqual(af.shares(), [])
        self.assertFalse(af.route_file(entry["token"]).exists())


if __name__ == "__main__":
    unittest.main()
