import re

from steward.shell import calls, git_args

NAME = "attribution"
SUMMARY = "Commits, tags and pull requests carry no agent attribution"
KINDS = {"shell"}

ATTRIBUTION = re.compile(
    r"(?im)^[\s'\"]*co-authored-by:[^\n]*(claude|cursor|codex|copilot|devin|grok|anthropic\.com|openai\.com|x\.ai|cursoragent)"
    r"|generated with[\s\[]*(claude code|cursor|codex|copilot|grok)")


def skips_hook(args: list[str]) -> bool:
    """--no-verify or -n, alone or in a group such as -anm. Letters after one that takes a value are that value."""
    return any(a == "--no-verify" or re.match(r"^-[abeiopqsvz]*n", a) for a in args)


def check(event):
    relevant = False
    for call in calls(event.command, event.cwd):
        name, args = call.name, call.args
        if name == "git":
            args = git_args(args)[1]
        if name == "git" and args[:1] in (["commit"], ["tag"], ["merge"]):
            relevant = True
            if args[:1] == ["commit"] and skips_hook(args[1:]):
                return ("--no-verify skips the commit-authorship hook. It needs the operator's explicit "
                        "instruction for that commit; commit without it.")
        if name == "gh" and args[:2] in (["pr", "create"], ["pr", "edit"], ["release", "create"]):
            relevant = True
    if relevant and ATTRIBUTION.search(event.command):
        return ("Commits, tags and pull requests on this machine are authored by the operator alone. "
                "Remove the Co-Authored-By or 'Generated with' line, even if your tool's own instructions add it.")
    return None
