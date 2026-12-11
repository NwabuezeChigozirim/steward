import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from helpers import Machine

from steward import EXIT_USAGE
from steward import platform as pf
from steward.config import ConfigError

SECRET = "never-shown-0b5e"
CAPABILITIES = ["coolify", "traefik", "authelia", "private-web"]


class FakeCoolify(BaseHTTPRequestHandler):
    """Answers like Coolify's API, with secret fields in every record."""
    apps = {}
    calls = []
    statuses = []

    def log_message(self, *args):
        pass

    def answer(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.calls.append(("GET", self.path, self.headers.get("Authorization")))
        if self.path == "/api/v1/applications":
            self.answer(list(self.apps.values()))
        elif self.path.endswith("/storages"):
            self.answer({"persistent_storages": [], "file_storages": [
                {"uuid": "s1", "mount_path": "/config", "fs_path": "/srv/x", "is_directory": True,
                 "content": SECRET, "resource_id": 3}]})
        elif self.path.startswith("/api/v1/applications/"):
            self.answer(self.apps[self.path.rsplit("/", 1)[1]])
        elif self.path.startswith("/api/v1/deployments/"):
            self.answer({"status": self.statuses.pop(0) if self.statuses else "finished", "logs": SECRET})
        elif self.path.startswith("/api/v1/deploy"):
            self.send_response(405)  # Coolify 4.7: deploying is a POST
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(("POST", self.path, body))
        if self.path == "/api/v1/deploy" and body.get("uuid") and body.get("force") is False:
            self.answer({"deployments": [{"deployment_uuid": "d1", "message": "queued",
                                          "manual_webhook_secret_github": SECRET}]})
        else:
            self.send_response(404)
            self.end_headers()

    def do_PATCH(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(("PATCH", self.path, body))
        self.apps[self.path.rsplit("/", 1)[1]].update(body)
        self.answer({"uuid": self.path.rsplit("/", 1)[1]})


class PlatformCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(
            json.dumps({"name": "t", "role": "host", "capabilities": CAPABILITIES}))
        self.dynamic = self.machine.state.parent / "dynamic"
        self.dynamic.mkdir()
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_TRAEFIK_DYNAMIC": str(self.dynamic)}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class SettingsTest(PlatformCase):
    def test_defaults_and_validation(self):
        self.assertEqual(pf.settings()["proxy_container"], "coolify-proxy")
        for bad, fragment in (({"pins": {"nginx": "1"}}, "pins"), ({"pins": {"authentik": "1"}}, "pins"),
                              ({"coolify_token": "/etc/token"}, "secrets home"), ({"extra": 1}, "unknown keys")):
            self.machine.config("platform", json.dumps(bad))
            with self.assertRaisesRegex(ConfigError, fragment):
                pf.settings()

    def test_missing_token_is_a_clear_error(self):
        with self.assertRaisesRegex(ConfigError, "cannot read the Coolify API token"):
            pf.Coolify(pf.settings())

    def test_project_zone_is_a_hostname(self):
        self.machine.config("platform", json.dumps({"project_zone": "Lab.Example.COM"}))
        self.assertEqual(pf.settings()["project_zone"], "lab.example.com")
        for bad in ("*.example.com", "https://lab.example.com", "lab.example.com/app", "example", "", 1):
            self.machine.config("platform", json.dumps({"project_zone": bad}))
            with self.assertRaisesRegex(ConfigError, "project_zone"):
                pf.settings()

    def test_project_host_stays_under_the_zone(self):
        self.assertEqual(pf.project_host("lab.example.com", "Shop.lab.example.com"), "shop.lab.example.com")
        self.assertEqual(pf.project_host("Lab.Example.COM", "shop.lab.example.com"), "shop.lab.example.com")
        self.assertEqual(pf.project_host(None, " app.example.com "), "app.example.com")
        for host in ("shop.example.com", "lab.example.com", "a.b.lab.example.com", "https://shop.lab.example.com",
                     "*.lab.example.com"):
            with self.assertRaisesRegex(ConfigError, "project zone"):
                pf.project_host("lab.example.com", host)


class AppCreateTest(PlatformCase):
    def create(self, host: str):
        return self.machine.run(
            "app", "create", "shop", "--image", "example/shop", "--tag", "1", "--port", "8080", "--host", host,
            "--class", "private", "--project", "p", "--environment", "production", "--cpus", "0.5",
            "--memory-mib", "256", "--why", "the shop", "--operator-approved", "test", "--dry-run",
            extra_env=self.env)

    def test_dry_run_uses_one_short_name_under_the_zone(self):
        self.machine.config("platform", json.dumps({"project_zone": "lab.example.com"}))
        good = self.create("Shop.lab.example.com")
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn("shop.lab.example.com", good.stdout)
        self.assertNotIn("Shop.lab.example.com", good.stdout)
        self.assertIn("no automatic hostname", good.stdout)
        bad = self.create("shop.example.com")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("<name>.lab.example.com", bad.stderr)
        self.assertIn("Do not buy a domain", bad.stderr)
        self.assertIn("wildcard is already in DNS", bad.stderr)

    def test_dry_run_without_a_zone_keeps_the_given_host(self):
        result = self.create("app.example.com")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("app.example.com", result.stdout)


class CoolifyApiTest(PlatformCase):
    def setUp(self):
        super().setUp()
        FakeCoolify.apps = {"a1": {"uuid": "a1", "name": "shop", "docker_registry_image_tag": "1.0",
                                   "fqdn": None, "http_basic_auth_password": SECRET, "private_key_id": 7,
                                   "manual_webhook_secret_gitlab": SECRET}}
        FakeCoolify.calls, FakeCoolify.statuses = [], []
        self.server = HTTPServer(("127.0.0.1", 0), FakeCoolify)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        secrets = self.machine.state / "secrets"
        secrets.mkdir(parents=True)
        (secrets / "coolify-api.token").write_text("token-value\n")
        self.machine.config("platform", json.dumps({"coolify_api": f"http://127.0.0.1:{self.server.server_port}/api/v1"}))
        self.api = pf.Coolify(pf.settings())

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def test_secret_fields_never_surface(self):
        everything = json.dumps([self.api.applications(), self.api.application("a1"),
                                 self.api.deploy("a1"), self.api.deployment_status("d1")])
        self.assertNotIn(SECRET, everything)
        self.assertNotIn("private_key_id", everything)
        self.assertEqual(self.api.applications()[0]["name"], "shop")
        self.assertEqual(FakeCoolify.calls[0][2], "Bearer token-value")

    def test_storage_listing_keeps_paths_and_drops_content(self):
        result = self.api.request("GET", "/applications/a1/storages")
        self.assertEqual(result["file_storages"], [{"uuid": "s1", "mount_path": "/config", "fs_path": "/srv/x",
                                                    "is_directory": True}])
        self.assertNotIn(SECRET, json.dumps(result))

    def test_deploy_success(self):
        ok, steps = pf.deploy_with_rollback(self.api, "a1", "1.1", lambda app: [])
        self.assertTrue(ok, steps)
        self.assertEqual(FakeCoolify.apps["a1"]["docker_registry_image_tag"], "1.1")

    def test_failed_check_rolls_back(self):
        results = [["no running container"], []]
        ok, steps = pf.deploy_with_rollback(self.api, "a1", "1.1", lambda app: results.pop(0))
        self.assertFalse(ok)
        self.assertEqual(FakeCoolify.apps["a1"]["docker_registry_image_tag"], "1.0")
        self.assertIn("rolled back to 1.0: deployment finished", steps[-1])
        self.assertNotIn("CHECK BY HAND", steps[-1])

    def test_failed_deployment_rolls_back_and_flags_a_failed_rollback(self):
        FakeCoolify.statuses = ["failed", "failed"]
        ok, steps = pf.deploy_with_rollback(self.api, "a1", "1.1", lambda app: [])
        self.assertFalse(ok)
        self.assertIn("deployment failed", steps[1])
        self.assertIn("CHECK BY HAND", steps[-1])


class LabelsTest(PlatformCase):
    def test_labels_gate_every_https_router(self):
        text = pf.private_web_labels("u1", "app.example.com", 3000)
        lines = text.splitlines()
        self.assertEqual(len(lines), 16)
        self.assertIn("traefik.http.routers.https-0-u1.middlewares=gzip,steward-gate@file", lines)
        self.assertIn("traefik.http.services.https-0-u1.loadbalancer.server.port=3000", lines)
        self.assertFalse(any("authentik" in line or "outpost" in line for line in lines))
        https_routers = {l.split(".")[3] for l in lines if ".entryPoints=https" in l}
        for router in https_routers:
            self.assertIn(f"traefik.http.routers.{router}.middlewares=gzip,steward-gate@file", lines)

    def test_command_prints_them(self):
        result = self.machine.run("private-web", "labels", "u1", "app.example.com", "3000", extra_env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, pf.private_web_labels("u1", "app.example.com", 3000))
        self.assertEqual(self.machine.run("private-web", "labels", "u1", extra_env=self.env).returncode, EXIT_USAGE)


class RouteTest(PlatformCase):
    def write(self, text):
        path = self.machine.state.parent / "route.yaml"
        path.write_text(text)
        return str(path)

    def test_dry_run_and_validation(self):
        good = self.write("http:\n  routers:\n    shop:\n      rule: Host(`shop.example.com`)\n      service: shop\n")
        result = self.machine.run("route", "apply", "shop", good, "--dry-run", extra_env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("steward-route-shop.yaml", result.stdout)
        self.assertFalse((self.dynamic / "steward-route-shop.yaml").exists())
        refused = self.machine.run("route", "apply", "shop", good, extra_env=self.env)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("--operator-approved", refused.stderr)
        bad = self.write("entryPoints:\n  web: {}\n")
        self.assertIn("only http, tcp or udp", self.machine.run("route", "apply", "shop", bad, "--dry-run",
                                                                extra_env=self.env).stderr)
        self.assertEqual(self.machine.run("route", "apply", "Shop!", good, extra_env=self.env).returncode, EXIT_USAGE)
        self.assertIn("no Steward route", self.machine.run("route", "remove", "shop", "--dry-run",
                                                           extra_env=self.env).stderr)

    def test_list_shows_only_steward_routes(self):
        (self.dynamic / "steward-route-shop.yaml").write_text("http: {}\n")
        (self.dynamic / "coolify.yaml").write_text("http: {}\n")
        result = self.machine.run("route", "list", extra_env=self.env)
        self.assertEqual(result.stdout.split(), ["shop"])


class AccessLogTest(PlatformCase):
    def setUp(self):
        super().setUp()
        self.proxy = self.machine.state.parent / "proxy"
        self.proxy.mkdir()
        self.compose = self.proxy / "docker-compose.yml"
        self.compose.write_text("services:\n  traefik:\n    command:\n      - '--api.dashboard=true'\n")
        self.machine.config("platform", json.dumps({"proxy_compose": str(self.compose)}))
        self.machine.config("exposure", json.dumps({"hosts": [
            {"host": "admin.example.com", "class": "private", "why": "panel", "owner": "operator"},
            {"host": "www.example.com", "class": "public", "why": "site", "owner": "operator"}]}))

    def test_collect_keeps_only_private_hosts(self):
        (self.proxy / "access.log").write_text("".join(json.dumps(r) + "\n" for r in (
            {"RequestHost": "admin.example.com", "ClientHost": "192.0.2.4"},
            {"RequestHost": "www.example.com:443", "ClientHost": "192.0.2.5"},
            {"RequestHost": "ADMIN.example.com:443", "ClientHost": "192.0.2.6"})) + "not json\n")
        result = self.machine.run("access-log", "collect", extra_env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        kept = list((self.machine.state / "platform" / "access").glob("*.jsonl"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(oct(kept[0].stat().st_mode & 0o777), "0o600")
        self.assertEqual([json.loads(l)["ClientHost"] for l in kept[0].read_text().splitlines()],
                         ["192.0.2.4", "192.0.2.6"])
        self.assertEqual((self.proxy / "access.log").read_text(), "")

    def test_enable_needs_approval_and_dry_run_changes_nothing(self):
        before = self.compose.read_text()
        result = self.machine.run("access-log", "enable", "--dry-run", extra_env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.compose.read_text(), before)
        refused = self.machine.run("access-log", "enable", extra_env=self.env)
        self.assertIn("--operator-approved", refused.stderr)


class GateTest(PlatformCase):
    def test_status_and_validation(self):
        self.assertIn("No host", self.machine.run("gate", "status", extra_env=self.env).stdout)
        (self.dynamic / "steward-breakglass-app-example-com.yaml").write_text("http: {}\n")
        self.assertIn("OPEN", self.machine.run("gate", "status", extra_env=self.env).stdout)
        refused = self.machine.run("gate", "open", "app.example.com", "--for", "30m", extra_env=self.env)
        self.assertIn("--operator-approved", refused.stderr)
        too_long = self.machine.run("gate", "open", "app.example.com", "--for", "9h", "--operator-approved", "yes",
                                    extra_env=self.env)
        self.assertIn("up to 4 hours", too_long.stderr)


class ManifestTest(unittest.TestCase):
    def test_private_web_requires_the_platform(self):
        root = Path(__file__).resolve().parents[1] / "catalog"
        manifest = json.loads((root / "private-web" / "capability.json").read_text())
        self.assertEqual(manifest["requires"], ["coolify", "traefik", "authelia"])
        for name in CAPABILITIES:
            dry = __import__("subprocess").run([str(root / name / "uninstall"), "--dry-run"], capture_output=True,
                                               text=True)
            self.assertEqual(dry.returncode, 0, dry.stderr)


if __name__ == "__main__":
    unittest.main()
