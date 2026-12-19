import io
import os
import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_my_tasks import ui

STYLE = re.compile(r"\x1b\[[0-9;]*m")
ROW = re.compile(r"\x1b\[(\d+);1H\x1b\[2K([^\n]*?)(?=\x1b\[\d+;1H\x1b\[2K|$)")


class MotionTests(unittest.TestCase):
    def simulate(self, enabled, width, height, data, inputs):
        tick = 0.0
        writes, focus, polls = [], [], []

        def wait(fds, _, __, delay):
            nonlocal tick
            if inputs[0][0] <= tick + delay:
                tick = inputs[0][0]
                return fds, [], []
            tick += delay
            return [], [], []

        def snapshot(title):
            polls.append((tick, title))
            return "thread", data

        reader, tmux = Mock(), Mock()
        reader.snapshot.side_effect = snapshot
        tmux.main_pane.return_value = "%1"
        tmux.pane_title.return_value = "pane"
        tmux.focus_main.side_effect = lambda: focus.append(tick)
        stdout = Mock(spec=io.TextIOBase)
        stdout.write.side_effect = lambda value: writes.append((tick, value))
        terminal = SimpleNamespace(
            environ={} if enabled else {"CODEX_DECK_MOTION": "0"},
            get_terminal_size=lambda _: os.terminal_size((width, height)),
            read=lambda *_: inputs.pop(0)[1],
        )
        with patch.multiple(ui, os=terminal, sys=SimpleNamespace(stdin=Mock(), stdout=stdout),
                            time=SimpleNamespace(monotonic=lambda: tick),
                            select=SimpleNamespace(select=wait), termios=Mock(), tty=Mock(),
                            Reader=Mock(return_value=reader)):
            ui.run(tmux)
        self.assertEqual(tmux.main_pane.call_count, len(polls))
        self.assertEqual(sum(output.count("\x1b[2J") for _, output in writes), 1)
        return writes, focus, polls

    def test_idle_accent_keeps_task_labels_and_dimensions(self):
        data = {"plan": [{"step": "A wide 🧭 step", "status": "pending"}]}
        for width in (20, 9):
            with self.subTest(width=width):
                writes, _, _ = self.simulate(True, width, 6, data, [(1.0625, b"")])
                initial = ROW.findall(writes[1][1])
                self.assertEqual([int(row) for row, _ in initial], list(range(1, 7)))
                self.assertEqual([STYLE.sub("", line) for _, line in initial[1:-1]],
                                 (ui.task_lines(data, width) + [""] * 4)[:4])
                self.assertTrue(all(ui.cell_width(STYLE.sub("", line)) <= width for _, line in initial))
                self.assertTrue(any("🧭" in line for _, line in initial))
                updates = [ROW.findall(output) for _, output in writes[2:-1]]
                self.assertGreaterEqual(len(updates), 5)
                for update in updates:
                    self.assertEqual([(row, STYLE.sub("", line)) for row, line in update],
                                     [("1", ui.clip("▌ My tasks", width))])
                    self.assertEqual(len(update), 1)
                    self.assertRegex(update[0][1], r"^\x1b\[38;5;\d+m▌\x1b\[0m")
                self.assertEqual(len({initial[0], *(update[0] for update in updates)}), 4)

    def test_motion_keeps_scroll_and_rendering_independent(self):
        data = {"plan": [{"step": step, "status": "pending"}
                         for step in ("First", "Second", "Third", "Fourth")]}
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                inputs = [(0.0625, b"j"), (0.3125, b"\x1b"), (1.0625, b"")]
                writes, focus, polls = self.simulate(enabled, 40, 5, data, inputs)
                self.assertEqual(polls, [(0, "pane"), (0.5, "pane"), (1, "pane")])
                self.assertEqual(focus, [0.3125 + 0.045])
                scroll = [[(row, STYLE.sub("", line)) for row, line in ROW.findall(output)]
                          for when, output in writes if when == 0.0625]
                initial = [(row, STYLE.sub("", line)) for row, line in ROW.findall(writes[1][1])]
                self.assertEqual(initial[1:4],
                                 [("2", "Plan checklist"), ("3", "[ ] First"), ("4", "[ ] Second")])
                self.assertEqual(scroll, [[("2", "[ ] First"), ("3", "[ ] Second"), ("4", "[ ] Third")]])
                updates = [(when, ROW.findall(output)) for when, output in writes
                           if when > 0 and when != 0.0625 and ROW.search(output)]
                if enabled:
                    self.assertEqual(len(updates), 5)
                    for index, (when, rows) in enumerate(updates, 1):
                        self.assertAlmostEqual(when, index * 0.18)
                        self.assertEqual([(row, STYLE.sub("", line)) for row, line in rows],
                                         [("1", "▌ My tasks")])
                else:
                    self.assertEqual(updates, [])
