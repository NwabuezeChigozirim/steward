import ipaddress
import os
import re
import subprocess
import unittest
from pathlib import Path

from helpers import ROOT, Machine

ALLOWED_ADDRESSES = ("127.", "0.0.0.0", "192.0.2.", "198.51.100.", "203.0.113.")
ALLOWED_EXACT = {"100.64.0.0"}  # the Tailscale address range itself; real tailnet addresses stay flagged
ALLOWED_EMAIL_DOMAINS = ("example.com", "example.org", "example.net")
PRIVATE_WORDS_FILE = Path(os.environ.get("STEWARD_PRIVATE_WORDS", "/etc/steward/private-words"))


def tracked_text_files():
    listing = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others",
                              "--exclude-standard"], capture_output=True, text=True, check=True).stdout
    for name in filter(None, listing.split("\0")):
        path = ROOT / name
        try:
            yield path, path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue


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
