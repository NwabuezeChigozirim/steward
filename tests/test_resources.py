import json
import os
import unittest

from helpers import Machine

from steward import guards, hookio
from steward import resources as res
from steward.config import ConfigError

MIB = res.MIB


def record(name, nano=0, memory=0, resource="", service="", quota=0):
    labels = {"coolify.resourceName": resource, "com.docker.compose.service": service} if resource else {}
    return {"id": name, "name": name, "labels": labels, "nano": nano, "quota": quota, "period": 100000,
            "memory": memory, "pid": 0}


class EnvCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        self.saved = {k: os.environ.get(k) for k in ("STEWARD_ETC", "STEWARD_STATE", "STEWARD_SYSTEMD_DIR")}
        os.environ.update(STEWARD_ETC=str(self.machine.etc), STEWARD_STATE=str(self.machine.state),
                          STEWARD_SYSTEMD_DIR=str(self.machine.home / "units"))

    def tearDown(self):
        for key, value in self.saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.machine.close()


class ConfigTest(EnvCase):
    def test_defaults_and_validation(self):
        config = res.load()
        self.assertEqual(config["agents"]["memory_percent"], 60)
        self.assertEqual(config["run_defaults"], {"cpus": 2, "memory_mib": 2048})
        for bad, fragment in (({"containers": {"default": {"cpus": 0, "memory_mib": 100}}}, "positive"),
                              ({"containers": {"containers": {"x": {"cpus": 1}}}}, "exactly cpus"),
                              ({"agents": {"memory_percent": 95}}, "10 to 90"),
                              ({"agents": {"services": ["x"]}}, ".service"),
                              ({"agents": {"cpu_cores": 999}}, "number of cores"),
                              ({"run_defaults": {"cpus": 1, "memory_mib": 10}}, "at least 64")):
            self.machine.config("resources", json.dumps(bad))
            with self.assertRaisesRegex(ConfigError, fragment, msg=str(bad)):
                res.load()


class LogicTest(EnvCase):
    BUDGETS = {"default": {"cpus": 1, "memory_mib": 1024},
               "containers": {"named": {"cpus": 2, "memory_mib": 2048}},
               "resources": {"web": {"cpus": 0.5, "memory_mib": 512}},
               "services": {"suite:db": {"cpus": 1.5, "memory_mib": 768}}}

    def test_budget_precedence_and_default(self):
        self.assertEqual(res.budget_key(record("named", resource="web"), self.BUDGETS)[0], "containers:named")
        self.assertEqual(res.budget_key(record("x", resource="suite", service="db"), self.BUDGETS)[0], "services:suite:db")
        self.assertEqual(res.budget_key(record("y", resource="web"), self.BUDGETS)[0], "resources:web")
        self.assertEqual(res.desired(record("z", nano=int(3e9), memory=300 * MIB), self.BUDGETS), (int(3e9), 300 * MIB))
        self.assertEqual(res.desired(record("z"), self.BUDGETS), (int(1e9), 1024 * MIB))

    def test_reconcile_plan_and_quota(self):
        records = [record("y", resource="web", nano=int(0.5e9), memory=512 * MIB),
                   record("named", quota=50000, memory=0)]
        actions = res.reconcile(self.BUDGETS, records, apply=False)
        self.assertEqual([a["container"] for a in actions], ["named"])
        self.assertEqual(res.actual_cpu(record("q", quota=150000)), int(1.5e9))

    def test_safe_memory_change(self):
        self.assertTrue(res.safe_memory_change(500 * MIB, 1024 * MIB, 1024 * MIB))
        self.assertTrue(res.safe_memory_change(400 * MIB, 1024 * MIB, 512 * MIB))
        self.assertFalse(res.safe_memory_change(450 * MIB, 1024 * MIB, 512 * MIB))
        self.assertTrue(res.safe_memory_change(None, 0, 512 * MIB))

    def test_agent_slice_files(self):
        agents = {"cpu_cores": 4, "memory_percent": 60, "cpu_weight": 50, "services": ["remote.service"],
                  "slices": ["user-0.slice"]}
        files = {str(p).split("/units/")[-1]: c for p, c in res.agent_slice_files(agents).items()}
        self.assertIn("CPUQuota=400%", files["steward-agents.slice"])
        self.assertIn("MemoryMax=60%", files["user-0.slice.d/50-steward.conf"])
        self.assertIn("Slice=steward-agents.slice", files["remote.service.d/50-steward-slice.conf"])
        self.assertEqual(res.expected_cgroup(agents, 1000 * MIB)["cpu.max"], "400000 100000")

    def test_sizes(self):
        self.assertEqual(res.parse_size("512M"), 512 * MIB)
        self.assertEqual(res.parse_size("1.5GiB"), int(1.5 * 1024 * MIB))
        with self.assertRaises(ValueError):
            res.parse_size("lots")

    def test_samples_and_suggestions(self):
        records = [record("y", resource="web", nano=int(0.5e9), memory=512 * MIB),
                   record("steady", nano=int(1e9), memory=1024 * MIB)]
        for minute in range(14):
            res.record_sample(records, {"y": {"cpu": 0.9, "memory": 700 * MIB},
                                        "steady": {"cpu": 0.5, "memory": 800 * MIB}}, self.BUDGETS,
                              now=1795000000 + minute * 300)
        samples = [json.loads(l) for p in res.samples_dir().glob("*.jsonl") for l in p.read_text().splitlines()]
        self.assertEqual(len(samples), 28)
        proposals = {p["key"]: p for p in res.suggestions(samples, records, self.BUDGETS)}
        self.assertEqual(proposals["resources:web"]["memory_mib"], 960)
        self.assertEqual(proposals["resources:web"]["cpus"], 1.5)
        self.assertNotIn("default:steady", proposals)
        self.assertEqual(res.suggestions(samples[:10], records, self.BUDGETS), [])


class GuardTest(EnvCase):
    def test_unbounded_job(self):
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "role": "dev",
                                                                   "capabilities": ["resource-limits"]}))
        guard = {g.name: g for g in guards.discover()}["unbounded-job"]
        self.assertEqual(guard.problems, [])

        def blocked(command):
            event = hookio.parse("codex", "before-tool", json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}))
            return bool(guards.evaluate(event, [guard])[0])
        for command in ("npm test", "cd app && npm ci", "docker build -t x .", "docker compose build", "cargo build",
                        "python3 -m pytest -q", "make", "sudo go test ./...", "pnpm run build"):
            self.assertTrue(blocked(command), command)
        for command in ("steward run -- npm test", "systemd-run --scope -p MemoryMax=1G -- make", "npm --version",
                        "ls", "go version", "docker ps", "git status"):
            self.assertFalse(blocked(command), command)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "role": "dev",
                                                                   "capabilities": ["resource-limits"]}))
        self.machine.config("resources", json.dumps({"agents": {"slices": ["user-0.slice"]}}))
        self.env = {"STEWARD_SYSTEMD_DIR": str(self.machine.home / "units")}

    def tearDown(self):
        self.machine.close()

    def test_run_usage(self):
        self.assertEqual(self.machine.run("run", "npm", "test").returncode, 2)
        self.assertEqual(self.machine.run("run", "--cpus", "999", "--", "true").returncode, 2)
        self.assertEqual(self.machine.run("run", "--memory", "lots", "--", "true").returncode, 2)

    def test_agent_limits_dry_run_and_approval(self):
        dry = self.machine.run("agent-limits", "apply", "--dry-run", extra_env=self.env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("steward-agents.slice", dry.stdout)
        self.assertIn("CPUWeight=50", dry.stdout)
        self.assertFalse((self.machine.home / "units").exists())
        self.assertEqual(self.machine.run("agent-limits", "apply", extra_env=self.env).returncode, 2)

    def test_limits_set(self):
        dry = self.machine.run("limits", "set", "resources:web", "--cpus", "1", "--memory-mib", "768",
                               "--operator-approved", "yes", "--dry-run")
        self.assertIn("Would set resources:web", dry.stdout)
        done = self.machine.run("limits", "set", "resources:web", "--cpus", "1", "--memory-mib", "768",
                                "--operator-approved", "yes")
        self.assertEqual(done.returncode, 0, done.stderr)
        saved = json.loads((self.machine.etc / "config" / "resources.json").read_text())
        self.assertEqual(saved["containers"]["resources"]["web"], {"cpus": 1.0, "memory_mib": 768})
        self.assertEqual(saved["agents"], {"slices": ["user-0.slice"]})
        self.assertEqual(self.machine.run("limits", "set", "bad", "--cpus", "1", "--memory-mib", "768",
                                          "--operator-approved", "y").returncode, 1)
        self.assertEqual(self.machine.run("limits", "set", "resources:web", "--cpus", "1", "--memory-mib", "768")
                         .returncode, 2)


if __name__ == "__main__":
    unittest.main()
