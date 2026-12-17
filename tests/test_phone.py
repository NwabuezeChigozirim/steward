import asyncio
import importlib.util
import json
import os
import struct
import subprocess
import unittest
from unittest import mock

from helpers import ROOT, Machine

from steward import guards, hookio, phone
from steward.config import ConfigError

IP = "192.0.2.7"
PHONE = {"HostName": "Phone", "DNSName": "my-phone.example.ts.net.", "OS": "android", "TailscaleIPs": ["fd7a::7", IP],
         "Online": True}


class FakePhone:
    """Stands in for the container: Tailscale, the adb server and the phone behind them."""

    def __init__(self):
        self.backend, self.online, self.paired, self.approved = "Running", True, True, True
        self.random_port, self.fixed_port, self.refuses_fixed = 41234, None, False
        self.connected, self.calls, self.pairing_port = {}, [], 39999

    def restart(self):
        self.random_port = self.fixed_port = None
        self.connected = {}

    def state(self, port):
        if not self.online or port not in (self.random_port, self.fixed_port) or port is None:
            return None
        if port == self.random_port:
            return "device" if self.paired else None
        return "device" if self.approved else "unauthorized"

    def inside(self, *command, timeout=20):
        self.calls.append(command)
        out, code = "", 0
        if command[:2] == ("tailscale", "status"):
            out = json.dumps({"BackendState": self.backend, "Self": {}, "Peer": {"a": {**PHONE, "Online": self.online}}})
        elif command[0] == "python3":
            out = json.dumps({"tls": [self.random_port] if self.random_port and self.online else [], "plain": [],
                              "other": [8080, self.pairing_port] if self.pairing_port and self.online else []})
        elif command[:2] == ("adb", "connect"):
            state = self.state(int(command[2].rsplit(":", 1)[1]))
            if state:
                self.connected[command[2]] = state
            out = f"connected to {command[2]}" if state else "failed to connect"
        elif command[:2] == ("adb", "disconnect"):
            self.connected.pop(command[2], None) if len(command) > 2 else self.connected.clear()
        elif command[:2] == ("adb", "devices"):
            out = "List of devices attached\n" + "".join(f"{s}\t{v}\n" for s, v in self.connected.items())
        elif command[:2] == ("adb", "pair"):
            self.paired = command[3] == "123456" and command[2].endswith(f":{self.pairing_port}")
            out = "Successfully paired to phone" if self.paired else "Failed: wrong password"
        elif command[3] == "tcpip":
            self.connected = {}
            self.fixed_port = None if self.refuses_fixed else int(command[4])
        elif command[3] == "usb":
            self.fixed_port = None
        elif command[3:5] == ("shell", "settings"):
            out = "0\n" if command[5] == "get" else ""
        elif command[3:5] == ("shell", "echo"):
            alive = self.state(int(command[2].rsplit(":", 1)[1])) == "device"
            out, code = ("steward\n", 0) if alive else ("", 1)
        return subprocess.CompletedProcess(command, code, out, "")


class PhoneCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        (self.machine.etc / "machine.json").write_text(json.dumps({"name": "t", "role": "dev", "capabilities": ["phone"]}))
        env = {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state)}
        self.fake = FakePhone()
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(phone, "inside", self.fake.inside),
                      mock.patch.object(phone.time, "sleep"), mock.patch.object(phone, "logs", return_value="")):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.machine.close)
        self.config = phone.settings()

    def pass_once(self):
        return phone.save(phone.reconnect(self.config))["state"]


class SettingsTest(PhoneCase):
    def test_validation(self):
        for bad, fragment in (({"fixed_port": 80}, "fixed_port"), ({"fixed_port": 40000}, "fixed_port"),
                              ({"device": "a b"}, "device"), ({"cpus": 9}, "cpus"), ({"direct_port": 80}, "direct_port"), ({"other": 1}, "unknown")):
            self.machine.config("phone", json.dumps(bad))
            with self.subTest(bad), self.assertRaisesRegex(ConfigError, fragment):
                phone.settings()

    def test_the_phone_is_the_only_android_or_the_named_one(self):
        other = {**PHONE, "HostName": "tablet", "DNSName": "tablet.example.ts.net."}
        both = {"Peer": {"a": PHONE, "b": other, "c": {"OS": "linux", "HostName": "pc"}}}
        self.assertIsNone(phone.find_phone(both, self.config))
        self.assertEqual(phone.find_phone(both, {**self.config, "device": "My-Phone"}), PHONE)
        self.assertEqual(phone.address(PHONE), IP)


class ReconnectTest(PhoneCase):
    def test_first_connection_moves_to_the_fixed_port(self):
        self.assertEqual(self.pass_once(), "online")
        self.assertEqual(phone.last()["serial"], f"{IP}:5555")
        self.assertEqual(list(self.fake.connected), [f"{IP}:5555"])

    def test_mobile_data_keeps_working_without_wireless_debugging(self):
        self.pass_once()
        self.fake.random_port, self.fake.connected = None, {}
        self.assertEqual(self.pass_once(), "online")

    def test_a_restart_needs_the_operator_once_and_then_heals(self):
        self.pass_once()
        self.fake.restart()
        self.assertEqual(self.pass_once(), "debugging-off")
        self.fake.random_port = 37777
        self.assertEqual(self.pass_once(), "online")
        self.assertEqual(phone.last()["serial"], f"{IP}:5555")

    def test_each_situation_has_its_own_state(self):
        for change, state in (({"backend": "NeedsLogin"}, "signed-out"), ({"online": False}, "away"),
                              ({"paired": False}, "needs-pairing"), ({"approved": False}, "needs-approval")):
            with self.subTest(state):
                self.fake.__init__()
                for key, value in change.items():
                    setattr(self.fake, key, value)
                self.assertEqual(self.pass_once(), state)

    def test_a_phone_that_refuses_the_fixed_port_stays_on_wireless_debugging(self):
        self.fake.refuses_fixed = True
        self.assertEqual(self.pass_once(), "online")
        self.assertEqual(phone.last()["serial"], f"{IP}:41234")

    def test_wifi_only_never_opens_the_fixed_port(self):
        self.config["fixed_port"] = None
        self.assertEqual(self.pass_once(), "online")
        self.assertFalse([c for c in self.fake.calls if "tcpip" in c])
        self.fake.connected = {}
        self.fake.calls.clear()
        self.assertEqual(self.pass_once(), "online")
        self.assertFalse([c for c in self.fake.calls if c[0] == "python3"], "the known port is tried before a search")

    def test_paused_does_nothing(self):
        phone.state_dir().mkdir(parents=True)
        (phone.state_dir() / "paused").touch()
        self.assertEqual(self.pass_once(), "paused")
        self.assertEqual(self.fake.calls, [])


class WatcherTest(PhoneCase):
    def setUp(self):
        super().setUp()
        self.watcher = phone.Watcher(self.config)

    def step(self, now):
        self.fake.calls.clear()
        self.watcher.step(now)
        return phone.last()["state"]

    def test_a_connected_phone_is_left_alone(self):
        self.assertEqual(self.step(1000), "online")
        self.assertEqual(self.step(1020), "online")
        self.assertEqual(self.fake.calls, [("adb", "devices")])
        self.step(1400)
        self.assertTrue([c for c in self.fake.calls if "echo" in c])

    def test_the_seven_day_limit_is_turned_off_once(self):
        self.step(1000)
        self.assertTrue(phone.last()["kept"])
        self.fake.connected = {}
        self.step(1020)
        self.assertFalse([c for c in self.fake.calls if "settings" in c])

    def test_a_phone_that_left_without_a_word_is_noticed(self):
        self.step(1000)
        self.fake.online = False
        self.assertEqual(self.step(1400), "away")

    def test_searches_slow_down_and_start_afresh_after_a_restart(self):
        self.fake.random_port = None
        self.assertEqual(self.step(1000), "debugging-off")
        self.step(1020)
        self.assertFalse([c for c in self.fake.calls if c[0] == "python3"])
        self.step(1031)
        self.assertTrue([c for c in self.fake.calls if c[0] == "python3"])
        self.assertEqual([phone.wait_for_operator(n) for n in (0, 1, 2, 3, 4, 50)], [30, 60, 120, 240, 300, 300])
        self.fake.online = False
        self.assertEqual(self.step(1040), "away")
        self.fake.online, self.fake.random_port = True, 40001
        self.assertEqual(self.step(1060), "online")


class PairTest(PhoneCase):
    def test_pairing(self):
        self.fake.paired = False
        with self.assertRaisesRegex(ConfigError, "six-digit"):
            phone.pair(self.config, "12ab")
        with self.assertRaisesRegex(ConfigError, "pairing failed"):
            phone.pair(self.config, "999999", 39999)
        with mock.patch.object(phone, "logs", return_value="failed to connect: Connection timed out"), \
                self.assertRaisesRegex(ConfigError, "access rules"):
            phone.pair(self.config, "999999", 39999)
        self.assertEqual(phone.pair(self.config, "123456"), 39999)
        self.assertEqual(self.pass_once(), "online")

    def test_pairing_waits_for_the_screen(self):
        self.fake.paired, self.fake.pairing_port = False, None
        with self.assertRaisesRegex(ConfigError, "no pairing port"):
            phone.pair(self.config, "123456", looks=2)
        self.fake.pairing_port = 38888
        self.assertEqual(phone.pair(self.config, "123456"), 38888)
        self.assertEqual(self.pass_once(), "online")


class InfoTest(unittest.TestCase):
    def test_parse(self):
        facts = phone.parse_info("== build\nXiaomi\nModel X\n15\n2026-04-01\n== battery\nCurrent Battery Service state:\n"
                                 "  status: 2\n  level: 81\n  temperature: 305\n== storage\n"
                                 "Filesystem 1K-blocks Used Available Use% Mounted on\n"
                                 "/dev/block/dm-5 100000000 47571200 52428800 48% /data\n")
        self.assertEqual(facts, {"model": "Xiaomi Model X", "android": "15", "patch": "2026-04-01", "battery": 81,
                                 "charging": True, "temperature": 30.5, "storage_free_gb": 50.0})
        self.assertTrue(phone.old_patch("2026-04-01"))
        self.assertFalse(phone.old_patch("2026-05-01"))
        self.assertFalse(phone.old_patch(""))


class ScanTest(unittest.TestCase):
    def test_it_tells_debugging_ports_from_others(self):
        spec = importlib.util.spec_from_file_location("scan", ROOT / "catalog" / "phone" / "link" / "scan.py")
        scan = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scan)

        def says(command):
            async def serve(reader, writer):
                await reader.readexactly(24)
                writer.write(struct.pack("<6I", command, 0, 0, 0, 0, command ^ 0xFFFFFFFF) if command else b"HTTP/1.1 400 Bad\r\n\r\n....")
                writer.close()
            return serve

        async def go():
            servers = [await asyncio.start_server(says(c), "127.0.0.1", 0) for c in (scan.STLS, scan.AUTH, None)]
            ports = [s.sockets[0].getsockname()[1] for s in servers]
            found = {"tls": [], "plain": [], "other": []}
            for port in ports:
                one = await scan.scan("127.0.0.1", port, port)
                found = {k: found[k] + one[k] for k in found}
            for server in servers:
                server.close()
            return ports, found
        ports, found = asyncio.run(go())
        self.assertEqual(found, {"tls": [ports[0]], "plain": [ports[1]], "other": [ports[2]]})


class CommandAndGuardTest(PhoneCase):
    def test_usage_and_status_before_anything_ran(self):
        for words in ((), ("pair",), ("pair", "x", "123456"), ("pair", "1", "2", "3"), ("dance",)):
            self.assertEqual(self.machine.run("phone", *words).returncode, 2, words)
        self.assertIn("not running", self.machine.run("phone", "status").stdout)

    def test_agents_cannot_go_around_the_commands(self):
        guard = {g.name: g for g in guards.discover()}["raw-phone"]
        self.assertEqual(guard.problems, [])
        for command, blocked in (("docker exec steward-phone adb shell ls", True), ("docker cp steward-phone:/x .", True),
                                 ("cd /x && docker exec -it steward-phone sh", True), ("docker logs steward-phone", False),
                                 ("steward phone info", False), ("docker exec web ls", False)):
            event = hookio.parse("claude-code", "before-tool", json.dumps(
                {"tool_name": "Bash", "tool_input": {"command": command}}))
            with self.subTest(command):
                self.assertEqual(bool(guards.evaluate(event, [guard])[0]), blocked)


if __name__ == "__main__":
    unittest.main()
