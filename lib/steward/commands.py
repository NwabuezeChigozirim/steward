import os
import re
from dataclasses import dataclass, field
from pathlib import Path

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
MAX_NAME_LENGTH = 40
MAX_SUMMARY_LENGTH = 80
RISK_LEVELS = ("low", "medium", "high", "critical")
SEVERITIES = ("urgent", "normal", "minor")  # for checks, most serious first
HEADER_SCAN_LINES = 60
TEMPLATE_MARKER = "Replace this paragraph:"


@dataclass(frozen=True)
class Kind:
    field: str
    required: tuple[str, ...]
    optional: tuple[str, ...]
    needs_usage: bool


COMMAND = Kind("command", ("command", "summary", "writes", "risk"), ("needs",), needs_usage=True)
CHECK = Kind("check", ("check", "summary"), ("needs", "severity"), needs_usage=False)


@dataclass
class Entry:
    name: str
    path: Path
    source: str
    kind: Kind = COMMAND
    summary: str = ""
    writes: bool = False
    risk: str = ""
    needs: list[str] = field(default_factory=list)
    severity: str = "normal"
    description: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    unfinished: bool = False

    @property
    def valid(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict:
        data = {
            "kind": self.kind.field,
            "name": self.name,
            "summary": self.summary,
            "needs": self.needs,
            "source": self.source,
            "path": str(self.path),
            "valid": self.valid,
            "problems": self.problems,
            "unfinished": self.unfinished,
        }
        if self.kind is COMMAND:
            data.update(writes=self.writes, risk=self.risk)
        else:
            data.update(severity=self.severity)
        return data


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


def parse_header(lines: list[str], kind: Kind) -> tuple[dict[str, str], list[str], list[str]]:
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
            elif key not in kind.required + kind.optional:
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


def load(path: Path, source: str, kind: Kind = COMMAND) -> Entry:
    entry = Entry(name=path.name, path=path, source=source, kind=kind)
    if "." in path.name:
        entry.problems.append(f"{kind.field} files have no extension")
    entry.problems += name_problems(path.name)
    if not os.access(path, os.X_OK):
        entry.problems.append("file is not executable")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        entry.problems.append(f"cannot read file: {error}")
        return entry

    fields, description, problems = parse_header(lines, kind)
    entry.problems += problems
    entry.description = description
    for key in kind.required:
        if key not in fields:
            entry.problems.append(f"missing @{key}")

    if kind.field in fields and fields[kind.field] != path.name:
        entry.problems.append(f"@{kind.field} is '{fields[kind.field]}' but the file is named '{path.name}'")
    if "severity" in fields:
        entry.severity = fields["severity"]
        if entry.severity not in SEVERITIES:
            entry.problems.append(f"@severity must be one of {', '.join(SEVERITIES)}")
            entry.severity = "normal"
    if "summary" in fields:
        entry.summary = fields["summary"]
        entry.problems += summary_problems(entry.summary)
    if "writes" in fields:
        if fields["writes"] not in ("yes", "no"):
            entry.problems.append("@writes must be yes or no")
        entry.writes = fields["writes"] == "yes"
    if "risk" in fields:
        entry.risk = fields["risk"]
        if entry.risk not in RISK_LEVELS:
            entry.problems.append(f"@risk must be one of: {', '.join(RISK_LEVELS)}")
    if "needs" in fields:
        entry.needs = fields["needs"].split()
        for need in entry.needs:
            if name_problems(need):
                entry.problems.append(f"@needs entry '{need}' is not a valid capability name")
    entry.unfinished = any(line.startswith(TEMPLATE_MARKER) for line in description)
    if kind.needs_usage and not any(line.startswith("Usage:") for line in description):
        entry.problems.append("description must contain a line starting with 'Usage:'")
    if not kind.needs_usage and not description:
        entry.problems.append("description must say what is checked")
    return entry


def discover(roots: list[tuple[str, Path]], kind: Kind = COMMAND) -> list[Entry]:
    found = []
    for source, directory in roots:
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if path.name.startswith(".") or path.name == "__pycache__":
                continue
            if not path.is_file():
                broken = Entry(name=path.name, path=path, source=source, kind=kind)
                broken.problems.append(f"only files belong in a {kind.field}s directory")
                found.append(broken)
                continue
            found.append(load(path, source, kind))
    return found


def index(entries: list[Entry]) -> dict[str, list[Entry]]:
    by_name: dict[str, list[Entry]] = {}
    for entry in entries:
        by_name.setdefault(entry.name, []).append(entry)
    return by_name


def duplicate_problems(by_name: dict[str, list[Entry]]) -> dict[str, str]:
    return {
        name: "defined more than once: " + ", ".join(str(e.path) for e in found)
        for name, found in by_name.items()
        if len(found) > 1
    }


def resolve(words: list[str], by_name: dict[str, list[Entry]]) -> tuple[str | None, list[str]]:
    if len(words) >= 2 and f"{words[0]}-{words[1]}" in by_name:
        return f"{words[0]}-{words[1]}", words[2:]
    if words and words[0] in by_name:
        return words[0], words[1:]
    return None, words


def help_text(entry: Entry) -> str:
    if entry.kind is COMMAND:
        flags = [f"risk {entry.risk}", "writes" if entry.writes else "read-only"]
    else:
        flags = ["doctor check"]
    if entry.needs:
        flags.append("needs " + " ".join(entry.needs))
    lines = [f"{entry.name}: {entry.summary}", f"({', '.join(flags)}; {entry.source})", ""]
    lines += entry.description
    return "\n".join(lines).rstrip() + "\n"
