"""Private tmux pane and layout entry point."""

from pathlib import Path
import subprocess
import sys

# The launcher runs this file in isolated Python mode from any caller directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_my_tasks import terminal, ui


def main():
    action, binary, directory = sys.argv[1:]
    tmux = terminal.Tmux(binary, directory)
    if action == "pane":
        terminal.run_pane(tmux)
    elif action == "sidebar":
        ui.run(tmux)
    elif action in {"focus", "toggle", "resize"}:
        try:
            terminal.layout(tmux, action)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # The window may have disappeared while a layout job was queued.


if __name__ == "__main__":
    main()
