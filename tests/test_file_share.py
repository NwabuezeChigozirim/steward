import http.client
import importlib.util
import json
import os
import threading
import time
import unittest
from datetime import timedelta
from http.server import ThreadingHTTPServer

from helpers import ROOT, Machine

from steward import contract, exposure, miniyaml
from steward import fileshare as fs
from steward.config import ConfigError

HOST = "files.lab.example.com"


class ShareCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(json.dumps(
            {"name": "t", "role": "host", "capabilities": ["coolify", "traefik", "authelia", "file-share"]}))
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state)}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.machine.config("file-share", json.dumps({"host": HOST, "project": "p1", "max_mib": 1}))
        self.config = fs.settings()
        self.source = self.machine.home / "app.apk"
        self.source.write_bytes(b"apk bytes")

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class SettingsTest(ShareCase):
    def test_validation(self):
        for bad, fragment in (({"max_mib": 0}, "max_mib"), ({"default_days": 30, "max_days": 7}, "default_days"),
                              ({"host": "https://x"}, "host"), ({"cpus": 9}, "cpus"), ({"other": 1}, "unknown")):
            self.machine.config("file-share", json.dumps(bad))
            with self.assertRaisesRegex(ConfigError, fragment):
                fs.settings()

    def test_expiry(self):
        start = fs.now()
        self.assertEqual(fs.parse(fs.expiry(self.config, None, None, False, start)), start + timedelta(days=7))
        self.assertIsNone(fs.expiry(self.config, None, None, True, start))
        self.assertTrue(fs.expiry(self.config, None, (start + timedelta(days=3)).strftime("%Y-%m-%d"), False, start))
        for days, until, fragment in ((0, None, "--days"), (400, None, "--days"), (None, "2000-01-01", "future"),
                                      (None, "soon", "--until")):
            with self.assertRaisesRegex(ConfigError, fragment):
                fs.expiry(self.config, days, until, False, start)


class AddTest(ShareCase):
    def test_add_copies_and_hashes_the_code(self):
        record, code = fs.add(self.config, self.source, "code", "beta build", expires=None)
        stored = fs.root() / "files" / record["id"] / "app.apk"
        self.assertEqual(stored.read_bytes(), b"apk bytes")
        self.assertEqual(oct(stored.stat().st_mode & 0o777), "0o644")
        self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
        self.assertNotIn(code, fs.shares_file().read_text())
        self.assertTrue(fs.check_code(code.lower().replace("-", " "), record["code_hash"]))
        self.assertFalse(fs.check_code("AAAA-AAAA", record["code_hash"]))
        self.assertEqual(fs.link(self.config, record), f"https://{HOST}/s/{record['token']}")
        self.assertTrue(self.source.exists())

    def test_refusals(self):
        big = self.machine.home / "big.bin"
        big.write_bytes(b"x" * (1024 * 1024 + 1))
        link = self.machine.home / "link"
        link.symlink_to(self.source)
        for source, mode, name, fragment in ((big, "public", None, "limit is 1 MiB"), (link, "public", None, "symlink"),
                                             (self.machine.home, "public", None, "regular file"),
                                             (self.source, "open", None, "--mode"), (self.source, "public", "../x", "name")):
            with self.assertRaisesRegex(ConfigError, fragment):
                fs.add(self.config, source, mode, "why", name)
        with self.assertRaisesRegex(ConfigError, "--why"):
            fs.add(self.config, self.source, "public", " ")

    def test_revoke_recode_purge(self):
        record, code = fs.add(self.config, self.source, "code", "beta")
        with self.assertRaisesRegex(ConfigError, "revoke it first"):
            fs.purge(record["id"])
        new, new_code = fs.recode(record["id"])
        self.assertNotEqual(new["token"], record["token"])
        self.assertFalse(fs.check_code(code, new["code_hash"]) and code != new_code)
        fs.update(record["id"], revoked=True)
        self.assertEqual(fs.state(fs.find(record["id"])), "revoked")
        fs.purge(record["id"])
        self.assertEqual(fs.shares(), [])
        self.assertFalse((fs.root() / "files" / record["id"]).exists())

    def test_command_round_trip(self):
        added = self.machine.run("share", "add", str(self.source), "--mode", "private", "--why", "mine",
                                 extra_env=self.env)
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertIn(f"https://{HOST}/me/", added.stdout)
        share_id = fs.shares()[0]["id"]
        listed = self.machine.run("share", "list", extra_env=self.env)
        self.assertIn(share_id, listed.stdout)
        refused = self.machine.run("share", "purge", share_id, extra_env=self.env)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.machine.run("share", "revoke", share_id, extra_env=self.env).returncode, 0)
        self.assertIn("No active shares", self.machine.run("share", "list", extra_env=self.env).stdout)


class RouteTest(ShareCase):
    def test_owner_path_runs_through_the_gate(self):
        data = miniyaml.loads(fs.route(self.config))
        routers = data["http"]["routers"]
        self.assertEqual(routers["steward-files"]["middlewares"], ["steward-headers"])
        owner = routers["steward-files-owner"]
        self.assertIn("PathPrefix(`/me`)", owner["rule"])
        self.assertEqual(owner["middlewares"], ["steward-gate@file", "steward-headers"])
        self.assertGreater(owner["priority"], routers["steward-files"]["priority"])
        routes = [exposure._route(n, "file:x", r["rule"], r["entryPoints"], r.get("middlewares", []), r["priority"],
                                  r["service"]) for n, r in routers.items()]
        declared = {"ports": [], "hosts": [{"host": HOST, "class": "public", "why": "x", "owner": "o", "until": None,
                                            "open_paths": [], "private_paths": ["/me"], "headers": True}],
                    "gate": "steward-gate", "gate_paths": [], "gate_login_host": None, "tailnet": "steward-tailnet",
                    "headers": "steward-headers"}
        self.assertEqual(exposure.evaluate(declared, routes, fs.now().date()), [])


class ServerTest(ShareCase):
    def setUp(self):
        super().setUp()
        os.environ["DATA"] = str(fs.root())
        os.environ["OWNER"] = "operator"
        os.environ["HOST"] = HOST
        spec = importlib.util.spec_from_file_location("share_server", ROOT / "catalog" / "file-share" / "server" / "server.py")
        self.server_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server_module)
        self.public, _ = fs.add(self.config, self.source, "public", "p")
        self.coded, self.code = fs.add(self.config, self.source, "code", "c")
        self.private, _ = fs.add(self.config, self.source, "private", "m")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self.server_module.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for key in ("DATA", "OWNER", "HOST"):
            os.environ.pop(key, None)
        super().tearDown()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=10)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()

    def test_public_link_downloads_and_is_counted(self):
        status, headers, body = self.request("GET", f"/s/{self.public['token']}")
        self.assertEqual((status, body), (200, b"apk bytes"))
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertEqual(headers["Content-Type"], "application/vnd.android.package-archive")
        for _ in range(50):  # the server logs a download after the last byte is sent
            if fs.counts():
                break
            time.sleep(0.05)
        self.assertEqual(fs.counts(), {self.public["id"]: 1})
        self.assertEqual(self.request("GET", "/s/nonexistent-token-123")[0], 404)

    def test_code_link_needs_the_code_and_limits_guesses(self):
        path = f"/s/{self.coded['token']}"
        status, _, body = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertIn(b"enter the code", body)
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.request("POST", path, "code=AAAA-AAAA", form)[0], 403)
        status, headers, _ = self.request("POST", path, f"code={self.code}", form)
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"].split(";")[0]
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertEqual(self.request("GET", path, headers={"Cookie": cookie})[2], b"apk bytes")
        for _ in range(4):
            self.request("POST", path, "code=BBBB-BBBB", form)
        self.assertEqual(self.request("POST", path, f"code={self.code}", form)[0], 429)

    def test_owner_pages_need_the_gate_header(self):
        gate = {"X-Forwarded-Host": HOST, "X-Forwarded-Proto": "https"}
        self.assertEqual(self.request("GET", "/me/")[0], 401)
        self.assertEqual(self.request("GET", "/me/", headers={**gate, "Remote-User": "someone"})[0], 401)
        for other in ({"X-Forwarded-Host": "x.sslip.io", "X-Forwarded-Proto": "http"},
                      {"X-Forwarded-Host": HOST, "X-Forwarded-Proto": "http"}, {}):
            self.assertEqual(self.request("GET", "/me/", headers={**other, "Remote-User": "operator"})[0], 401)
        status, _, body = self.request("GET", "/me/", headers={**gate, "Remote-User": "operator"})
        self.assertEqual(status, 200)
        self.assertIn(self.private["id"].encode(), body)
        self.assertEqual(self.request("GET", f"/me/{self.private['id']}", headers={**gate, "Remote-User": "operator"})[2],
                         b"apk bytes")
        self.assertEqual(self.request("GET", f"/s/{self.private['token']}")[0], 404)

    def test_revoked_and_expired_links_are_gone(self):
        fs.update(self.public["id"], revoked=True)
        self.assertEqual(self.request("GET", f"/s/{self.public['token']}")[0], 410)
        fs.update(self.coded["id"], expires=fs.stamp(fs.now() - timedelta(minutes=1)))
        self.assertEqual(self.request("GET", f"/s/{self.coded['token']}")[0], 410)


class ContractTest(unittest.TestCase):
    def test_capability_passes_the_contract(self):
        self.assertEqual(contract.folder_problems(ROOT / "catalog" / "file-share"), [])


if __name__ == "__main__":
    unittest.main()
