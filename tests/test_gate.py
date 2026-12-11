import base64
import contextlib
import hashlib
import json
import os
import sqlite3
import unittest

from helpers import ROOT, Machine

from steward import EXIT_REFUSED, contract, gate, miniyaml
from steward.config import ConfigError


class GateCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(
            json.dumps({"name": "t", "role": "host", "capabilities": ["coolify", "traefik", "authelia"]}))
        self.dynamic = self.machine.state.parent / "dynamic"
        self.dynamic.mkdir()
        self.env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state),
                    "STEWARD_TRAEFIK_DYNAMIC": str(self.dynamic)}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.machine.config("gate", json.dumps({"host": "auth.lab.example.com", "project": "p1"}))

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class SettingsTest(GateCase):
    def test_defaults_and_validation(self):
        config = gate.settings()
        self.assertEqual((config["owner"], config["memory_mib"]), ("operator", 128))
        self.assertEqual(gate.cookie_domain(config["host"]), "lab.example.com")
        for bad, fragment in (({"host": "example.com"}, "under a domain"), ({"owner": "Bad Name"}, "owner"),
                              ({"memory_mib": 16}, "memory_mib"), ({"cpus": True}, "cpus"), ({"x": 1}, "unknown")):
            self.machine.config("gate", json.dumps(bad))
            with self.assertRaisesRegex(ConfigError, fragment):
                gate.settings()
        self.machine.config("gate", "{}")
        with self.assertRaisesRegex(ConfigError, "host, project"):
            gate.require_ready(gate.settings())


class HashTest(GateCase):
    def test_pbkdf2_crypt_format(self):
        salt = b"0123456789abcdef"
        text = gate.hash_password("correct horse battery", salt=salt, iterations=1000)
        scheme, rounds, salt_text, key_text = text.split("$")[1:]
        self.assertEqual((scheme, rounds), ("pbkdf2-sha512", "1000"))
        decode = lambda s: base64.b64decode(s.replace(".", "+") + "=" * (-len(s) % 4))
        self.assertEqual(decode(salt_text), salt)
        self.assertEqual(decode(key_text), hashlib.pbkdf2_hmac("sha512", b"correct horse battery", salt, 1000, 64))
        with self.assertRaisesRegex(ConfigError, "12 characters"):
            gate.hash_password("short")

    def test_users_file_disables_an_owner_without_password(self):
        os.makedirs(gate.data_dir())
        gate.users_file().write_text(gate.render_users("operator", None, None))
        self.assertFalse(gate.owner_enabled("operator"))
        data = miniyaml.loads(gate.users_file().read_text())
        self.assertTrue(data["users"]["operator"]["password"].startswith("$pbkdf2-sha512$"))
        gate.users_file().write_text(gate.render_users("operator", "o@example.com", gate.hash_password("x" * 12)))
        self.assertTrue(gate.owner_enabled("operator"))


class ConfigTest(GateCase):
    def test_config_denies_by_default_and_asks_two_factors(self):
        text = gate.render_config(gate.settings())
        data = miniyaml.loads(text)
        self.assertEqual(data["access_control"]["default_policy"], "deny")
        self.assertEqual(data["access_control"]["rules"][0]["policy"], "two_factor")
        self.assertEqual(data["session"]["cookies"][0]["domain"], "lab.example.com")
        self.assertTrue(data["authentication_backend"]["password_reset"]["disable"])
        self.assertNotIn("secret", text.split("session:")[1].split("regulation:")[0])

    def test_route_defines_the_middleware_and_headers(self):
        data = miniyaml.loads(gate.route(gate.settings()))
        http = data["http"]
        self.assertIn("forwardAuth", http["middlewares"]["steward-gate"])
        self.assertIn("Remote-User", http["middlewares"]["steward-gate"]["forwardAuth"]["authResponseHeaders"])
        self.assertEqual(http["routers"]["steward-gate-portal"]["middlewares"], ["steward-headers"])
        self.assertEqual(http["routers"]["steward-gate-portal-http"]["middlewares"], ["steward-gate-portal-redirect"])

    def test_totp_enrolled_reads_the_database(self):
        self.assertIsNone(gate.totp_enrolled("operator"))
        os.makedirs(gate.data_dir())
        with contextlib.closing(sqlite3.connect(gate.data_dir() / "db.sqlite3")) as db, db:
            db.execute("create table totp_configurations (username text)")
            db.execute("create table webauthn_credentials (username text)")
        self.assertFalse(gate.totp_enrolled("operator"))
        with contextlib.closing(sqlite3.connect(gate.data_dir() / "db.sqlite3")) as db, db:
            db.execute("insert into totp_configurations values ('operator')")
        self.assertTrue(gate.totp_enrolled("operator"))

    def test_exposure_points_at_the_gate(self):
        self.assertTrue(gate.set_exposure_gate(gate.settings()))
        self.assertFalse(gate.set_exposure_gate(gate.settings()))
        data = json.loads((self.machine.etc / "config" / "exposure.json").read_text())
        self.assertEqual((data["gate_middleware"], data["gate_paths"]), ("steward-gate", []))


class CommandTest(GateCase):
    def test_password_and_code_refuse_without_a_terminal(self):
        for word in ("passwd", "code"):
            result = self.machine.run("gate", word, extra_env=self.env)
            self.assertEqual(result.returncode, EXIT_REFUSED, result.stderr)
            self.assertIn("operator's", result.stderr)

    def test_status_and_break_glass_validation(self):
        result = self.machine.run("gate", "status", extra_env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("password NOT SET", result.stdout)
        refused = self.machine.run("gate", "open", "app.example.com", "--for", "30m", extra_env=self.env)
        self.assertIn("--operator-approved", refused.stderr)

    def test_capability_passes_the_contract(self):
        self.assertEqual(contract.folder_problems(ROOT / "catalog" / "authelia"), [])
        self.assertFalse((ROOT / "catalog" / "authentik").exists())
        manifest = json.loads((ROOT / "catalog" / "authelia" / "capability.json").read_text())
        self.assertEqual(manifest["slot"], "gate")


if __name__ == "__main__":
    unittest.main()
