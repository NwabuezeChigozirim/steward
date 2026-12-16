import re

from steward import paths
from steward.shell import calls, written

NAME = "todo-files"
SUMMARY = "To-do files change only through steward todo"
KINDS = {"shell", "edit"}

CODE_WRITES = re.compile(r"write|open\(|unlink|remove|rename|dump\(|copy|>")


def todo_path(text: str) -> bool:
    return ".steward/todo" in text or f"{paths.machine_root()}/todo" in text


def check(event):
    message = ("To-do files change only through steward todo (add, note, snooze, done, drop, reopen), "
               "which validates them. Use that instead of editing the file.")
    if event.kind == "edit" and any(todo_path(p) for p in event.paths):
        return message
    if event.kind == "shell" and todo_path(event.command):
        for call in calls(event.command, event.cwd):
            code = re.match(r"python|node|perl|ruby", call.name) and todo_path(call.text) and CODE_WRITES.search(call.text)
            if code or any(todo_path(p) for p in written(call)):
                return message
    return None
