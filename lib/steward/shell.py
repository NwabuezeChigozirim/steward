"""Read a shell command line the way the shell would, well enough for guards. It is a guide, not a full parser.

calls(command) lists every simple command the line would run, one Call each. It follows quotes, heredocs, pipes and
redirections, looks inside `bash -c`, `$(...)`, wrappers such as sudo, timeout and xargs, `steward run --` and
`docker exec`, and keeps text that is only data (a file being written, a search pattern) out of the list.
"""

import os
import re
from dataclasses import dataclass, field, replace

from steward import paths

ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "coproc"}
NOT_COMMANDS = {"for", "case", "select", "function", "fi", "done", "esac", "}", "in"}
SHELLS = {"bash", "sh", "zsh", "dash", "ash", "ksh"}
# Each wrapper runs another command. The set holds its options that take a separate value.
WRAPPERS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "--user", "--group"}, "doas": {"-u"},
    "nohup": set(), "setsid": set(), "builtin": set(), "time": {"-f", "-o"}, "exec": {"-a"}, "nice": {"-n"},
    "ionice": {"-c", "-n", "-p"}, "stdbuf": {"-i", "-o", "-e"}, "runuser": {"-u", "-g", "-G"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"}, "watch": {"-n", "--interval"},
    "systemd-run": {"-p", "-u", "-E", "--property", "--unit", "--slice", "--setenv", "--description"},
    "xargs": {"-n", "-P", "-I", "-L", "-d", "-a", "-s", "-E"}, "env": {"-u", "-C", "-S", "--unset", "--chdir"},
}
EXEC_VALUES = {"-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file", "--detach-keys", "--index"}
COMPOSE_VALUES = {"-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory",
                  "--parallel", "--ansi", "--progress"}
GIT_VALUES = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"}
MAX_DEPTH = 8


@dataclass
class Call:
    """One command the line would run. args exclude redirections; stages are the later commands of its pipeline."""
    name: str = ""
    args: list[str] = field(default_factory=list)
    assigns: list[str] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    text: str = ""           # heredoc or here-string fed to it, or the code after python -c
    stages: list["Call"] = field(default_factory=list)
    bounded: bool = False    # under steward run or systemd-run
    container: bool = False  # inside docker exec
    inside: str = ""         # the command whose $(...) runs it; "=" for an assignment
    cwd: str = ""            # working directory when known


@dataclass
class _Simple:
    words: list[str] = field(default_factory=list)
    subs: list[list["_Simple"]] = field(default_factory=list)
    redirects: list[tuple[str, str]] = field(default_factory=list)
    text: str = ""
    piped: bool = False


class _Scanner:
    def __init__(self, text: str, start: int = 0, nested: bool = False):
        self.text, self.i, self.nested = text, start, nested
        self.depth = 0
        self.found: list[_Simple] = []
        self.heredocs: list[tuple[_Simple, str, bool, bool]] = []
        self.current = _Simple()
        self.word: str | None = None
        self.quoted = False
        self.expect = ""

    def add(self, text: str) -> None:
        self.word = (self.word or "") + text

    def end_word(self) -> None:
        if self.word is None:
            return
        word, quoted, expect = self.word, self.quoted, self.expect
        self.word, self.quoted, self.expect = None, False, ""
        if expect in ("<<", "<<-"):
            self.heredocs.append((self.current, word, quoted, expect == "<<-"))
        elif expect == "<<<":
            self.current.text += word
        elif expect:
            self.current.redirects.append((expect, word))
        else:
            self.current.words.append(word)

    def end_command(self, piped: bool = False) -> None:
        self.end_word()
        simple = self.current
        if simple.words or simple.subs or simple.redirects or simple.text or any(h[0] is simple for h in self.heredocs):
            simple.piped = piped
            self.found.append(simple)
        self.current = _Simple()

    def read_heredocs(self) -> None:
        for simple, delimiter, quoted, strip in self.heredocs:
            lines = []
            while self.i < len(self.text):
                end = self.text.find("\n", self.i)
                end = len(self.text) if end < 0 else end
                line = self.text[self.i:end]
                self.i = end + 1
                if (line.lstrip("\t") if strip else line) == delimiter:
                    break
                lines.append(line)
            body = "\n".join(lines)
            simple.text += body
            if not quoted:
                simple.subs += _substitutions(body)
        self.heredocs = []

    def substitution(self, start: int) -> None:
        """Read a nested $(...) whose body starts at start."""
        inner = _Scanner(self.text, start, nested=True)
        self.current.subs.append(inner.scan())
        self.add(self.text[self.i:inner.i])
        self.i = inner.i

    def backtick(self) -> None:
        end = self.i + 1
        while end < len(self.text) and self.text[end] != "`":
            end += 2 if self.text[end] == "\\" else 1
        self.current.subs.append(_Scanner(self.text[self.i + 1:end].replace("\\`", "`")).scan())
        self.add(self.text[self.i:end + 1])
        self.i = end + 1

    def dollar(self) -> None:
        text = self.text
        if text.startswith("$((", self.i):
            end = text.find("))", self.i)
            end = len(text) if end < 0 else end + 2
            self.add(text[self.i:end])
            self.i = end
        elif text.startswith("$(", self.i):
            self.substitution(self.i + 2)
        elif text.startswith("${", self.i):
            end, level = self.i + 2, 1
            while end < len(text) and level:
                level += {"{": 1, "}": -1}.get(text[end], 0)
                end += 1
            body = text[self.i:end]
            self.current.subs += _substitutions(body)
            self.add(body)
            self.i = end
        else:
            self.add("$")
            self.i += 1

    def double_quotes(self) -> None:
        text = self.text
        self.add("")
        self.quoted = True
        self.i += 1
        while self.i < len(text) and text[self.i] != '"':
            char = text[self.i]
            if char == "\\" and self.i + 1 < len(text):
                follow = text[self.i + 1]
                self.add("" if follow == "\n" else follow if follow in '$`"\\' else "\\" + follow)
                self.i += 2
            elif char == "$":
                self.dollar()
            elif char == "`":
                self.backtick()
            else:
                self.add(char)
                self.i += 1
        self.i += 1

    def redirect(self) -> None:
        text = self.text
        if self.word is not None and self.word.isdigit() and not self.quoted:
            self.word = None
        else:
            self.end_word()
        if text.startswith(("<(", ">("), self.i):
            self.substitution(self.i + 2)
            return
        for op in ("&>>", "&>", "<<<", "<<-", "<<", "<&", "<>", "<", ">>", ">&", ">|", ">"):
            if text.startswith(op, self.i):
                self.expect = op
                self.i += len(op)
                return

    def scan(self) -> list[_Simple]:
        text = self.text
        while self.i < len(text):
            char = text[self.i]
            if char == "\\":
                if text.startswith("\\\n", self.i):
                    self.i += 2
                    continue
                self.add(text[self.i + 1:self.i + 2])
                self.quoted = True
                self.i += 2
            elif char == "'" or text.startswith("$'", self.i):
                escapes = char == "$"
                end = start = self.i + (2 if escapes else 1)
                while end < len(text) and text[end] != "'":
                    end += 2 if escapes and text[end] == "\\" else 1
                self.add(text[start:end])
                self.quoted = True
                self.i = end + 1
            elif char == '"':
                self.double_quotes()
            elif char == "$":
                self.dollar()
            elif char == "`":
                self.backtick()
            elif char == "#" and self.word is None:
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            elif char in " \t\r":
                self.end_word()
                self.i += 1
            elif char == "\n":
                self.end_command()
                self.i += 1
                if self.heredocs:
                    self.read_heredocs()
            elif char in "<>" or text.startswith("&>", self.i):
                self.redirect()
            elif char in "|&;":
                double = text.startswith(char * 2, self.i) or text.startswith("|&", self.i)
                self.end_command(piped=char == "|" and not text.startswith("||", self.i))
                self.i += 2 if double else 1
            elif char in "()":
                self.end_command()
                self.i += 1
                if char == "(":
                    self.depth += 1
                elif self.nested and self.depth == 0:
                    return self.found
                else:
                    self.depth = max(0, self.depth - 1)
            else:
                self.add(char)
                self.i += 1
        self.end_command()
        return self.found


def _substitutions(body: str) -> list[list[_Simple]]:
    """The $(...) and backtick commands in text the shell expands."""
    found, i = [], 0
    while i < len(body):
        if body[i] == "\\":
            i += 2
        elif body.startswith("$(", i) and not body.startswith("$((", i):
            inner = _Scanner(body, i + 2, nested=True)
            found.append(inner.scan())
            i = inner.i
        elif body[i] == "`":
            end = body.find("`", i + 1)
            if end < 0:
                break
            found.append(_Scanner(body[i + 1:end]).scan())
            i = end + 1
        else:
            i += 1
    return found


def skip_options(args: list[str], values: set[str]) -> int:
    """How many leading words are options, counting the separate values of the options in values."""
    index = 0
    while index < len(args) and args[index].startswith("-") and args[index] != "-":
        if args[index] == "--":
            return index + 1
        index += 2 if args[index] in values else 1
    return index


def compose_args(name: str, args: list[str]) -> list[str] | None:
    """The subcommand and arguments of docker compose, or None for another command."""
    if name == "docker" and args[:1] == ["compose"]:
        args = args[1:]
    elif name != "docker-compose":
        return None
    return args[skip_options(args, COMPOSE_VALUES):]


def git_args(args: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """Git's global options as (option, value) pairs, then the subcommand and its arguments."""
    options, index = [], 0
    while index < len(args) and args[index].startswith("-"):
        word = args[index]
        if word in GIT_VALUES:
            options.append((word, args[index + 1] if index + 1 < len(args) else ""))
            index += 2
        else:
            option, _, value = word.partition("=")
            options.append((option, value))
            index += 1
    return options, args[index:]


def join_cwd(cwd: str, target: str) -> str:
    """target seen from cwd; empty when it cannot be known."""
    target = re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/|$)", lambda _: str(paths.admin_home()), target)
    if "$" in target or "`" in target:
        return ""
    if os.path.isabs(target):
        return os.path.normpath(target)
    return os.path.normpath(os.path.join(cwd, target)) if cwd else ""


def _shell_script(args: list[str]) -> str | None:
    """The script given to bash -c, or None."""
    takes, index = False, 0
    while index < len(args) and args[index].startswith(("-", "+")):
        word = args[index]
        takes = takes or (not word.startswith("--") and "c" in word[1:])
        index += 2 if word in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file") else 1
    return args[index] if takes and index < len(args) else None


def _unwrap(call: Call, words: list[str]) -> None:
    """Set the call's name and arguments from words, past assignments, keywords and wrappers."""
    while words:
        name = os.path.basename(words[0])
        if ASSIGNMENT.match(words[0]):
            call.assigns.append(words[0])
            words = words[1:]
        elif name in KEYWORDS:
            words = words[1:]
        elif name in NOT_COMMANDS:
            return
        elif name in WRAPPERS:
            rest = words[1:]
            rest = rest[skip_options(rest, WRAPPERS[name]):]
            if name == "timeout":
                rest = rest[1:]
            command = rest
            while name == "env" and command and ASSIGNMENT.match(command[0]):
                command = command[1:]
            if not command:
                call.name, call.args = name, words[1:]
                return
            call.bounded = call.bounded or name == "systemd-run"
            words = rest
        elif name == "steward" and words[1:2] == ["run"] and "--" in words:
            call.bounded = True
            words = words[words.index("--") + 1:]
        else:
            call.name, call.args = name, words[1:]
            return


def _resolve(simple: _Simple, context: Call, before: _Simple | None, depth: int) -> tuple[Call, list[Call]]:
    """The command simple runs, then it and every command nested in it."""
    call = replace(context, name="", args=[], assigns=[], reads=[], writes=[], text=simple.text, stages=[])
    for op, target in simple.redirects:
        if op in ("<", "<>"):
            call.reads.append(target)
        elif op != "<&" and not (target.isdigit() or target == "-"):
            call.writes.append(target)
    _unwrap(call, simple.words)
    found = [call]
    if depth >= MAX_DEPTH:
        return call, found
    if call.name in SHELLS or call.name == "eval":
        script = " ".join(call.args) if call.name == "eval" else _shell_script(call.args)
        if script is None and not call.args[skip_options(call.args, {"-o", "-O"}):]:
            script = call.text or (before.text if before else "")
        if script:
            found += _expand(_Scanner(script).scan(), replace(call, text=""), depth + 1)
    elif re.fullmatch(r"python[\d.]*|node|perl|ruby", call.name):
        for flag in ("-c", "-e"):
            if flag in call.args:
                call.text += "\n".join(call.args[call.args.index(flag) + 1:][:1])
    compose = compose_args(call.name, call.args)
    execution = compose if compose is not None else call.args if call.name in ("docker", "podman") else []
    if execution[:1] == ["container"]:
        execution = execution[1:]
    if execution[:1] == ["exec"]:
        command = execution[1:][skip_options(execution[1:], EXEC_VALUES) + 1:]
        if command:
            context = replace(call, container=True, cwd="")
            found += _resolve(_Simple(words=command, text=simple.text), context, None, depth + 1)[1]
    return call, found


def _expand(simples: list[_Simple], context: Call, depth: int = 0) -> list[Call]:
    result, resolved = [], []
    cwd = context.cwd
    for index, simple in enumerate(simples):
        before = simples[index - 1] if index and simples[index - 1].piped else None
        call, found = _resolve(simple, replace(context, cwd=cwd), before, depth)
        resolved.append((call, found))
        result += found
        if depth < MAX_DEPTH:
            for sub in simple.subs:
                result += _expand(sub, replace(context, cwd=cwd, inside=call.name or "="), depth + 1)
        if call.name in ("cd", "pushd"):
            targets = [a for a in call.args if not a.startswith("-")]
            cwd = join_cwd(cwd, targets[0] if targets else "~")
    for index, (_, found) in enumerate(resolved):
        later, position = [], index
        while position + 1 < len(simples) and simples[position].piped:
            position += 1
            later.append(resolved[position][0])
        for call in found:
            call.stages = call.stages + later
    return result


def calls(command: str, cwd: str = "") -> list[Call]:
    """Every command this line would run, nested ones included."""
    try:
        return _expand(_Scanner(command).scan(), Call(cwd=cwd))
    except RecursionError:
        words = command.split()
        return [Call(name=os.path.basename(words[0]), args=words[1:], cwd=cwd)] if words else []


def written(call: Call) -> list[str]:
    """The paths this command writes, moves, deletes or changes."""
    plain = [a for a in call.args if not a.startswith("-")]
    found = list(call.writes)
    if call.name in ("rm", "mv", "tee", "truncate", "chmod", "chown", "unlink", "shred"):
        found += plain
    elif call.name in ("cp", "ln", "install", "rsync"):
        found += plain[-1:]
    elif call.name in ("sed", "perl") and any(re.match(r"-[a-zA-Z]*i|--in-place", a) for a in call.args):
        found += plain
    elif call.name == "dd":
        found += [a[3:] for a in call.args if a.startswith("of=")]
    return found


def segments(command: str) -> list[list[str]]:
    """Every command as a list of words, wrappers and assignments removed. Prefer calls(), which says more."""
    return [[call.name, *call.args] for call in calls(command) if call.name]


def program(words: list[str]) -> tuple[str, list[str]]:
    """Return the program name and its arguments, skipping wrappers and VAR=value prefixes."""
    call = Call()
    _unwrap(call, list(words))
    return call.name, call.args


def approved(command: str, guard: str) -> bool:
    """True when the command starts with STEWARD_APPROVED=<guard>, the logged override for operator-approved actions."""
    return re.match(rf"^\s*STEWARD_APPROVED={re.escape(guard)}(\s|$)", command) is not None
