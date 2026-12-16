"""Stage a task reply in an identified, empty Codex composer."""

import os
import re
import shlex
import stat
import subprocess
from uuid import uuid4

from .session import task_reply, title_pin
from .terminal import PANE_ID, SESSION

_FIELDS = (
    "pane_id", "@cmt_main", "@cmt_side", "session_name", "session_id", "pid",
    "session_attached", "session_windows", "window_active", "pane_active", "pane_dead",
    "pane_in_mode", "bracket_paste_flag", "cursor_flag", "cursor_x", "cursor_y",
    "pane_width", "pane_height", "pane_title",
)
_FORMAT = "\t".join("#{" + field + "}" for field in (*_FIELDS, "pane_start_command"))
_SGR = re.compile(r"\x1b\[([0-9;:]*)m")
_GREYS = {"8", *(str(index) for index in range(232, 251))}
_COLOURS = {str(index) for index in range(30, 38)}
_SIZE = re.compile(r"[0-9]{1,5}")
_PLACEHOLDER = "Ask Codex to do anything"
_PROMPT = re.compile(r"( *)›(?: +(" + _PLACEHOLDER + r"))? *")
_RULE = re.compile(r" *─{2,} *")
_MODEL = re.compile(
    r"[a-z0-9][a-z0-9._-]{0,80}(?: \(?((?:reasoning: )?(?:default|auto|none|off|"
    r"minimal|low|medium|med|high|x[-_ ]?high|extra[-_ ]high|max))\)?)?",
    re.I | re.ASCII,
)
_CONTEXT = re.compile(r"(?:(?:ctx|context) )?\d{1,3}(?:\.\d+)?% (?:context )?left", re.I)
_HELP = re.compile(r"(?:← for agents(?: · )?)?(?:\? for shortcuts)?", re.I)
_OVERLAY = re.compile(
    r"^\s*(?:(?:[•›│] )?(?:approval required|request for approval|waiting for approval|"
    r"would you like to (?:run|approve)|do you want to (?:run|allow)|allow this command|"
    r"press enter to (?:confirm|select|submit)|"
    r"esc to (?:cancel|dismiss|close)|select an option|answer the question|"
    r"\d+ of \d+ questions?|working(?:\b|…)|running(?:\b|…)))", re.I,
)
_FALLBACK = "Esc · Reply in native Codex"
_CHANGED = "Task changed · Select it again"
_BUSY = "Composer unavailable · Use Esc"


def _private_deck(tmux):
    parts = os.environ.get("TMUX", "").rsplit(",", 2)
    side = os.environ.get("TMUX_PANE", "")
    if len(parts) != 3 or not PANE_ID.fullmatch(side):
        return None
    socket, pid, session = parts
    path = tmux.directory / "tmux"
    if (str(path) != socket or not path.is_absolute()
            or not re.fullmatch(r"[1-9][0-9]{0,9}", pid) or not _SIZE.fullmatch(session)):
        return None
    try:
        directory, endpoint, listener = (item.lstat() for item in (path.parent, path, path.with_name("argv")))
    except OSError:
        return None
    if (not stat.S_ISDIR(directory.st_mode) or stat.S_IMODE(directory.st_mode) != 0o700
            or not stat.S_ISSOCK(endpoint.st_mode) or not stat.S_ISSOCK(listener.st_mode)
            or any(item.st_uid != os.geteuid() for item in (directory, endpoint, listener))):
        return None
    return pid, "$" + session, side


def _pane(tmux, deck, main):
    pid, session, side = deck
    fields = tmux.get(main, _FORMAT).split("\t")
    if len(fields) != len(_FIELDS) + 1:
        return None
    pane = dict(zip(_FIELDS, fields))
    expected = {
        "pane_id": main, "@cmt_main": main, "@cmt_side": side, "session_name": SESSION,
        "session_id": session, "pid": pid, "session_attached": "1", "session_windows": "1",
        "window_active": "1", "pane_active": "0", "pane_dead": "0", "pane_in_mode": "0",
        "bracket_paste_flag": "1", "cursor_flag": "1",
    }
    if any(pane[key] != value for key, value in expected.items()):
        return None
    if not all(_SIZE.fullmatch(pane[key]) for key in ("cursor_x", "cursor_y", "pane_width", "pane_height")):
        return None
    if shlex.split(fields[-1]) != tmux.worker("pane"):
        return None
    active = tmux.get(side, "#{pane_id}\t#{session_id}\t#{pane_active}\t#{pane_in_mode}")
    return pane if active == f"{side}\t{session}\t1\t0" else None


def _muted_placeholder(line, start):
    position = 0
    dim = grey = False
    for part in re.split(r"(\x1b\[[0-9;:]*m)", line):
        sgr = _SGR.fullmatch(part)
        if not sgr:
            if part and position + len(part.rstrip(" ")) > start and not (dim or grey):
                return False
            position += len(part)
            continue
        codes = sgr[1].split(";")
        while codes:
            code = codes.pop(0)
            if code in {"", "0"}:
                dim = grey = False
            elif code == "2":
                dim = True
            elif code in {"1", "22"}:
                dim = False
            elif code == "90":
                grey = True
            elif code == "39" or code in _COLOURS:
                grey = False
            elif code in {"38", "48", "58"}:
                mode = codes.pop(0) if codes else ""
                is_grey = False
                if mode == "5" and codes:
                    is_grey = codes.pop(0) in _GREYS
                elif mode == "2" and len(codes) >= 3:
                    red, green, blue, *codes = codes
                    is_grey = red == green == blue and red.isdecimal() and 0 < int(red) < 225
                if code == "38":
                    grey = is_grey
            elif code.startswith("38:"):
                colour = code.split(":")
                grey = len(colour) == 3 and colour[1] == "5" and colour[2] in _GREYS
    return True


def _footer(lines):
    fields = [part.strip() for part in " ".join(lines).split("·")]
    if fields[0] and _MODEL.fullmatch(fields[0]) and fields[0].lower() not in {"working", "running", "offline"}:
        fields.pop(0)
        has_context = bool(fields and _CONTEXT.fullmatch(fields[0]))
        if has_context:
            fields.pop(0)
        is_ready = bool(fields and fields[0] in {"Ready", "Idle", "Done", "Interrupted"})
        if is_ready:
            fields.pop(0)
        return (has_context or is_ready) and _HELP.fullmatch(" · ".join(fields)) is not None
    return _HELP.fullmatch(" · ".join(fields)) is not None


def _ready(tmux, main, pane):
    height, row, column = (int(pane[key]) for key in ("pane_height", "cursor_y", "cursor_x"))
    start = max(0, height - 12)
    if not start < row < height - 1:
        return False
    captured = tmux.call("capture-pane", "-p", "-e", "-t", main, "-S", str(start), "-E", str(height - 1))
    lines = captured.split("\n")
    if len(lines) != height - start:
        return False
    plain = [_SGR.sub("", line) for line in lines]
    if any(any(ord(char) < 32 or 127 <= ord(char) < 160 for char in line) for line in plain):
        return False
    cursor = row - start
    prompt = _PROMPT.fullmatch(plain[cursor])
    if not prompt or column != len(prompt[1]) + 2:
        return False
    if prompt[2] and not _muted_placeholder(lines[cursor], prompt.start(2)):
        return False
    if any(_OVERLAY.match(line) for line in plain[max(0, cursor - 4):cursor]):
        return False
    below = plain[cursor + 1:]
    if _RULE.fullmatch(below[0]):
        below = below[1:]
    elif not _RULE.fullmatch(plain[cursor - 1]):
        return False
    footer = [line.strip() for line in below if line.strip()]
    if not footer:
        return False
    # Standard status and help can be on separate rows or wrap at pane width.
    return any(_footer(footer[:count]) and _HELP.fullmatch(" · ".join(footer[count:]))
               for count in range(1, min(4, len(footer)) + 1))


def _deliver(tmux, deck, main, pane, buffer):
    # Recheck the target in tmux's command queue before it can enqueue a paste.
    # All interpolated values are known literals, validated IDs or numeric fields.
    active = "#{P:#{?pane_active,#{pane_id},}}"
    actual = "|".join((active, *("#{" + field + "}" for field in _FIELDS)))
    expected = "|".join((deck[2], *(pane[field] for field in _FIELDS)))
    condition = "#{==:" + actual + "," + expected + "}"
    command = f"paste-buffer -d -p -b {buffer} -t {main} ; display-message -p draft-staged"
    return tmux.call("if-shell", "-F", "-t", main, condition, command,
                     "display-message -p draft-changed") == "draft-staged"


def stage(tmux, reader, main, thread, index, task, action, option=None):
    if not PANE_ID.fullmatch(main) or len(thread) != 36 or title_pin(thread) != thread:
        return False, _CHANGED
    if task.get("status") != "open" or not (reply := task_reply(task, action, option)):
        return False, _FALLBACK

    def verify(deck):
        pane = _pane(tmux, deck, main)
        if not pane:
            return None, _BUSY
        current, snapshot = reader.snapshot(pane["pane_title"], for_draft=True)
        rows = snapshot.get("tasks", ())
        if current != thread or not 0 <= index < len(rows) or rows[index] != task:
            return None, _CHANGED
        if snapshot.get("review") or not _ready(tmux, main, pane):
            return None, _BUSY
        return (pane, reader.binding, reader.stamp), ""

    buffer = "task-draft-" + uuid4().hex
    attempted = delivered = False
    try:
        deck = _private_deck(tmux)
        if not deck or main == deck[2]:
            return False, _FALLBACK
        first, error = verify(deck)
        if first is None:
            return False, error
        attempted = True
        payload = (reply + (" " if action == "answer" else "")).encode("utf-8")
        tmux.call("load-buffer", "-b", buffer, "-", payload=payload)
        current, error = verify(deck)
        if current != first:
            return False, error or _CHANGED
        delivered = _deliver(tmux, deck, main, current[0], buffer)
        if not delivered:
            return False, "Check the composer in Codex"
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, "Check the composer in Codex"
    finally:
        if attempted and not delivered:
            try:
                tmux.call("delete-buffer", "-b", buffer)
            except (OSError, subprocess.SubprocessError):
                pass
    return True, "Finish your reply in Codex" if action == "answer" else "Review your draft in Codex"
