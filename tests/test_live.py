import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts lib/ on the path)

from steward import live
from steward.config import ConfigError, read_object, require_list_of_objects

SS_OUTPUT = """\
tcp LISTEN 0 4096 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=3),("systemd",pid=1,fd=50))
tcp LISTEN 0 4096 [::]:22 [::]:* users:(("sshd",pid=1,fd=4))
tcp LISTEN 0 4096 127.0.0.1:5000 0.0.0.0:* users:(("docker-proxy",pid=9,fd=4))
udp UNCONN 0 0 127.0.0.53%lo:53 0.0.0.0:* users:(("systemd-resolve",pid=7,fd=13))
tcp LISTEN 0 4096 [fd7a:115c:a1e0::1]%tailscale0:37732 [::]:* users:(("tailscaled",pid=8,fd=20))
udp UNCONN 0 0 *:5353 *:* users:(("adb",pid=5,fd=25))
udp UNCONN 0 0 *:5353 *:* users:(("adb",pid=5,fd=26))
"""


class ParseSsTest(unittest.TestCase):
    def setUp(self):
        self.listeners = {(l.proto, l.address, l.port): l for l in live.parse_ss(SS_OUTPUT)}

    def test_addresses_and_scopes(self):
        self.assertEqual(self.listeners[("tcp", "0.0.0.0", 22)].scope, "all")
        self.assertEqual(self.listeners[("tcp", "::", 22)].scope, "all")
        self.assertEqual(self.listeners[("tcp", "127.0.0.1", 5000)].scope, "loopback")
        self.assertEqual(self.listeners[("udp", "127.0.0.53", 53)].scope, "loopback")
        self.assertEqual(self.listeners[("tcp", "fd7a:115c:a1e0::1", 37732)].scope, "address")
        self.assertEqual(self.listeners[("udp", "*", 5353)].scope, "all")

    def test_processes_merged_and_unique(self):
        self.assertEqual(self.listeners[("tcp", "0.0.0.0", 22)].processes, ["sshd", "systemd"])
        self.assertEqual(len([k for k in self.listeners if k[2] == 5353]), 1)
        self.assertEqual(self.listeners[("udp", "*", 5353)].processes, ["adb"])


class ParseContainerTest(unittest.TestCase):
    def test_limits_and_published_ports(self):
        container = live.parse_container({
            "name": "/web", "image": "app:1", "state": "running", "nano_cpus": 0, "cpu_quota": 0,
            "memory": 0, "ports": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}], "9000/tcp": None},
        })
        self.assertEqual(container.name, "web")
        self.assertFalse(container.has_cpu_ceiling)
        self.assertFalse(container.has_memory_ceiling)
        self.assertEqual(container.published, [("0.0.0.0", "8080", "80/tcp")])

    def test_quota_counts_as_ceiling(self):
        container = live.parse_container({"name": "/x", "cpu_quota": 50000, "memory": 1024, "ports": None})
        self.assertTrue(container.has_cpu_ceiling)
        self.assertTrue(container.has_memory_ceiling)


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "settings.json"

    def tearDown(self):
        self._dir.cleanup()

    def read(self, text, allowed=None):
        self.path.write_text(text)
        return read_object(self.path, allowed)

    def test_valid_with_note(self):
        self.assertEqual(self.read('{"_note": "why", "public": []}', {"public"}), {"_note": "why", "public": []})

    def test_rejections(self):
        for text, fragment in (('{"a": 1, "a": 2}', "appears twice"), ("[1]", "one JSON object"),
                               ('{"a": 1,}', "invalid JSON"), ('{"_note": 5}', "_note must be a string"),
                               ('{"other": 1}', "unknown keys")):
            with self.assertRaisesRegex(ConfigError, fragment):
                self.read(text, {"public"})

    def test_list_of_objects_shape(self):
        fields = {"proto": str, "port": int, "why": str}
        good = {"public": [{"proto": "tcp", "port": 22, "why": "SSH"}]}
        self.assertEqual(require_list_of_objects(self.path, good, "public", fields), good["public"])
        for bad, fragment in (({"public": {}}, "must be a list"),
                              ({"public": [{"proto": "tcp", "port": 22}]}, "exactly the keys"),
                              ({"public": [{"proto": "tcp", "port": "22", "why": "x"}]}, "port must be int"),
                              ({"public": [{"proto": "tcp", "port": True, "why": "x"}]}, "port must be int"),
                              ({"public": [{"proto": "tcp", "port": 22, "why": " "}]}, "must not be empty")):
            with self.assertRaisesRegex(ConfigError, fragment):
                require_list_of_objects(self.path, bad, "public", fields)


if __name__ == "__main__":
    unittest.main()
