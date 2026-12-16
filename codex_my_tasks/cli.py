"""Command-line entry point for the Codex task sidebar."""

import os
import shutil
import sys
import tomllib

from . import __version__
from .terminal import INNER_MARKER, launch
from .ui import demo

_HELP = """usage: codex-my-tasks [CODEX OPTIONS] [PROMPT]
       codex-my-tasks resume [CODEX OPTIONS] [SESSION] [PROMPT]
       codex-my-tasks --demo | --help | --version
       codex-my-tasks --plain [CODEX ARGS]

Open Codex with the My tasks sidebar. Requires Codex and modern tmux.
F8 focuses tasks, F9 toggles the sidebar, j/k and arrows scroll,
and Escape returns to the composer. Use --plain for the native CLI.
"""
_COMMANDS = {
    "exec", "e", "review", "login", "logout", "mcp", "mcp-server", "app-server",
    "app", "completion", "sandbox", "debug", "apply", "a", "cloud", "features",
    "help", "feedback", "doctor", "update", "responses-api-proxy",
}
_VALUE_OPTIONS = {
    "--config", "--model", "--profile", "--image", "--sandbox", "--ask-for-approval",
    "--cd", "--add-dir", "--local-provider", "--enable", "--disable",
}
_SHORT_VALUES = "cmpisaC"


def inspect_args(args):
    """Return whether these are interactive args and preserve explicit title overrides."""
    config = []
    positional = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            break
        if arg in {"--help", "--version", "-h", "-V", "--json", "--jsonl", "--output-schema"}:
            return False, False
        option, equals, attached = arg.partition("=")
        if option in {"--json", "--jsonl", "--output-schema"}:
            return False, False
        short = arg.startswith("-") and not arg.startswith("--") and len(arg) > 1
        takes_value = option in _VALUE_OPTIONS or (short and arg[1] in _SHORT_VALUES)
        if takes_value:
            setting = option == "--config" or short and arg[1] == "c"
            if short and len(arg) > 2:
                value = arg[2:].removeprefix("=")
            elif equals:
                value = attached
            elif index < len(args):
                value = args[index]
                index += 1
            else:
                return False, False
            if setting:
                config.append(value)
            continue
        if short and any(flag in arg[1:] for flag in "hV"):
            return False, False
        if not arg.startswith("-") and not positional:
            if arg in _COMMANDS:
                return False, False
            positional = True
    return True, any(_sets_title(value) for value in config)


def _sets_title(value):
    key, _, _ = value.partition("=")
    key = key.strip().replace('"', "").replace("'", "")
    if key.replace(" ", "") in {"tui", "tui.terminal_title"}:
        return True
    try:
        table = tomllib.loads(value).get("tui", {})
    except (ValueError, RecursionError):
        return False
    return isinstance(table, dict) and "terminal_title" in table


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["--help"], ["-h"]):
        print(_HELP, end="")
        return 0
    if args == ["--version"]:
        print(f"codex-my-tasks {__version__}")
        return 0
    if args == ["--demo"]:
        demo()
        return 0
    plain = args[:1] == ["--plain"]
    if plain:
        args.pop(0)
    binary = shutil.which("codex")
    if binary is None:
        print("codex-my-tasks: install Codex and put codex on PATH.", file=sys.stderr)
        return 127
    try:
        same_executable = os.path.samefile(binary, sys.argv[0])
    except OSError:
        same_executable = False
    if same_executable or os.environ.get("CODEX_MY_TASKS_EXEC_PID") == str(os.getpid()):
        print("codex-my-tasks: PATH resolves codex to this launcher. Put the native codex first.",
              file=sys.stderr)
        return 126
    interactive, explicit_title = inspect_args(args)
    command = [os.path.abspath(binary), *args]
    if (plain or not interactive or os.environ.get("CODEX_MY_TASKS") == "0"
            or os.environ.get(INNER_MARKER) == "1"
            or not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty())):
        try:
            env = dict(os.environ, CODEX_MY_TASKS_EXEC_PID=str(os.getpid()))
            os.execve(command[0], command, env)
        except OSError:
            print("codex-my-tasks: could not start codex. Check the executable on PATH.", file=sys.stderr)
            return 126
    # Codex owns the status line, including its combined model and effort item.
    # A session-only title is the sole addition, unless the caller supplied one.
    if not explicit_title:
        command[1:1] = ["-c", 'tui.terminal_title=["session-id"]']
    return launch(command)
