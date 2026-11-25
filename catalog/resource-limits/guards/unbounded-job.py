import os
import re

from steward.shell import program, segments

NAME = "unbounded-job"
SUMMARY = "Builds, installs and test suites run inside a ceiling through steward run"
KINDS = {"shell"}

HEAVY = {
    "docker": {"build", "buildx"}, "npm": {"install", "ci", "run", "test"}, "pnpm": {"install", "build", "test", "run"},
    "yarn": {"install", "build", "test"}, "bun": {"install", "build", "test"}, "cargo": {"build", "test", "install"},
    "go": {"build", "test", "install"}, "mvn": None, "gradle": None, "make": None, "pytest": None,
    "tsc": None, "next": {"build"}, "vite": {"build"}, "webpack": None,
}


def check(event):
    for words in segments(event.command):
        first = os.path.basename(words[0])
        if first in ("steward", "systemd-run") or re.match(r"^STEWARD_", words[0]):
            continue
        name, args = program(words)
        if name in ("python", "python3") and args[:2] == ["-m", "pytest"]:
            name, args = "pytest", args[2:]
        if name == "docker" and args[:2] == ["compose", "build"]:
            args = ["build"]
        if name not in HEAVY:
            continue
        subcommands = HEAVY[name]
        if subcommands is None or (args and args[0] in subcommands):
            return (f"{name} {' '.join(args[:1])} can use the whole machine. Run it inside a ceiling: "
                    f"steward run -- {' '.join(words)}  (add --cpus N --memory 4G for a bigger budget)")
    return None
