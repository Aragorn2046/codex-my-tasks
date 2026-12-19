"""Render the My tasks pane and handle its local scroll keys."""

import os
import re
import select
import sys
import termios
import time
import tty
import unicodedata as ud
from typing import NamedTuple

from .draft import stage
from .session import Reader, _text


def cells(value):
    """Yield terminal clusters and widths, including emoji and combining marks."""
    cluster = ""
    width = 0
    regional = False
    join = False
    for char in value:
        code = ord(char)
        flag = 0x1F1E6 <= code <= 0x1F1FF
        if char == "\u200d":
            join = bool(cluster and emoji_base(cluster[0]))
            continue
        if ud.category(char) in ("Mn", "Me", "Mc") or 0x1160 <= code <= 0x11FF:
            if cluster:
                cluster += char
                if char == "\u20e3" or (char == "\ufe0f" and emoji_base(cluster[0])):
                    width = max(2, width)
            continue
        joined = join and emoji_base(char)
        modifier = cluster and emoji_base(cluster[0]) and 0x1F3FB <= code <= 0x1F3FF
        if cluster and (modifier or (flag and regional) or joined):
            cluster += ("\u200d" if joined else "") + char
            width = max(width, 2 if flag else char_width(char))
            regional = False
            join = False
            continue
        if cluster:
            yield cluster, width
        cluster, width = char, char_width(char)
        regional = flag
        join = False
    if cluster:
        yield cluster, width


def char_width(char):
    return 2 if ud.east_asian_width(char) in ("W", "F") else 1


def emoji_base(char):
    code = ord(char)
    return (
        0x1F000 <= code <= 0x1FAFF or 0x2194 <= code <= 0x2BFF
        or char in "©®™〰〽㊗㊙"
    )


def cell_width(value):
    return sum(width for _, width in cells(value))


def clip(value, limit):
    kept = []
    for cluster, width in cells(value):
        if width > limit:
            break
        kept.append(cluster)
        limit -= width
    return "".join(kept)


def wrap(value, limit):
    """Wrap words and split long runs at display-cell boundaries."""
    if limit < 1:
        return [""]
    lines = []
    for paragraph in value.split("\n"):
        line = ""
        width = 0
        spacing = ""
        for word in re.findall(r"\s+|\S+", paragraph):
            if word.isspace():
                spacing = word
                continue
            size = cell_width(word)
            gap = cell_width(spacing)
            if line and width + gap + size > limit:
                lines.append(line)
                line, width, spacing = "", 0, ""
            if spacing:
                padding = clip(spacing, max(0, limit - width - min(limit, size)))
                line += padding
                width += cell_width(padding)
                spacing = ""
            for cluster, span in cells(word):
                if span > limit:
                    cluster, span = "�", 1
                if width + span > limit:
                    lines.append(line)
                    line, width = "", 0
                line += cluster
                width += span
        lines.append(line)
    return lines

KEYS = {
    b"j": "down", b"k": "up",
    b"\x1b[A": "up", b"\x1b[B": "down", b"\x1bOA": "up", b"\x1bOB": "down",
    b"\x1b[5~": "pageup", b"\x1b[6~": "pagedown",
}
INPUT_CSI = re.compile(rb"\x1b[\[O][0-?]*[ -/]*[@-~]")


MOUSE = re.compile(rb"\x1b\[<([0-9]{1,3});([1-9][0-9]{0,5});([1-9][0-9]{0,5})([Mm])\Z")
CSI_END = re.compile(rb"[@-~]")
OSC_END = re.compile(rb"\x1b\\|\x07")
CONTROL_END = re.compile(rb"\x1b\\")


class Mouse(NamedTuple):
    kind: str
    x: int
    y: int


class Keys:
    def __init__(self):
        self.pending = b""
        self.deadline = None
        self.pasting = False
        self.control_end = None
        self.discard_csi = False

    def feed(self, data, now):
        self.pending += data
        result = []
        while self.pending:
            if self.control_end:
                end = self.control_end.search(self.pending)
                if end is None:
                    self.pending = self.pending[-1:]
                    break
                self.pending = self.pending[end.end():]
                self.control_end = None
                continue
            if self.discard_csi:
                end = CSI_END.search(self.pending)
                self.pending = self.pending[end.end():] if end else b""
                self.discard_csi = end is None
                continue
            if self.pasting:
                end = self.pending.find(b"\x1b[201~")
                if end == -1:
                    self.pending = self.pending[-5:]
                    break
                self.pending = self.pending[end + 6:]
                self.pasting = False
                continue
            if self.pending[0] == 0x9B:
                self.pending = self.pending[1:]
                self.discard_csi = True
                result.append(Mouse("cancel", 0, 0))
                continue
            if self.pending[0] != 27:
                token, self.pending = self.pending[:1], self.pending[1:]
            elif self.pending[1:2] in (b"]", b"P", b"^", b"_", b"X"):
                self.control_end = OSC_END if self.pending[1:2] == b"]" else CONTROL_END
                self.pending = self.pending[2:]
                result.append(Mouse("cancel", 0, 0))
                continue
            elif self.pending.startswith(b"\x1b[M"):
                if len(self.pending) < 6:
                    break
                self.pending = self.pending[6:]
                result.append(Mouse("cancel", 0, 0))
                continue
            elif match := INPUT_CSI.match(self.pending):
                token = match[0]
                self.pending = self.pending[len(token):]
                if token == b"\x1b[200~":
                    self.pasting = True
                    result.append(Mouse("cancel", 0, 0))
                elif mouse := MOUSE.fullmatch(token):
                    button, x, y = map(int, mouse.groups()[:3])
                    release = mouse[4] == b"m"
                    if button == 0:
                        result.append(Mouse("release" if release else "press", x, y))
                    elif button in (64, 65) and not release:
                        result.append(Mouse("wheelup" if button == 64 else "wheeldown", x, y))
                    else:
                        result.append(Mouse("cancel", 0, 0))
                elif token.startswith(b"\x1b[<"):
                    result.append(Mouse("cancel", 0, 0))
            elif self.pending[1:2] in (b"[", b"O"):
                self.deadline = None
                if len(self.pending) > 128:
                    self.pending = b""
                    self.discard_csi = True
                    result.append(Mouse("cancel", 0, 0))
                break
            elif len(self.pending) == 1:
                if data or self.deadline is None:
                    self.deadline = now + .045
                if now < self.deadline:
                    break
                result.append("escape")
                self.pending = b""
                break
            else:
                self.pending = self.pending[2:]
                continue
            if token in KEYS:
                result.append(KEYS[token])
        if self.pending != b"\x1b" or self.pasting or self.control_end:
            self.deadline = None
        return result


class Screen:
    def __init__(self):
        self.previous = []
        self.size = None

    def draw(self, lines, width, height):
        output = []
        if self.size != (width, height):
            output.append("\x1b[2J")
            self.previous = []
            self.size = (width, height)
        fitted = (lines + [""] * height)[:height]
        for index, line in enumerate(fitted):
            if index >= len(self.previous) or line != self.previous[index]:
                output.append(f"\x1b[{index + 1};1H\x1b[2K{line}")
        self.previous = fitted
        return "".join(output)


class Action(NamedTuple):
    index: int
    task: dict
    kind: str
    option: int | None = None


class Row(NamedTuple):
    text: str
    hits: tuple = ()


def section_row(label, width, color, styled):
    label = clip(label, width)
    if styled:
        label = f"\x1b[4;38;5;{color}m{label}\x1b[0m"
    return Row(label)


def task_rows(data, width, *, styled=False):
    lines = []
    for status, heading, color in (("open", "Pending", 221), ("done", "Done", 114)):
        group = [(index, task) for index, task in enumerate(data.get("tasks", ()))
                 if task["status"] == status]
        if not group:
            continue
        lines.append(section_row(f"{heading} ({len(group)})", width, color, styled))
        for index, task in group:
            interactive = status == "open" and not data.get("review") and task.get("draft")
            lines.extend(Row(line) for line in wrap(" " + _text(task["title"]), width))
            if task["detail"]:
                lines.extend(Row(line) for line in wrap(" " + _text(task["detail"]), width))
            for option, (label, description) in enumerate(task["choices"]):
                prefix = f"  {option + 1}. "
                text = _text(label)
                if description:
                    text += " — " + _text(description)
                target = Action(index, task, "choose", option) if interactive else None
                for part in wrap(text, max(1, width - len(prefix))):
                    line = clip(prefix + part, width)
                    hit = ((len(prefix) - len(prefix.lstrip()) + 1, cell_width(line), target),) if target else ()
                    lines.append(Row(line, hit))
                    prefix = " " * len(prefix)
            if interactive:
                buttons = (("[Reply]", "answer"), ("[Done]", "done"), ("[Reject]", "reject"))
                text, hits = " ", []
                for label, action in buttons:
                    if len(text) + len(label) > width and hits:
                        lines.append(Row(text.rstrip(), tuple(hits)))
                        text, hits = " ", []
                    if len(text) + len(label) <= width:
                        hits.append((len(text) + 1, len(text) + len(label), Action(index, task, action)))
                        text += label + " "
                if hits:
                    lines.append(Row(text.rstrip(), tuple(hits)))
            elif status == "open":
                lines.extend(Row(line) for line in wrap(" Esc · Reply in native Codex", width))
            lines.append(Row(""))
    if plan := data.get("plan"):
        lines.append(section_row("Plan checklist", width, 81, styled))
        for row in plan:
            mark, color = {"completed": ("[x]", 114), "in_progress": ("[~]", 81),
                           "pending": ("[ ]", 221)}[row["status"]]
            steps = wrap(_text(row["step"]), max(1, width - 4))
            line = clip(mark + " " + steps[0], width)
            if styled:
                line = f"\x1b[38;5;{color}m{line[:len(mark)]}\x1b[0m{line[len(mark):]}"
            lines.append(Row(line))
            lines.extend(Row(clip("    " + step, width)) for step in steps[1:])
    return lines or [Row(line) for line in wrap("No tasks or plan yet.", width)]


def task_lines(data, width):
    return [row.text for row in task_rows(data, width)]


class Pointer:
    def __init__(self):
        self.pressed = None

    def click(self, mouse, frame, rows):
        row = mouse.y - 2  # The title occupies terminal row 1.
        action = None
        if 0 <= row < len(rows):
            action = next((target for first, last, target in rows[row].hits if first <= mouse.x <= last), None)
        if mouse.kind == "press":
            self.pressed = (frame, action) if action else None
            return None
        pressed, self.pressed = self.pressed, None
        if mouse.kind == "release" and pressed == (frame, action):
            return action
        return None


def demo():
    data = {
        "tasks": [
            {"title": "Field guide", "detail": "How should the guide group trail notes?",
             "choices": [("By distance", "List routes from the shortest to the longest."),
                         ("By terrain", "Group routes with similar ground conditions.")],
             "status": "open", "draft": ("0" * 24, "How should the guide group trail notes?")},
            {"title": "Map labels", "detail": "Include elevation markers?",
             "choices": [("Include markers", ""), ("Use plain labels", "")], "status": "done"},
        ],
        "plan": [
            {"step": "Sort trail notes", "status": "completed"},
            {"step": "Draft the route index", "status": "in_progress"},
            {"step": "Check the map legend", "status": "pending"},
        ],
    }
    print("\n".join([task_heading(data, 42), "", *task_lines(data, 42), "",
                     "F8 Focus · F9 Toggle · j/k/↑↓ Scroll · Esc Codex"]))


_ACCENT = (37, 43, 44, 45, 44, 43)
_FRAME_SECONDS = 0.18


def task_heading(data, width, color=None):
    title = clip("▌ My tasks", width)
    if color is not None:
        heading = f"\x1b[38;5;{color}m{title[:1]}\x1b[0m{title[1:]}"
    else:
        heading = title
    pending = sum(task["status"] == "open" for task in data.get("tasks", ()))
    counter = f" · {pending} pending"
    if pending and cell_width(title + counter) <= width:
        heading += f"\x1b[38;5;221m{counter}\x1b[0m" if color is not None else counter
    return heading


def run(tmux):
    reader, screen, keys, pointer = Reader(), Screen(), Keys(), Pointer()
    offset = 0
    main, thread, data, feedback = "", "", {}, ""
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    next_poll = 0
    motion = os.environ.get("CODEX_DECK_MOTION") != "0"
    try:
        tty.setraw(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[?2004h\x1b[?1002h\x1b[?1006h")
        sys.stdout.flush()
        while True:
            tick = time.monotonic()
            if tick >= next_poll:
                current_main = tmux.main_pane()
                title = tmux.pane_title(current_main)
                current, snapshot = reader.snapshot(title)
                if title and tmux.pane_title(current_main) != title:
                    reader.snapshot("")
                    current, snapshot = "", {}
                if (current_main, current) != (main, thread):
                    offset, feedback, pointer.pressed = 0, "", None
                main, thread, data = current_main, current, snapshot
                next_poll = time.monotonic() + 0.5
            size = os.get_terminal_size(sys.stdout.fileno())
            width, height = max(1, size.columns), max(1, size.lines)
            capacity = max(0, height - 2)
            body = (task_rows(data, width, styled=True) if thread else
                    [Row(line) for line in wrap("Waiting for the current thread.", width)])
            offset = max(0, min(offset, len(body) - capacity))
            visible = body[offset:offset + capacity]
            frame = (main, thread, size, offset)
            step = int(tick / _FRAME_SECONDS)
            color = _ACCENT[step % len(_ACCENT)] if motion else _ACCENT[0]
            heading = task_heading(data, width, color)
            hint = clip(feedback or "↑↓ Scroll · Esc Codex · F9 Hide", width)
            lines = [heading, *(row.text for row in visible), *([""] * (capacity - len(visible))), hint]
            if update := screen.draw(lines, width, height):
                sys.stdout.write(update)
                sys.stdout.flush()
            wake = min(next_poll, (step + 1) * _FRAME_SECONDS) if motion else next_poll
            if keys.deadline is not None:
                wake = min(wake, keys.deadline)
            ready, _, _ = select.select([fd], [], [], max(0, wake - time.monotonic()))
            incoming = os.read(fd, 4096) if ready else b""
            if ready and not incoming:
                break
            for key in keys.feed(incoming, time.monotonic()):
                if isinstance(key, Mouse):
                    if key.kind == "cancel" or os.get_terminal_size(sys.stdout.fileno()) != size:
                        pointer.pressed = None
                        continue
                    if not (1 <= key.x <= width and 1 <= key.y <= height) or offset != frame[-1]:
                        pointer.pressed = None
                        continue
                    if key.kind in {"press", "release"}:
                        target = pointer.click(key, frame, visible)
                        if target:
                            staged, feedback = stage(tmux, reader, main, thread, *target)
                            next_poll = 0
                            if staged:
                                tmux.focus_main(main)
                            break
                        continue
                    key = "up" if key.kind == "wheelup" else "down"
                pointer.pressed = None
                if key == "escape":
                    tmux.focus_main()
                else:
                    feedback = ""
                    page = max(1, capacity - 1)
                    offset += {"up": -1, "down": 1, "pageup": -page, "pagedown": page}[key]
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        sys.stdout.write("\x1b[?1006l\x1b[?1002l\x1b[?2004l\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
