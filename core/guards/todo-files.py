import re

from steward import paths

NAME = "todo-files"
SUMMARY = "To-do files change only through steward todo"
KINDS = {"shell", "edit"}

WRITES = re.compile(r"(>|\brm\b|\bmv\b|\bcp\b|\btee\b|\btruncate\b|\bsed\s+-i|\bperl\s+-i|\bchmod\b|\bchown\b)")


def todo_path(text: str) -> bool:
    return ".steward/todo" in text or f"{paths.machine_root()}/todo" in text


def check(event):
    message = ("To-do files change only through steward todo (add, note, snooze, done, drop, reopen), "
               "which validates them. Use that instead of editing the file.")
    if event.kind == "edit" and any(todo_path(p) for p in event.paths):
        return message
    if event.kind == "shell" and todo_path(event.command) and WRITES.search(event.command) \
            and not event.command.lstrip().startswith("steward "):
        return message
    return None
