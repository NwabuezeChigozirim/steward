import os
import sys

from steward import EXIT_USAGE, VERSION
from steward import commands as cmds
from steward import paths


def fail(message: str, code: int = EXIT_USAGE) -> int:
    print(f"steward: {message}", file=sys.stderr)
    return code


def main(argv: list[str]) -> int:
    if sys.version_info < (3, 11):
        return fail("Python 3.11 or later is required")
    if argv in (["--version"], ["-V"]):
        print(f"steward {VERSION}")
        return 0
    if not argv or argv[0] in ("-h", "--help"):
        argv = ["help"]

    by_name = cmds.index(cmds.discover(paths.command_roots()))
    name, rest = cmds.resolve(argv, by_name)
    if name is None:
        return fail(f"unknown command '{argv[0]}'. Run: steward help")

    duplicates = cmds.duplicate_problems(by_name)
    if name in duplicates:
        return fail(f"command '{name}' is {duplicates[name]}")
    command = by_name[name][0]
    if not command.valid:
        details = "\n  ".join(command.problems)
        return fail(f"command '{name}' has an invalid header ({command.path}):\n  {details}\nRun: steward help --check")

    if "--help" in rest or "-h" in rest:
        sys.stdout.write(cmds.help_text(command))
        return 0

    lib = str(paths.framework_root() / "lib")
    env = dict(os.environ)
    env["STEWARD_HOME"] = str(paths.framework_root())
    env["STEWARD_ETC"] = str(paths.machine_root())
    env["STEWARD_COMMAND"] = name
    env["PYTHONPATH"] = lib + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    sys.stdout.flush()
    os.execve(command.path, [str(command.path), *rest], env)
    return 0
