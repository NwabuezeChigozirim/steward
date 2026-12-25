import ipaddress
import json
import os
import re
import subprocess
import unittest
from pathlib import Path

from helpers import BARRIER, ROOT, Machine

ALLOWED_ADDRESSES = ("127.", "0.0.0.0", "192.0.2.", "198.51.100.", "203.0.113.")
ALLOWED_EXACT = {"100.64.0.0"}  # the Tailscale address range itself; real tailnet addresses stay flagged
ALLOWED_EMAIL_DOMAINS = ("example.com", "example.org", "example.net")
PRIVATE_WORDS_FILE = Path(os.environ.get("STEWARD_PRIVATE_WORDS", "/etc/steward/private-words"))


def tracked_text_files():
    listing = subprocess.run(["git", "-c", f"safe.directory={ROOT}", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others",
                              "--exclude-standard"], capture_output=True, text=True, check=True).stdout
    for name in filter(None, listing.split("\0")):
        path = ROOT / name
        try:
            yield path, path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue


class BarrierTest(unittest.TestCase):
    """The tests run on live machines, as root: they may read services, never change them."""

    def test_changing_a_service_is_refused_and_reading_is_not(self):
        for command in (["systemctl", "restart", "no-such-unit"], ["docker", "rm", "no-such-container"]):
            if (Path(BARRIER.name) / command[0]).exists():
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, 97, command)
                self.assertIn("tried to change this machine", result.stderr)
                self.assertNotEqual(subprocess.run([command[0], "--version"], capture_output=True).returncode, 97)


class RepositoryTest(unittest.TestCase):
    def test_core_commands_are_valid_and_finished(self):
        machine = Machine()
        try:
            result = machine.run("help", "--check")
        finally:
            machine.close()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_nothing_personal(self):
        """D6: no addresses, email addresses or machine-specific words in the framework."""
        words = []
        if PRIVATE_WORDS_FILE.is_file():
            words = [w.strip().lower() for w in PRIVATE_WORDS_FILE.read_text().splitlines()
                     if w.strip() and not w.startswith("#")]
        found = []
        for path, text in tracked_text_files():
            for match in re.finditer(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
                try:
                    ipaddress.ip_address(match.group())
                except ValueError:
                    continue
                if not match.group().startswith(ALLOWED_ADDRESSES) and match.group() not in ALLOWED_EXACT:
                    found.append(f"{path}: address {match.group()}")
            for match in re.finditer(r"[\w.+-]+@((?:[\w-]+\.)+[A-Za-z]{2,})\b", text):
                if match.group(1).lower() not in ALLOWED_EMAIL_DOMAINS:
                    found.append(f"{path}: email address {match.group()}")
            lowered = text.lower()
            for word in words:
                if word in lowered:
                    found.append(f"{path}: private word '{word}'")
        self.assertEqual(found, [], "personal data in the framework:\n" + "\n".join(found))


if __name__ == "__main__":
    unittest.main()


class CapabilityFoldersTest(unittest.TestCase):
    """Every capability is complete and valid, whether or not any machine enables it."""

    def test_every_capability_is_valid(self):
        from steward import commands as cmds
        from steward import guards as guard_module
        problems = []
        roots = [ROOT / "catalog", ROOT / "capabilities"]
        for base in roots:
            if not base.is_dir():
                continue
            for folder in sorted(base.iterdir()):
                if not folder.is_dir() or not (folder / "capability.json").is_file():
                    continue
                name = folder.name
                try:
                    manifest = json.loads((folder / "capability.json").read_text())
                    if manifest.get("name") != name or not manifest.get("summary"):
                        problems.append(f"{name}: capability.json needs its own name and a summary")
                    if set(manifest) - {"_note", "name", "summary", "requires", "settings", "slot"}:
                        problems.append(f"{name}: capability.json has unknown keys")
                except (OSError, ValueError) as error:
                    problems.append(f"{name}: capability.json unreadable: {error}")
                for required in ("policy.md", "README.md"):
                    if not (folder / required).is_file():
                        problems.append(f"{name}: missing {required}")
                for script in ("install", "uninstall"):
                    if not os.access(folder / script, os.X_OK):
                        problems.append(f"{name}: {script} missing or not executable")
                for kind, sub in ((cmds.COMMAND, "commands"), (cmds.CHECK, "checks")):
                    for entry in cmds.discover([(name, folder / sub)], kind):
                        problems += [f"{name}/{sub}/{entry.name}: {p}" for p in entry.problems]
                for path in sorted((folder / "guards").glob("*.py")) if (folder / "guards").is_dir() else []:
                    guard = guard_module.load(path, name)
                    problems += [f"{name}/guards/{path.name}: {p}" for p in guard.problems]
        self.assertEqual(problems, [])
