import io
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_my_tasks import ui


class MotionTests(unittest.TestCase):
    def test_idle_accent_keeps_task_labels_and_dimensions(self):
        data = {"plan": [{"step": "A wide 🧭 step", "status": "pending"}]}
        for width, cell in ((20, "\x1b[1;10H"), (9, "\x1b[1;3H")):
            lines = [ui.clip("My tasks", width), *ui.task_lines(data, width), ""]
            screen = ui.Screen()
            screen.draw(lines, width, len(lines))
            first = screen.animate(0)
            self.assertTrue(first.startswith(cell))
            self.assertEqual(screen.animate(0), "")
            self.assertNotEqual(first, screen.animate(2))
            self.assertEqual(screen.previous, lines)
            self.assertEqual(screen.draw(lines, width, len(lines)), "")
            self.assertTrue(all(ui.cell_width(line) <= width for line in lines))

    def test_motion_keeps_scroll_and_rendering_independent(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                tick = 0.0
                writes, focus = [], []
                inputs = [(0.0625, b"j"), (0.3125, b"\x1b"), (1.0625, b"")]

                def wait(fds, _, __, delay):
                    nonlocal tick
                    if inputs[0][0] <= tick + delay:
                        tick = inputs[0][0]
                        return fds, [], []
                    tick += delay
                    return [], [], []

                data = {"plan": [{"step": step, "status": "pending"}
                                 for step in ("First", "Second", "Third", "Fourth")]}
                reader, tmux = Mock(), Mock()
                reader.snapshot.return_value = ("thread", data)
                tmux.pane_title.return_value = "pane"
                tmux.focus_main.side_effect = lambda: focus.append(tick)
                stdout = Mock(spec=io.TextIOBase)
                stdout.write.side_effect = lambda value: writes.append((tick, value))
                terminal = SimpleNamespace(
                    environ={} if enabled else {"CODEX_DECK_MOTION": "0"},
                    get_terminal_size=lambda _: os.terminal_size((40, 5)),
                    read=lambda *_: inputs.pop(0)[1],
                )
                task_lines = Mock(wraps=ui.task_lines)
                with patch.multiple(ui, os=terminal, sys=SimpleNamespace(stdin=Mock(), stdout=stdout),
                                    time=SimpleNamespace(monotonic=lambda: tick),
                                    select=SimpleNamespace(select=wait), termios=Mock(), tty=Mock(),
                                    Reader=Mock(return_value=reader), task_lines=task_lines):
                    ui.run(tmux)
                self.assertEqual(reader.snapshot.call_count, 3)
                self.assertEqual(tmux.main_pane.call_count, 3)
                task_lines.assert_called_once_with(data, 40)
                self.assertEqual(focus, [0.3125 + 0.045])
                self.assertTrue(any(when == 0.0625 and "[ ] Third" in output for when, output in writes))
                self.assertTrue(all("\x1b[2J" not in output for _, output in writes))
                accents = [when for when, output in writes if "\x1b[1;10H" in output]
                if enabled:
                    self.assertGreaterEqual(len(accents), 7)
                    self.assertTrue(all(b - a >= 0.125 for a, b in zip(accents, accents[1:])))
                else:
                    self.assertEqual(accents, [])
