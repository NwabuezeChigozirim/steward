import json
import os
import unittest
from pathlib import Path
from unittest import mock

from helpers import Machine

from steward import phone
from steward import phonetools as tl
from steward.config import ConfigError

UI = """UI hierchary dumped to: /dev/tty<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node text="" class="android.widget.FrameLayout" clickable="false" bounds="[0,0][1080,2400]">
<node text="Welcome" class="android.widget.TextView" clickable="false" bounds="[100,200][980,300]" />
<node text="" content-desc="Sign in" resource-id="com.example:id/login" class="android.widget.Button" clickable="true" bounds="[100,1000][980,1100]" />
<node text="" class="android.widget.EditText" resource-id="com.example:id/email" clickable="true" bounds="[100,800][980,900]" />
<node text="Remember me" class="android.widget.CheckBox" checked="true" clickable="true" bounds="[100,1200][500,1300]" />
<node text="" class="android.view.View" clickable="false" bounds="[0,0][10,10]" />
</node></hierarchy>"""


class ToolsCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine()
        patch = mock.patch.dict(os.environ, {"STEWARD_ETC": str(self.machine.etc), "STEWARD_STATE": str(self.machine.state)})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.machine.close)


class ScreenTest(ToolsCase):
    def test_the_screen_is_described_with_points_to_tap(self):
        elements = tl.parse_ui(UI)
        self.assertEqual([(e["text"] or e["label"] or e["id"], e["x"], e["y"], e["tap"]) for e in elements],
                         [("Welcome", 540, 250, False), ("Sign in", 540, 1050, True), ("email", 540, 850, True),
                          ("Remember me", 300, 1250, True)])
        self.assertTrue(elements[2]["edit"] and elements[3]["on"])
        self.assertEqual(tl.find(elements, "sign IN")["y"], 1050)
        self.assertEqual(tl.find(elements, "remember")["x"], 300)
        self.assertEqual(tl.find(elements, "email")["y"], 850)
        with self.assertRaisesRegex(ConfigError, "nothing on the screen"):
            tl.find(elements, "Pay now")
        with self.assertRaisesRegex(ConfigError, "no description"):
            tl.parse_ui("ERROR: null root node")

    def test_typing_escapes_for_the_phone(self):
        sent = []
        with mock.patch.object(tl, "shell", side_effect=sent.append):
            tl.type_text("50% off & more")
        self.assertEqual(sent, ["input text '50%%soff%s&%smore'"])
        for bad in ("", "line\nbreak", "smile 😀"):
            with self.assertRaises(ConfigError):
                tl.type_text(bad)
        with self.assertRaisesRegex(ConfigError, "keys:"):
            tl.key("selfdestruct")


class OperatorTest(ToolsCase):
    def test_what_needs_the_operator(self):
        for command in ("rm -rf /sdcard/DCIM", "cd /sdcard && rm x", "pm uninstall com.bank", "pm clear com.chat",
                        "cmd package uninstall -k x", "content delete --uri content://sms", "settings delete global x",
                        "svc wifi disable", "reboot", "logcat -b all -c", "dd if=/dev/zero of=/sdcard/x",
                        "am broadcast -a android.intent.action.MASTER_CLEAR", "cmd wifi set-wifi-enabled disabled"):
            self.assertTrue(tl.needs_operator(command), command)
        for command in ("ls /sdcard", "pm list packages", "dumpsys battery", "am start -n a/.Main", "logcat -d -t 50",
                        "settings get global adb_enabled", "input tap 1 2", "cat /proc/meminfo", "getprop ro.build.rm"):
            self.assertFalse(tl.needs_operator(command), command)
        with self.assertRaisesRegex(ConfigError, "--operator-approved"):
            tl.run_shell("pm uninstall com.example", None)
        with mock.patch.object(tl, "adb") as sent, mock.patch.object(tl.events, "record_anywhere") as noted:
            tl.run_shell("pm uninstall com.example", "operator said yes")
        self.assertEqual(sent.call_args.args, ("shell", "pm uninstall com.example"))
        self.assertIn("operator said yes", noted.call_args.args[2])

    def test_app_ids_are_checked_before_they_reach_a_shell(self):
        for bad in ("com.x; rm -r /", "x", "com.x$(id)"):
            with self.assertRaises(ConfigError):
                tl.check_package(bad)
        self.assertEqual(tl.check_package("com.autoscope.app"), "com.autoscope.app")


class BuildTest(ToolsCase):
    def test_project_ids_from_either_config(self):
        folder = self.machine.home / "app"
        folder.mkdir()
        (folder / "app.config.ts").write_text(
            "export default { expo: { slug: 'x', android: { adaptiveIcon: {}, package: 'com.example.app', versionCode: 1 },\n"
            "  extra: { eas: { projectId: process.env.EAS_PROJECT_ID || '2b75d648-e343-485b-bdbe-dea99095f42d' } } } };\n")
        self.assertEqual(tl.project(folder), {"project": "2b75d648-e343-485b-bdbe-dea99095f42d", "package": "com.example.app"})
        (folder / "app.config.ts").unlink()
        (folder / "app.json").write_text(json.dumps({"expo": {"android": {"package": "com.example.json"},
                                                              "extra": {"eas": {"projectId": "p1"}}}}))
        self.assertEqual(tl.project(folder)["package"], "com.example.json")
        with self.assertRaisesRegex(ConfigError, "no Expo project"):
            tl.project(self.machine.home)

    def test_which_build_is_installed(self):
        def build(i, status, url="https://expo.dev/artifacts/eas/x.apk"):
            return {"id": f"{i}0000000-aaaa", "status": status, "artifacts": {"buildUrl": url}}
        found = [build(3, "IN_PROGRESS", None), build(2, "FINISHED", "https://expo.dev/x.aab"), build(1, "FINISHED")]
        self.assertEqual(tl.choose(found, None, False)["id"][:1], "1")
        self.assertEqual(tl.choose(found, None, True)["id"][:1], "3")
        self.assertEqual(tl.choose(found, "2000", False)["id"][:1], "2")
        with self.assertRaisesRegex(ConfigError, "no Android build"):
            tl.choose(found, "9", False)
        with self.assertRaisesRegex(ConfigError, "no finished"):
            tl.choose(found[:2], None, False)

    def test_waiting_follows_the_build_to_its_end(self):
        states = iter(["IN_PROGRESS", "FINISHED"])
        with mock.patch.object(tl, "builds", side_effect=lambda *_: [{"id": "b1", "status": next(states)}]), \
                mock.patch.object(tl.time, "sleep"):
            self.assertEqual(tl.wait_for("p", {"id": "b1", "status": "IN_QUEUE"}, 5, say=lambda _: None)["status"],
                             "FINISHED")
        with mock.patch.object(tl, "builds", return_value=[{"id": "b1", "status": "ERRORED"}]), \
                mock.patch.object(tl.time, "sleep"), self.assertRaisesRegex(ConfigError, "errored"):
            tl.wait_for("p", {"id": "b1", "status": "IN_QUEUE"}, 5, say=lambda _: None)

    def test_only_apks_are_stored_and_the_newest_kept(self):
        not_apk = self.machine.home / "notes.apk"
        not_apk.write_text("hello")
        with self.assertRaisesRegex(ConfigError, "not an APK"):
            tl.store_apk(not_apk)
        for n in range(5):
            apk = self.machine.home / f"app{n}.apk"
            apk.write_bytes(b"PK\x03\x04" + bytes([n]))
            os.utime(apk)
            stored = tl.store_apk(apk)
            self.assertTrue(apk.exists(), "a file from elsewhere is copied, not moved")
            os.utime(stored, (1000 + n, 1000 + n))
        self.assertEqual(sorted(p.name.split("-", 1)[1] for p in tl.apk_dir().glob("*.apk")),
                         ["app2.apk", "app3.apk", "app4.apk"])
        download = tl.apk_dir() / "expo-1234.apk"
        download.write_bytes(b"PK\x03\x04")
        tl.store_apk(download)
        self.assertFalse(download.exists(), "our own download is moved, so a big build is not kept twice")


class InstallTimeTest(unittest.TestCase):
    def test_big_builds_get_time_to_arrive(self):
        self.assertEqual(tl.install_seconds(1024 * 1024), 130)
        self.assertGreater(tl.install_seconds(209 * 1024 * 1024), 2100)
        self.assertEqual(tl.install_seconds(900 * 1024 * 1024), 3600)


class HealthTest(ToolsCase):
    def test_findings(self):
        problems = phone.health_problems({"storage_free_gb": 1.2, "temperature": 47.0, "patch": "2026-02-01"})
        self.assertEqual([p[0] for p in problems], ["phone storage", "phone battery", "phone security update"])
        self.assertEqual(phone.health_problems({"storage_free_gb": 151.0, "temperature": 30.0, "patch": "2026-06-01"}), [])


if __name__ == "__main__":
    unittest.main()
