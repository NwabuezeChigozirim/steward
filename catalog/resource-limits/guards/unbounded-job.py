import re
import shlex

from steward.shell import calls, compose_args, skip_options

NAME = "unbounded-job"
SUMMARY = "Builds, installs and test suites run inside a ceiling through steward run"
KINDS = {"shell"}

HEAVY = {
    "npm": {"install", "i", "ci", "run", "test"}, "pnpm": {"install", "i", "build", "test", "run"},
    "yarn": {"install", "build", "test"}, "bun": {"install", "build", "test"}, "cargo": {"build", "test", "install"},
    "go": {"build", "test", "install"}, "mvn": None, "gradle": None, "gradlew": None, "make": None, "pytest": None,
    "tsc": None, "next": {"build"}, "vite": {"build"}, "webpack": None,
}
# Options of the package managers that take a separate value and may come before the subcommand.
VALUES = {"--prefix", "--filter", "-F", "-C", "--dir", "-w", "--workspace", "--cwd"}
RUNNERS = {"npx", "pnpx", "bunx"}
ONLY_ASKS = {"--version", "--help", "-h", "-V"}


def heavy(name: str, args: list[str]) -> str:
    """The heavy part of the command, as a short label, or an empty string."""
    if re.fullmatch(r"python[\d.]*", name) and args[:2] == ["-m", "pytest"]:
        name, args = "pytest", args[2:]
    if name in RUNNERS or (name in ("npm", "pnpm", "yarn", "bun") and args[:1] in (["exec"], ["dlx"], ["x"])):
        rest = args if name in RUNNERS else args[1:]
        rest = rest[skip_options(rest, {"-p", "--package"}):]
        if not rest:
            return ""
        name, args = re.sub(r"(?<=.)@.*$", "", rest[0]), rest[1:]
    compose = compose_args(name, args)
    if compose is not None:
        building = compose[:1] == ["build"] or (compose[:1] == ["up"] and "--build" in compose)
        return f"docker compose {compose[0]}" if building else ""
    if name == "docker":
        building = args[:1] == ["build"] or args[:2] in (["buildx", "build"], ["buildx", "bake"], ["image", "build"])
        return f"docker {args[0]}" if building else ""
    if name not in HEAVY or (args and set(args) <= ONLY_ASKS):
        return ""
    if HEAVY[name] is None:
        return name
    args = args[skip_options(args, VALUES):]
    if not args or args[0] not in HEAVY[name] or args == ["run"]:
        return ""
    return f"{name} {args[0]}"


def check(event):
    for call in calls(event.command, event.cwd):
        if call.bounded or call.container or any(a.startswith("STEWARD_") for a in call.assigns):
            continue
        label = heavy(call.name, call.args)
        if label:
            return (f"{label} can use the whole machine. Run it inside a ceiling: "
                    f"steward run -- {shlex.join([call.name, *call.args])}  "
                    "(add --cpus N --memory 4G for a bigger budget)")
    return None
