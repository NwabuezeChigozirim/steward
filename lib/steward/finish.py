"""The finishing check (D111): when an agent ends its turn, files it changed must be committed and pushed, or the
operator must be told that they are not.

Only files this session changed through an edit tool or a plain shell command are looked at, so the operator's
own uncommitted work never sets it off. A change made inside a script is not seen.
"""

import re
import subprocess
from pathlib import Path

from steward import paths

SAID = re.compile(r"(?i)\buncommitted\b|\bunpushed\b|(\b(not|nothing|never|without)|n't)\b[^.\n]{0,40}\b(commit|push|stag)|"
                  r"\bcommitted (it |them |this )?(only )?locally\b|\blocal (commit|branch|only)\b|\bstays? local\b|"
                  r"\b(want|should|shall|ok for|okay for) (me|i)\b[^.?\n]{0,80}\b(commit|push|pull request)")


def git(folder: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(folder), *args], capture_output=True,
                                text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def repository(path: str) -> Path | None:
    """The Git repository of a file in a project or the machine repository."""
    file = Path(path)
    for root in (paths.workspaces_root(), paths.machine_root()):
        if file.is_relative_to(root):
            for folder in file.parents:
                if (folder / ".git").exists():
                    return folder
                if folder == root:
                    break
    return None


def unfinished(touched: list[str]) -> tuple[list[str], dict[Path, int]]:
    """The touched files that are not committed, and how many commits each of their repositories has not pushed."""
    groups: dict[Path, list[str]] = {}
    for path in dict.fromkeys(touched):
        repo = repository(path)
        if repo:
            groups.setdefault(repo, []).append(path)
    files, unpushed = [], {}
    for repo, members in groups.items():
        changed = git(repo, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--", *members)
        files += [str(repo / entry[3:]) for entry in (changed or "").split("\0") if len(entry) > 3]
        if (git(repo, "remote") or "").strip():
            count = (git(repo, "rev-list", "--count", "HEAD", "--not", "--remotes") or "0").strip()
            if count.isdigit() and int(count):
                unpushed[repo] = int(count)
    return files, unpushed


def reminder(files: list[str], unpushed: dict[Path, int]) -> str:
    shown = ", ".join(files[:6]) + (f" and {len(files) - 6} more" if len(files) > 6 else "")
    parts = ([f"you changed files that are not committed: {shown}"] if files else []) + \
            [f"{repo} has {count} commits that are not pushed" for repo, count in unpushed.items()]
    return ("Before you finish: " + "; ".join(parts) + ". Commit and push when the operator has approved that or it is "
            "part of the task; otherwise leave them and tell the operator plainly what is not committed or not pushed, and why. "
            "Do not repeat your whole report: add only this.")
