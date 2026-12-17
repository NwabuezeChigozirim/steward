from steward import phone
from steward.shell import program, segments

NAME = "raw-phone"
SUMMARY = "The operator's phone is reached only through steward phone"
KINDS = {"shell"}

FIX = ("That phone is the operator's own, and adb reaches everything on it. Use steward phone (steward help phone). "
       "If it cannot do what you need, ask the operator.")


def check(event):
    for words in segments(event.command):
        name, args = program(words)
        if name == "docker" and any(a.split(":")[0] == phone.CONTAINER for a in args) and any(a in ("exec", "cp", "commit", "run") for a in args):
            return f"This works inside {phone.CONTAINER} directly. {FIX}"
        if name == "nsenter" and phone.CONTAINER in event.command:
            return f"This enters {phone.CONTAINER} directly. {FIX}"
    return None
