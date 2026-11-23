import os
import re
from dataclasses import dataclass, field
from pathlib import Path

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
MAX_NAME_LENGTH = 40
MAX_SUMMARY_LENGTH = 80
RISK_LEVELS = ("low", "medium", "high", "critical")
REQUIRED_FIELDS = ("command", "summary", "writes", "risk")
OPTIONAL_FIELDS = ("needs",)
HEADER_SCAN_LINES = 60
TEMPLATE_MARKER = "Replace this paragraph:"


@dataclass
class Command:
    name: str
    path: Path
    source: str
    summary: str = ""
    writes: bool = False
    risk: str = ""
    needs: list[str] = field(default_factory=list)
    description: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    unfinished: bool = False

    @property
    def valid(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "summary": self.summary,
            "writes": self.writes,
            "risk": self.risk,
            "needs": self.needs,
            "source": self.source,
            "path": str(self.path),
            "valid": self.valid,
            "problems": self.problems,
            "unfinished": self.unfinished,
        }


def name_problems(name: str) -> list[str]:
    if len(name) > MAX_NAME_LENGTH:
        return [f"name is longer than {MAX_NAME_LENGTH} characters"]
    if not NAME_PATTERN.match(name):
        return ["name must be lowercase words joined by single hyphens, starting with a letter"]
    return []


def summary_problems(summary: str) -> list[str]:
    if not summary:
        return ["@summary is empty"]
    problems = []
    if len(summary) > MAX_SUMMARY_LENGTH:
        problems.append(f"@summary is longer than {MAX_SUMMARY_LENGTH} characters")
    if not summary[0].isupper():
        problems.append("@summary must start with a capital letter")
    if summary.endswith("."):
        problems.append("@summary must not end with a full stop")
    return problems


def parse_header(lines: list[str]) -> tuple[dict[str, str], list[str], list[str]]:
    fields: dict[str, str] = {}
    description: list[str] = []
    problems: list[str] = []
    if not lines or not lines[0].startswith("#!"):
        return fields, description, ["first line must be a #! interpreter line"]
    for line in lines[1:HEADER_SCAN_LINES]:
        if not line.startswith("#"):
            break
        body = line[1:]
        if body.startswith(" "):
            body = body[1:]
        if body.startswith("@"):
            key, _, value = body[1:].partition(" ")
            if description:
                problems.append(f"@{key} must come before the description")
            elif key not in REQUIRED_FIELDS + OPTIONAL_FIELDS:
                problems.append(f"unknown header field @{key}")
            elif key in fields:
                problems.append(f"@{key} appears twice")
            else:
                fields[key] = value.strip()
        elif not fields:
            problems.append("header fields must start on the line after the #! line")
            break
        else:
            description.append(body.rstrip())
    while description and not description[0]:
        description.pop(0)
    while description and not description[-1]:
        description.pop()
    return fields, description, problems


def load(path: Path, source: str) -> Command:
    command = Command(name=path.name, path=path, source=source)
    if "." in path.name:
        command.problems.append("command files have no extension")
    command.problems += name_problems(path.name)
    if not os.access(path, os.X_OK):
        command.problems.append("file is not executable")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        command.problems.append(f"cannot read file: {error}")
        return command

    fields, description, problems = parse_header(lines)
    command.problems += problems
    command.description = description
    for key in REQUIRED_FIELDS:
        if key not in fields:
            command.problems.append(f"missing @{key}")

    if "command" in fields and fields["command"] != path.name:
        command.problems.append(f"@command is '{fields['command']}' but the file is named '{path.name}'")
    if "summary" in fields:
        command.summary = fields["summary"]
        command.problems += summary_problems(command.summary)
    if "writes" in fields:
        if fields["writes"] not in ("yes", "no"):
            command.problems.append("@writes must be yes or no")
        command.writes = fields["writes"] == "yes"
    if "risk" in fields:
        command.risk = fields["risk"]
        if command.risk not in RISK_LEVELS:
            command.problems.append(f"@risk must be one of: {', '.join(RISK_LEVELS)}")
    if "needs" in fields:
        command.needs = fields["needs"].split()
        for need in command.needs:
            if name_problems(need):
                command.problems.append(f"@needs entry '{need}' is not a valid capability name")
    command.unfinished = any(line.startswith(TEMPLATE_MARKER) for line in description)
    if not any(line.startswith("Usage:") for line in description):
        command.problems.append("description must contain a line starting with 'Usage:'")
    return command


def discover(roots: list[tuple[str, Path]]) -> list[Command]:
    found = []
    for source, directory in roots:
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if path.name.startswith(".") or path.name == "__pycache__":
                continue
            if not path.is_file():
                broken = Command(name=path.name, path=path, source=source)
                broken.problems.append("only files belong in a commands directory")
                found.append(broken)
                continue
            found.append(load(path, source))
    return found


def index(commands: list[Command]) -> dict[str, list[Command]]:
    by_name: dict[str, list[Command]] = {}
    for command in commands:
        by_name.setdefault(command.name, []).append(command)
    return by_name


def duplicate_problems(by_name: dict[str, list[Command]]) -> dict[str, str]:
    return {
        name: "defined more than once: " + ", ".join(str(c.path) for c in found)
        for name, found in by_name.items()
        if len(found) > 1
    }


def resolve(words: list[str], by_name: dict[str, list[Command]]) -> tuple[str | None, list[str]]:
    if len(words) >= 2 and f"{words[0]}-{words[1]}" in by_name:
        return f"{words[0]}-{words[1]}", words[2:]
    if words and words[0] in by_name:
        return words[0], words[1:]
    return None, words


def help_text(command: Command) -> str:
    flags = [f"risk {command.risk}", "writes" if command.writes else "read-only"]
    if command.needs:
        flags.append("needs " + " ".join(command.needs))
    lines = [f"{command.name}: {command.summary}", f"({', '.join(flags)}; {command.source})", ""]
    lines += command.description
    return "\n".join(lines).rstrip() + "\n"
