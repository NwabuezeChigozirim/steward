from steward import tools

NAME = "pipe-to-shell"
SUMMARY = "Downloads are never piped into a shell; tools are installed pinned and verified"
KINDS = {"shell"}


def check(event):
    if tools.PIPE_TO_SHELL.search(event.command):
        return ("Piping a download straight into a shell runs whatever the server sends, unverified. Download a pinned "
                "version, check its SHA-256, and install with: steward tool add <name> --version V --url ... "
                "--sha256 ... --command NAME=PATH --purpose \"...\" (or --apt / --npm PACKAGE@VERSION)")
    return None
