import re

from steward import access
from steward.shell import program, segments

NAME = "raw-firewall"
SUMMARY = "Firewall and SSH changes go through steward firewall and steward ssh"
KINDS = {"shell", "edit"}

UFW_CHANGES = {"allow", "deny", "reject", "limit", "delete", "insert", "prepend", "route", "default", "disable",
               "reset", "enable", "reload"}
TABLE_CHANGES = re.compile(r"^-(A|I|D|R|F|X|N|P|Z|E)$|^--(append|insert|delete|replace|flush|delete-chain|new-chain|policy)$")
SERVICES = re.compile(r"\b(ufw|ssh|sshd|fail2ban|docker)(\.service|\.socket)?\b")
PROTECTED_FILES = ("/etc/ssh/", "/etc/ufw/", "/etc/fail2ban/", "authorized_keys", "/etc/sudoers")
WRITES = re.compile(r"(>|\brm\b|\bmv\b|\bcp\b|\btee\b|\bsed\s+-i|\bchmod\b|\bln\b|\btruncate\b)")
FIX = ("Firewall and SSH changes can lock everyone out. Ask the operator, then use steward firewall or "
       "steward ssh apply, which revert automatically if access breaks.")


def check(event):
    if event.kind == "edit":
        if any(any(p in path for p in PROTECTED_FILES) or str(access.sshd_dir()) in path for path in event.paths):
            return "SSH, firewall, sudo and authorized-key files are managed through Steward. " + FIX
        return None
    for words in segments(event.command):
        name, args = program(words)
        if name == "ufw" and any(a in UFW_CHANGES for a in args[:3]):
            return f"ufw {' '.join(args[:3])} changes the firewall directly. {FIX}"
        if name in ("iptables", "ip6tables", "iptables-restore", "ip6tables-restore") and (
                name.endswith("restore") or any(TABLE_CHANGES.match(a) for a in args)):
            return f"{name} changes firewall rules directly. {FIX}"
        if name == "nft" and args[:1] and args[0] in ("add", "delete", "flush", "insert", "replace", "destroy", "-f"):
            return f"nft {args[0]} changes firewall rules directly. {FIX}"
        if name == "systemctl" and args[:1] and args[0] in ("stop", "disable", "mask", "kill") and \
                any(SERVICES.search(a) for a in args[1:]):
            return f"Stopping {', '.join(args[1:])} removes protection or access. {FIX}"
    if any(p in event.command for p in PROTECTED_FILES) and WRITES.search(event.command) \
            and not event.command.lstrip().startswith("steward "):
        return "SSH, firewall, sudo and authorized-key files are managed through Steward. " + FIX
    return None
