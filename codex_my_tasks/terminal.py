"""Launch Codex in a private tmux server and manage the two panes."""

import fcntl
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

SESSION = "tasks"
INNER_MARKER = "CODEX_MY_TASKS_INNER"
WORKER = Path(__file__).with_name("_worker.py").resolve()
PANE_ID = re.compile(r"%[0-9]+\Z")


class Tmux:
    def __init__(self, binary, directory):
        self.binary = binary
        self.directory = Path(directory)
        self.command = [binary, "-S", str(self.directory / "tmux"), "-f", "/dev/null"]
        self.env = os.environ.copy()
        self.env.pop("TMUX", None)
        self.env.pop("TMUX_PANE", None)

    def call(self, *args, start=False, payload=None):
        command = self.command if start else [*self.command, "-N"]
        return subprocess.check_output(
            [*command, *args], stderr=subprocess.DEVNULL, env=self.env,
            input=payload, timeout=3,
        ).decode("utf-8", "replace").removesuffix("\n")

    def get(self, target, template):
        try:
            return self.call("display-message", "-p", "-t", target, template)
        except (OSError, subprocess.SubprocessError):
            return ""

    def set(self, name, value):
        self.call("set-option", "-g", name, value)

    def worker(self, action):
        return [sys.executable, "-IB", str(WORKER), action, self.binary, str(self.directory)]

    def helper(self, action):
        # tmux expands formats before the shell sees this command.
        return shlex.join(self.worker(action)).replace("#", "##")

    def main_pane(self):
        main = self.get(SESSION, "#{@cmt_main}")
        return main if PANE_ID.fullmatch(main) else ""

    def pane_title(self, pane):
        return self.get(pane, "#{pane_title}") if PANE_ID.fullmatch(pane) else ""

    def focus_main(self, expected=None):
        main = self.main_pane()
        if main and (expected is None or expected == main):
            try:
                self.call("select-pane", "-t", main)
            except (OSError, subprocess.SubprocessError):
                pass


def layout(tmux, action):
    with (tmux.directory / "layout.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        main, side, hidden, width, height = tmux.call(
            "display-message", "-p", "-t", SESSION,
            "#{@cmt_main}|#{@cmt_side}|#{@cmt_hidden}|#{window_width}|#{window_height}",
        ).split("|")
        if not PANE_ID.fullmatch(main):
            return
        panes = tmux.call("list-panes", "-t", main, "-F", "#{pane_id}").splitlines()
        side = side if PANE_ID.fullmatch(side) and side != main and side in panes else ""
        width, height = int(width), int(height)
        if action == "toggle":
            hidden = "0" if hidden == "1" else "1"
            tmux.set("@cmt_hidden", hidden)
        elif action == "focus" and hidden == "1":
            hidden = "0"
            tmux.set("@cmt_hidden", hidden)
        if hidden == "1" or width < 60 or height < 8:
            if side:
                tmux.call("select-pane", "-t", main)
                tmux.call("kill-pane", "-t", side)
                tmux.set("@cmt_side", "")
            return
        side_width = str(min(48, max(26, width * 38 // 100)))
        if not side:
            side = tmux.call("split-window", "-dPh", "-l", side_width, "-t", main,
                             "-F", "#{pane_id}", "--", *tmux.worker("sidebar"))
            tmux.set("@cmt_side", side)
        elif action == "resize":
            tmux.call("resize-pane", "-t", side, "-x", side_width)
        if action == "focus":
            tmux.call("select-pane", "-t", side)


def _configure(tmux, size):
    main = tmux.call(
        "new-session", "-dP", "-F", "#{pane_id}", "-s", SESSION,
        "-x", str(size.columns), "-y", str(size.lines), "-e", f"{INNER_MARKER}=1",
        "--", *tmux.worker("pane"), start=True,
    )
    for name, value in {
        "status": "off", "prefix": "None", "prefix2": "None", "mouse": "on",
        "default-shell": "/bin/sh", "@cmt_main": main, "@cmt_side": "", "@cmt_hidden": "0",
    }.items():
        tmux.set(name, value)
    for name, value in {
        "escape-time": "50", "extended-keys": "always", "extended-keys-format": "csi-u",
    }.items():
        tmux.call("set-option", "-s", name, value)
    layout(tmux, "initial")
    for key, action in (("F8", "focus"), ("F9", "toggle")):
        tmux.call("bind-key", "-n", key, "run-shell", tmux.helper(action))
    in_main = "#{==:#{pane_id},#{@cmt_main}}"
    tmux.call("bind-key", "-n", "S-Enter", "if-shell", "-F", in_main,
              "send-keys -H 1b 5b 31 33 3b 32 75")
    tmux.call("bind-key", "-n", "Escape", "if-shell", "-F", in_main,
              "send-keys Escape", "select-pane -t " + main)
    tmux.call("set-hook", "-g", "window-resized",
              "run-shell -b " + shlex.quote(tmux.helper("resize")))
    tmux.call("set-hook", "-g", "pane-exited",
              'if-shell -F "#{==:#{hook_pane},#{@cmt_main}}" kill-server')


def run_pane(tmux):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.connect(str(tmux.directory / "argv"))
        with channel.makefile("rb") as source:
            request = source.readline()
        if not request.endswith(b"\n"):
            return
        command, cwd = json.loads(request)
        try:
            child = subprocess.Popen(command, cwd=cwd)
        except OSError:
            print("codex-my-tasks: could not start Codex.", file=sys.stderr)
            status = 127
        else:
            status = child.poll()
            while status is None:
                # A dead launcher closes the channel and the pane hangs up Codex.
                if select.select([channel], [], [], 0.2)[0] and not channel.recv(1):
                    return
                status = child.poll()
        channel.sendall(str(status).encode("ascii"))


def _wait_attached(tmux, client):
    deadline = time.monotonic() + 3
    while client.poll() is None and time.monotonic() < deadline:
        if tmux.call("list-clients", "-t", SESSION, "-F", "#{client_pid}"):
            return
        time.sleep(0.03)
    raise RuntimeError("could not attach the private terminal")


def _exit_status(channel, client):
    status = bytearray()
    channel.settimeout(0.2)
    while True:
        try:
            chunk = channel.recv(32)
        except TimeoutError:
            if client.poll() is not None:
                raise RuntimeError("the private terminal closed")
            continue
        if not chunk:
            break
        status.extend(chunk)
    try:
        code = int(status)
    except ValueError:
        raise RuntimeError("the private terminal closed") from None
    return code if code >= 0 else 128 - code


class _Shutdown(BaseException):
    def __init__(self, number):
        self.number = number


def _interrupt(number, _frame):
    raise _Shutdown(number)


def _serve(tmux, size, command):
    client = None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(tmux.directory / "argv"))
            listener.listen(1)
            listener.settimeout(3)
            _configure(tmux, size)
            channel, _ = listener.accept()
            with channel:
                client = subprocess.Popen(
                    [*tmux.command, "-N", "attach-session", "-E", "-t", SESSION], env=tmux.env,
                )
                _wait_attached(tmux, client)
                tmux.call("set-option", "-s", "exit-unattached", "on")
                # Only helper paths enter tmux commands. Pass argv and cwd over a private socket.
                payload = json.dumps([command, os.getcwd()]).encode() + b"\n"
                channel.settimeout(3)
                channel.sendall(payload)
                return _exit_status(channel, client)
    finally:
        try:
            tmux.call("kill-server")
        except (OSError, subprocess.SubprocessError):
            pass
        if client is not None:
            try:
                client.wait(timeout=2)
            except subprocess.TimeoutExpired:
                client.terminate()
                try:
                    client.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    client.kill()
                    client.wait()


def launch(command):
    binary = shutil.which("tmux")
    if binary is None:
        print("codex-my-tasks: install modern tmux or pass --plain to use Codex directly.", file=sys.stderr)
        return 127
    handlers = {}
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
        # Keep socket paths short even on platforms with long default temp paths.
        temporary_root = tempfile.gettempdir()
        if len(os.fsencode(temporary_root)) > 75:
            temporary_root = "/tmp"
        with tempfile.TemporaryDirectory(prefix="cmt-", dir=temporary_root) as directory:
            for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
                handlers[sig] = signal.signal(sig, _interrupt)
            return _serve(Tmux(os.path.abspath(binary), directory), size, command)
    except _Shutdown as error:
        return 128 + error.number
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        print("codex-my-tasks: private tmux session failed. Check your tmux version or use --plain.",
              file=sys.stderr)
        return 1
    finally:
        for sig, previous in handlers.items():
            signal.signal(sig, previous)
