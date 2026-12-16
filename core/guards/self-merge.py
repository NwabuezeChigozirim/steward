from pathlib import Path

from steward import paths
from steward.shell import calls

NAME = "self-merge"
SUMMARY = "Agents do not merge pull requests to the machine repository; the operator does"
KINDS = {"shell"}


def inside(directory: str, root: Path) -> bool:
    try:
        Path(directory or ".").resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def check(event):
    for call in calls(event.command, event.cwd):
        name, args = call.name, call.args
        merging = (name == "gh" and args[:2] == ["pr", "merge"]) or (
            name == "gh" and args[:1] == ["api"] and any(a.endswith("/merge") for a in args))
        if merging and (inside(call.cwd or event.cwd, paths.machine_root()) or str(paths.machine_root()) in event.command):
            return ("Rule and settings proposals to the machine repository are merged by the operator, never by an "
                    "agent (decision D30). Tell the operator the pull request is ready, with its link.")
    return None
