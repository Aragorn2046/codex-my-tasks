"""Render the My tasks pane and handle its local scroll keys."""

import os
import re
import select
import sys
import termios
import time
import tty
import unicodedata as ud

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


class Keys:
    def __init__(self):
        self.pending = b""
        self.deadline = 0
        self.pasting = False

    def feed(self, data, now):
        self.pending += data
        result = []
        while self.pending:
            if self.pasting:
                end = self.pending.find(b"\x1b[201~")
                if end == -1:
                    self.pending = self.pending[-5:]
                    break
                self.pending = self.pending[end + 6:]
                self.pasting = False
                continue
            if self.pending[0] != 27:
                token, self.pending = self.pending[:1], self.pending[1:]
            elif match := INPUT_CSI.match(self.pending):
                token = match[0]
                self.pending = self.pending[len(token):]
                if token == b"\x1b[200~":
                    self.pasting = True
            elif len(self.pending) == 1 or self.pending[1:2] in (b"[", b"O"):
                if data:
                    self.deadline = now + .045
                if now < self.deadline:
                    break
                if self.pending == b"\x1b":
                    result.append("escape")
                self.pending = b""
                break
            else:
                self.pending = self.pending[2:]
                continue
            if token in KEYS:
                result.append(KEYS[token])
        return result


class Screen:
    def __init__(self):
        self.previous = []
        self.size = None
        self.accent = ""

    def draw(self, lines, width, height):
        output = []
        if self.size != (width, height):
            self.previous = []
            self.size = (width, height)
        fitted = (lines + [""] * height)[:height]
        for index, line in enumerate(fitted):
            if index >= len(self.previous) or line != self.previous[index]:
                output.append(f"\x1b[{index + 1};1H\x1b[2K{line}")
                if index == 0:
                    self.accent = ""
        self.previous = fitted
        return "".join(output)

    def animate(self, phase):
        width, _ = self.size
        if width < 3:
            return ""
        start = 10 if width >= 10 else 3
        length = min(3, width - start + 1) if start == 10 else 1
        shades = (_BORDER_SHADES[(phase + pixel * 2) % len(_BORDER_SHADES)] for pixel in range(length))
        accent = f"\x1b[1;{start}H" + "".join(f"\x1b[48;5;{shade}m " for shade in shades) + "\x1b[0m"
        if accent == self.accent:
            return ""
        self.accent = accent
        return accent


_MOTION_INTERVAL = 0.125
_BORDER_SHADES = (23, 23, 24, 24, 30, 31, 30, 24, 24, 23)


def task_lines(data, width):
    """Use the same line layout for live sessions and the offline demo."""
    lines = []
    for status, heading in (("open", "Pending"), ("done", "Done")):
        group = [task for task in data.get("tasks", ()) if task["status"] == status]
        if not group:
            continue
        lines.append(clip(f"{heading} ({len(group)})", width))
        for task in group:
            lines.extend(wrap(" " + _text(task["title"]), width))
            if task["detail"]:
                lines.extend(wrap(" " + _text(task["detail"]), width))
            for index, (label, description) in enumerate(task["choices"], 1):
                prefix = f"  {index}. "
                text = _text(label)
                if description:
                    text += " — " + _text(description)
                choice = wrap(text, max(1, width - len(prefix)))
                lines.append(clip(prefix + choice[0], width))
                lines.extend(clip(" " * len(prefix) + line, width) for line in choice[1:])
            lines.append("")
    if plan := data.get("plan"):
        lines.append(clip("Plan checklist", width))
        for row in plan:
            mark = {"completed": "[x]", "in_progress": "[~]", "pending": "[ ]"}[row["status"]]
            steps = wrap(_text(row["step"]), max(1, width - 4))
            lines.append(clip(mark + " " + steps[0], width))
            lines.extend(clip("    " + step, width) for step in steps[1:])
    return lines or wrap("No tasks or plan yet.", width)


def demo():
    data = {
        "tasks": [
            {"title": "Field guide", "detail": "How should the guide group trail notes?",
             "choices": [("By distance", "List routes from the shortest to the longest."),
                         ("By terrain", "Group routes with similar ground conditions.")],
             "status": "open"},
            {"title": "Map labels", "detail": "Include elevation markers?",
             "choices": [("Include markers", ""), ("Use plain labels", "")], "status": "done"},
        ],
        "plan": [
            {"step": "Sort trail notes", "status": "completed"},
            {"step": "Draft the route index", "status": "in_progress"},
            {"step": "Check the map legend", "status": "pending"},
        ],
    }
    print("\n".join(["My tasks", "", *task_lines(data, 42), "", "F8 Focus · F9 Toggle · j/k/↑↓ Scroll · Esc Codex"]))


def run(tmux):
    reader, screen, keys = Reader(), Screen(), Keys()
    offset = 0
    thread, data = "", {}
    body = []
    active = False
    relayout = redraw = True
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    motion = os.environ.get("CODEX_DECK_MOTION") != "0"
    next_poll = next_motion = 0
    phase = 0
    try:
        tty.setraw(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[?2004h")
        sys.stdout.flush()
        while True:
            tick = time.monotonic()
            if tick >= next_poll:
                main = tmux.main_pane()
                title = tmux.pane_title(main)
                current, snapshot = reader.snapshot(title)
                if title and tmux.pane_title(main) != title:
                    reader.snapshot("")
                    current, snapshot = "", {}
                if current != thread:
                    offset = 0
                if current != thread or snapshot != data:
                    thread, data = current, snapshot
                    active = any(step["status"] == "in_progress" for step in data.get("plan", ()))
                    relayout = True
                next_poll = time.monotonic() + 0.5
            size = os.get_terminal_size(sys.stdout.fileno())
            width, height = max(1, size.columns), max(1, size.lines)
            capacity = max(0, height - 2)
            if relayout or width != screen.size[0]:
                body = task_lines(data, width) if thread else wrap("Waiting for the current thread.", width)
                relayout = False
                redraw = True
            update = ""
            if redraw or screen.size != (width, height):
                offset = max(0, min(offset, len(body) - capacity))
                visible = body[offset:offset + capacity]
                visible += [""] * (capacity - len(visible))
                hint = clip("↑↓ j/k Scroll · Esc Codex · F9 Hide", width)
                lines = [clip("My tasks", width), *visible, hint]
                update = screen.draw(lines, width, height)
                redraw = False
            tick = time.monotonic()
            due = motion and tick >= next_motion
            if due:
                phase = int(tick / _MOTION_INTERVAL)
                next_motion = tick + _MOTION_INTERVAL
            if motion and (due or update):
                update += screen.animate(phase * (2 if active else 1))
            if update:
                sys.stdout.write(update)
                sys.stdout.flush()
            wake = min(next_poll, time.monotonic() + 0.2)
            if motion and width >= 3:
                wake = min(wake, next_motion)
            if keys.pending and not keys.pasting:
                wake = min(wake, keys.deadline)
            ready, _, _ = select.select([fd], [], [], max(0, wake - time.monotonic()))
            incoming = os.read(fd, 4096) if ready else b""
            if ready and not incoming:
                break
            for key in keys.feed(incoming, time.monotonic()):
                if key == "escape":
                    tmux.focus_main()
                else:
                    page = max(1, capacity - 1)
                    offset += {"up": -1, "down": 1, "pageup": -page, "pagedown": page}[key]
                    redraw = True
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        sys.stdout.write("\x1b[?2004l\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
