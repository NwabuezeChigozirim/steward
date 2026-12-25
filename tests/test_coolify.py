"""Coolify install decisions: HTTP MCP, the exact pin, one token, and the operator steps."""

import http.server
import json
import os
import stat
import subprocess
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path

from helpers import ROOT, Machine

from steward import agents, coolify, render
from steward import platform as pf
from steward.config import ConfigError


class DecisionTest(unittest.TestCase):
    def test_pin_is_exact_and_latest_is_refused(self):
        self.assertEqual(coolify.parse_pin("4.7.6"), "4.7.6")
        for bad in ("latest", "v4.7.6", "4.7", ""):
            with self.assertRaises(ConfigError):
                coolify.parse_pin(bad)

    def test_installer_env_keeps_auto_update_off(self):
        self.assertEqual(coolify.installer_env({"PATH": "/usr/bin"})["AUTOUPDATE"], "false")
        self.assertIn("4.7.6", " ".join(["bash", "install.sh", "4.7.6"]))
        self.assertTrue(coolify.script_ok(b"#!/bin/bash\ninstall_docker\ncdn.coollabs.io/coolify\n"))
        self.assertFalse(coolify.script_ok(b"#!/bin/bash\necho latest\n"))

    def test_allowed_ips_are_empty_for_the_public_admin_host(self):
        self.assertFalse(coolify.allowed_ips_bad(None))
        self.assertFalse(coolify.allowed_ips_bad(""))
        self.assertFalse(coolify.allowed_ips_bad("   "))
        self.assertTrue(coolify.allowed_ips_bad("127.0.0.1,::1,100.64.0.0/10"))
        self.assertTrue(coolify.allowed_ips_bad("0.0.0.0/0"))
        self.assertEqual(pf.DEFAULT_ALLOWED_IPS, [])

    def test_fresh_install_lists_the_operator_steps(self):
        state = coolify.blank_state(pin="4.7.6", root=False, running=None)
        steps = coolify.missing_steps(state, assume_unseen=True)
        for key in ("install", "admin", "two_factor", "mcp", "token", "project"):
            self.assertIn(coolify.FIX[key], steps)
        self.assertIn("root", coolify.FIX["token"])
        self.assertIn("read:sensitive", coolify.FIX["token"])
        self.assertIn("delete", coolify.FIX["token"])
        self.assertIn(coolify.RECOVERY, coolify.FIX["token"])
        self.assertIn("coolify-api.token", coolify.FIX["token"])
        rooted = coolify.blank_state(pin="4.7.6", root=True, running=None)
        self.assertEqual(coolify.blockers(rooted), [])
        self.assertIn(coolify.FIX["admin"], coolify.missing_steps(rooted, assume_unseen=True))

    def test_doctor_uses_the_same_fixes(self):
        state = coolify.blank_state(
            pin="4.7.6", running="4.7.6", installed=True, db_up=True, users=0, mcp_enabled=False,
            team_mcp_off=True, projects=0, token_file=False, agents_json=False, docker_note=False,
            allowed_ips_bad=True, root=True)
        fixes = [item["fix"] for item in coolify.doctor_findings(state)]
        for key in ("admin", "two_factor", "mcp", "token", "project", "allowed_ips", "docker_note", "agents"):
            self.assertIn(coolify.FIX[key], fixes)
        steps = coolify.missing_steps(state)
        for fix in fixes:
            self.assertIn(fix, steps)

    def test_near_expiry_warns_and_a_far_date_does_not(self):
        saved = os.environ.get("STEWARD_TODAY")
        os.environ["STEWARD_TODAY"] = "2026-11-25"
        try:
            known, near, problem = coolify.expiry_status(date(2026, 12, 1))
            self.assertEqual((known, near), (True, True))
            self.assertIn("2026-12-01", problem)
            known, near, _problem = coolify.expiry_status(date(2027, 6, 1))
            self.assertEqual((known, near), (True, False))
        finally:
            if saved is None:
                os.environ.pop("STEWARD_TODAY", None)
            else:
                os.environ["STEWARD_TODAY"] = saved
        self.assertIsNone(coolify.note_expiry("no date here"))
        self.assertEqual(coolify.note_expiry("expires: 2026-12-09"), date(2026, 12, 9))
        state = coolify.blank_state(
            pin="4.7.6", running="4.7.6", installed=True, db_up=True, users=1, mcp_enabled=True, projects=1,
            token_file=True, token_indexed=True, expiry_known=True, expiry_near=True,
            expiry_problem="expires on 2026-12-01 (within 14 days)", agents_json=True, mcp_entry_ok=True,
            docker_note=True, root=True)
        self.assertIn(coolify.FIX["expiry"], coolify.missing_steps(state))

    def test_ready_machine_has_no_steps(self):
        state = coolify.blank_state(
            pin="4.7.6", running="4.7.6", installed=True, db_up=True, users=1, mcp_enabled=True, projects=1,
            token_file=True, token_indexed=True, expiry_known=True, agents_json=True, mcp_entry_ok=True,
            docker_note=True, root=True)
        self.assertEqual(coolify.missing_steps(state), [])

    def test_catalog_records_full_permission_and_no_hostname(self):
        root = ROOT / "catalog" / "coolify"
        text = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*") if path.is_file())
        self.assertIn("read:sensitive", text)
        self.assertIn("explicit operator choice", text)
        self.assertNotIn("example.com", text)
        self.assertEqual(coolify.TOKEN_FILE, "coolify-api.token")
        policy = (ROOT / "core" / "policy.md").read_text(encoding="utf-8")
        self.assertIn("Project packages live in that app's container", policy)


class ConnectionTest(unittest.TestCase):
    def setUp(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                good = self.headers["Authorization"] == "Bearer good-token"
                self.send_response(200 if good else 401)
                self.end_headers()

            def log_message(self, *_args):
                pass
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.folder = tempfile.TemporaryDirectory()
        self.token = Path(self.folder.name) / "token"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.folder.cleanup()

    def test_the_check_opens_a_real_session(self):
        url = f"http://127.0.0.1:{self.server.server_port}/mcp"
        self.token.write_text("good-token\n")
        self.assertEqual(coolify.mcp_problem(url, self.token), "")
        self.token.write_text("old-token\n")
        problem = coolify.mcp_problem(url, self.token)
        self.assertIn("401", problem)
        self.assertNotIn("old-token", problem)
        self.assertIn("did not answer", coolify.mcp_problem("http://127.0.0.1:1/mcp", self.token))

    def test_doctor_reports_it_but_setup_does_not_wait_for_it(self):
        state = coolify.blank_state(
            pin="4.7.6", running="4.7.6", installed=True, db_up=True, users=1, mcp_enabled=True, projects=1,
            token_file=True, token_indexed=True, expiry_known=True, agents_json=True, mcp_entry_ok=True,
            docker_note=True, root=True, mcp_problem="answered HTTP 401")
        self.assertEqual([f["subject"] for f in coolify.doctor_findings(state)], ["coolify MCP connection"])
        self.assertEqual(coolify.missing_steps(state), [])


class HttpMcpTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.saved = {key: os.environ.get(key) for key in ("STEWARD_ETC", "STEWARD_ADMIN_HOME", "STEWARD_STATE")}
        os.environ["STEWARD_ETC"] = str(self.machine.etc)
        os.environ["STEWARD_ADMIN_HOME"] = str(self.machine.home)
        os.environ["STEWARD_STATE"] = str(self.machine.state)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.machine.close()

    def write_agents(self, mcp):
        (self.machine.etc / "agents.json").write_text(json.dumps({
            "agents": ["claude-code", "codex", "cursor"],
            "skills": ["operator-decisions", "steward", "todo"],
            "review_agent": "claude-code", "mcp": mcp}))

    def test_http_entry_requires_one_bearer_and_rejects_public_http(self):
        self.write_agents({"coolify": {"url": "https://coolify.internal/mcp",
                                       "secret_env": {"COOLIFY_TOKEN": "coolify-api.token"}}})
        server = agents.load().mcp[0]
        self.assertTrue(server.http)
        self.assertEqual(server.secret_env, {"COOLIFY_TOKEN": "coolify-api.token"})
        for bad, fragment in (
                ({"coolify": {"url": "http://203.0.113.10/mcp", "secret_env": {"COOLIFY_TOKEN": "coolify-api.token"}}},
                 "loopback"),
                ({"coolify": {"url": "https://coolify.internal/mcp"}}, "bearer"),
                ({"coolify": {"command": "/bin/true", "url": "https://coolify.internal/mcp"}}, "not both"),
        ):
            self.write_agents(bad)
            with self.assertRaisesRegex(ConfigError, fragment):
                agents.load()

    def test_plugins_get_the_url_and_not_the_token(self):
        secret = "super-secret-token"
        secrets = self.machine.state / "secrets"
        secrets.mkdir(parents=True)
        (secrets / "coolify-api.token").write_text(secret + "\n")
        self.write_agents({
            "coolify": {"url": "https://coolify.internal/mcp", "secret_env": {"COOLIFY_TOKEN": "coolify-api.token"}},
            "rea": {"command": "/usr/local/bin/rea"},
        })
        _context, artifacts = render.render_all(agents.load())
        mcp_files = [item for item in artifacts if item.staged.endswith(("mcp.json", ".mcp.json"))]
        self.assertEqual(len(mcp_files), 3)
        by_path = {item.staged: json.loads(item.content)["mcpServers"] for item in mcp_files}
        for servers in by_path.values():
            self.assertEqual(servers["rea"]["args"], ["mcp-run", "rea"])
        blob = "\n".join(item.content for item in mcp_files)
        self.assertNotIn(secret, blob)
        self.assertNotIn("coolify-api.token", blob)
        self.assertIn("https://coolify.internal/mcp", blob)
        claude = by_path["plugins/claude-code/steward/.mcp.json"]["coolify"]
        codex = by_path["plugins/codex/steward/mcp.json"]["coolify"]
        cursor = by_path["plugins/cursor/steward/mcp.json"]["coolify"]
        self.assertTrue(claude["headersHelper"].endswith("steward mcp-headers coolify"))
        self.assertNotIn("headers", claude)
        self.assertEqual(codex["type"], "streamable-http")
        self.assertTrue(codex["http_headers_helper"].endswith("mcp-headers coolify"))
        self.assertEqual(cursor["headers"]["Authorization"], "Bearer ${env:COOLIFY_TOKEN}")
        self.assertEqual(agents.bearer_values()["COOLIFY_TOKEN"], secret)

    def test_mcp_url_in_settings_rejects_a_public_http_host(self):
        self.machine.config("platform", json.dumps({"coolify_mcp_url": "http://203.0.113.10/mcp"}))
        with self.assertRaisesRegex(ConfigError, "coolify_mcp_url"):
            pf.settings()


class EnableTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()

    def tearDown(self):
        self.machine.close()

    def test_enable_forwards_the_pin_and_does_not_install_latest(self):
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "capabilities": []}))
        result = self.machine.run("capability", "enable", "coolify", "--pin", "4.7.6", "--dry-run",
                                  extra_env={"STEWARD_HOME": str(ROOT)})
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("4.7.6", result.stdout)
        pin_line = next(line for line in result.stdout.splitlines() if "bash " in line or line.startswith("Would leave"))
        self.assertIn("4.7.6", pin_line)
        self.assertNotIn("latest", pin_line)
        self.assertNotIn("coolify", json.loads((self.machine.etc / "machine.json").read_text())["capabilities"])
        refused = self.machine.run("capability", "enable", "coolify", "--pin", "latest",
                                   extra_env={"STEWARD_HOME": str(ROOT)})
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertIn("latest", refused.stderr)
        self.assertFalse((self.machine.state / "coolify" / "install.sh").exists())

    def test_uninstall_removes_only_the_mcp_entry(self):
        (self.machine.etc / "agents.json").write_text(json.dumps({
            "agents": ["claude-code"], "skills": ["steward", "todo"], "review_agent": "claude-code",
            "mcp": {"coolify": {"url": "http://127.0.0.1:8000/mcp",
                                "secret_env": {"COOLIFY_TOKEN": "coolify-api.token"}},
                    "rea": {"command": "/usr/local/bin/rea"}}}))
        script = ROOT / "catalog" / "coolify" / "uninstall"
        self.assertTrue(script.stat().st_mode & stat.S_IXUSR)
        env = dict(os.environ, STEWARD_ETC=str(self.machine.etc))
        dry = subprocess.run([str(script), "--dry-run"], capture_output=True, text=True, env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("coolify", (self.machine.etc / "agents.json").read_text())
        done = subprocess.run([str(script)], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        loaded = json.loads((self.machine.etc / "agents.json").read_text())
        self.assertNotIn("coolify", loaded["mcp"])
        self.assertIn("rea", loaded["mcp"])

    def test_run_installer_passes_the_pin(self):
        directory = self.machine.state / "coolify"
        directory.mkdir(parents=True)
        script = directory / "install.sh"
        script.write_text("#!/bin/bash\nprintf '%s\\n' \"$1\" \"$AUTOUPDATE\"\n", encoding="utf-8")
        script.chmod(0o755)
        result = subprocess.run(["bash", str(script), "4.7.6"], capture_output=True, text=True,
                                env=coolify.installer_env({"PATH": "/usr/bin"}))
        self.assertEqual(result.stdout.splitlines(), ["4.7.6", "false"])
        with self.assertRaises(ConfigError):
            coolify.run_installer(script, "latest")


if __name__ == "__main__":
    unittest.main()
