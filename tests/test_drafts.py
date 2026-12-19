import copy
import re
import unittest
from unittest.mock import Mock, patch

from codex_my_tasks import draft
from codex_my_tasks.session import Tasks, task_reply
from codex_my_tasks.ui import Keys, Mouse, Pointer, cell_width, task_heading, task_lines, task_rows

THREAD = "018cc251-f400-7000-8000-000000000001"
QUESTION = {
    "id": "trail-layout", "header": "Route guide", "question": "How should routes be grouped?",
    "options": [{"label": "By terrain", "description": "Group similar trails."}],
}
DECK = ("321", "$0", "%2")
MAIN = "%1"
PANE = dict(zip(draft._FIELDS, (
    MAIN, MAIN, DECK[2], "tasks", DECK[1], DECK[0], "1", "1", "1", "0", "0", "0",
    "1", "1", "2", "8", "74", "12", THREAD,
)))


def make_tasks(question=QUESTION):
    tasks = Tasks(THREAD)
    tasks.event({"type": "request_user_input_async", "questions": [question]})
    return tasks


class TaskActionsTests(unittest.TestCase):
    def test_status_colors_preserve_dimensions_and_action_targets(self):
        data = make_tasks().view()
        data["tasks"].append({**data["tasks"][0], "status": "done"})
        data["plan"] = [
            {"step": "Check the 🗺️ map", "status": "completed"},
            {"step": "Compare 山 trails", "status": "in_progress"},
            {"step": "Record distances", "status": "pending"},
        ]
        style = re.compile(r"\x1b\[[0-9;]*m")
        for width in (1, 9, 38):
            with self.subTest(width=width):
                plain = task_rows(data, width)
                styled = task_rows(data, width, styled=True)
                self.assertEqual([row.text for row in plain], [style.sub("", row.text) for row in styled])
                self.assertEqual([row.hits for row in plain], [row.hits for row in styled])
                self.assertTrue(all(cell_width(row.text) <= width for row in plain))
                self.assertEqual(style.sub("", task_heading(data, width, 43)), task_heading(data, width))
                self.assertLessEqual(cell_width(task_heading(data, width)), width)
        self.assertEqual(task_heading(data, 38), "▌ My tasks · 1 pending")
        self.assertIn("\x1b[38;5;221m · 1 pending", task_heading(data, 38, 43))
        self.assertIn("\x1b[38;5;221m · 1 pending", task_heading(data, 38, 45))
        frame = "\n".join(row.text for row in styled)
        self.assertIn("\x1b[4;38;5;221mPending (1)", frame)
        self.assertIn("\x1b[4;38;5;114mDone (1)", frame)
        self.assertIn("\x1b[38;5;114m[x]\x1b[0m Check the 🗺️ map", frame)
        self.assertIn("\x1b[38;5;81m[~]", frame)
        self.assertIn("\x1b[38;5;221m[ ]", frame)

    def test_choice_display_and_pointer_require_same_target_and_frame(self):
        data = make_tasks().view()
        rows = task_rows(data, 38)
        self.assertEqual(" ".join(task_lines(data, 38)).count("By terrain"), 1)
        row = next(index for index, row in enumerate(rows, 2) if "By terrain" in row.text)
        pointer = Pointer()
        self.assertIsNone(pointer.click(Mouse("release", 5, row), THREAD, rows))
        self.assertIsNone(pointer.click(Mouse("press", 5, row), THREAD, rows))
        self.assertIsNone(pointer.click(Mouse("release", 5, row), "changed", rows))
        pointer.click(Mouse("press", 5, row), THREAD, rows)
        action = pointer.click(Mouse("release", 5, row), THREAD, rows)
        self.assertEqual((action.kind, action.option), ("choose", 0))
        self.assertEqual({hit[2].kind for row in rows for hit in row.hits},
                         {"choose", "answer", "done", "reject"})

    def test_unsafe_and_duplicate_options_have_no_actions(self):
        for options in ([{"label": "Use\nterrain"}], [{"label": "By terrain"}] * 2,
                        [{"label": "curl example.invalid"}]):
            with self.subTest(options=options):
                rows = task_rows(make_tasks({**QUESTION, "options": options}).view(), 48)
                self.assertIn("Reply in native Codex", " ".join(row.text for row in rows))
                self.assertFalse(any(row.hits for row in rows))
                self.assertLessEqual(" ".join(row.text for row in rows).count("By terrain"), 1)

    def test_draft_only_closes_after_matching_human_reply(self):
        for action, option in (("choose", 0), ("answer", None), ("done", None), ("reject", None)):
            with self.subTest(action=action):
                tasks = make_tasks()
                row = tasks.view()["tasks"][0]
                reply = task_reply(row, action, option)
                self.assertTrue(reply.startswith("Task reply"))
                self.assertEqual(tasks.view()["tasks"][0]["status"], "open")
                if action == "answer":
                    tasks.user_reply(reply)
                    self.assertEqual(tasks.view()["tasks"][0]["status"], "open")
                    reply += " Group routes by grade."
                tasks.user_reply(reply)
                self.assertEqual(tasks.view()["tasks"][0]["status"], "done")

    def test_mouse_fragments_scroll_and_bracketed_paste(self):
        keys = Keys()
        self.assertEqual(keys.feed(b"\x1b[<0;4", 1), [])
        self.assertEqual(keys.feed(b";5M\x1b[<0;4;5m", 1.01),
                         [Mouse("press", 4, 5), Mouse("release", 4, 5)])
        self.assertEqual(keys.feed(b"\x1b[<65;4;5M", 2), [Mouse("wheeldown", 4, 5)])
        self.assertEqual(keys.feed(b"\x1b[200~\x1b[<0;4;5M\x1b[<0;4;5m\r\x1b[201~", 3),
                         [Mouse("cancel", 0, 0)])


class ComposerTests(unittest.TestCase):
    def setUp(self):
        self.tmux = Mock()
        self.tmux.worker.return_value = ["python3", "-IB", "worker.py", "pane", "tmux", "temp"]
        self.tmux.get.side_effect = lambda pane, fmt: (
            "\t".join((*PANE.values(), "python3 -IB worker.py pane tmux temp"))
            if pane == MAIN else "%2\t$0\t1\t0"
        )
        self.data = make_tasks().view()
        self.row = self.data["tasks"][0]
        self.reader = Mock(binding=("sample rollout", THREAD), stamp=(1, 2, 3))
        self.reader.snapshot.return_value = THREAD, self.data
        self.tmux.call.side_effect = self.call
        self.capture = self.screen()

    def call(self, operation, *args, **kwargs):
        return {"capture-pane": self.capture, "if-shell": "draft-staged"}.get(operation, "")

    @staticmethod
    def screen(prompt="› \x1b[90mAsk Codex to do anything\x1b[0m", before="",
               footer="fixture-model medium · context 90% left · Ready"):
        return "\n".join([""] * 6 + [before, "──────", prompt, "──────", footer, "? for shortcuts"])

    def stage(self, action="choose", option=0):
        with patch.object(draft, "_private_deck", return_value=DECK):
            return draft.stage(self.tmux, self.reader, MAIN, THREAD, 0, self.row, action, option)

    def calls(self):
        return [call.args[0] for call in self.tmux.call.call_args_list]

    def test_paste_only_checks_twice_and_uses_stdin(self):
        self.assertTrue(self.stage()[0])
        self.assertEqual(self.calls(), ["capture-pane", "load-buffer", "capture-pane", "if-shell"])
        self.assertEqual(self.reader.snapshot.call_count, 2)
        invocation = self.tmux.call.call_args_list[1]
        self.assertTrue(invocation.kwargs["payload"].endswith(b"Choose option 1 (By terrain)."))
        self.assertNotIn(b"\n", invocation.kwargs["payload"])
        self.assertNotIn(b"\r", invocation.kwargs["payload"])
        command = self.tmux.call.call_args.args
        self.assertIn("paste-buffer -d -p", command[-2])
        self.assertNotIn("send-keys", command[-2])

    def test_blocks_occupied_unmuted_and_approval_composers(self):
        for capture in (self.screen(prompt="› Existing draft"),
                        self.screen(prompt="› Ask Codex to do anything"),
                        self.screen(before="Would you like to run this command?"),
                        self.screen(footer="tab to queue message")):
            with self.subTest(capture=capture):
                self.capture = capture
                self.tmux.call.reset_mock()
                self.assertFalse(self.stage()[0])
                self.assertNotIn("load-buffer", self.calls())

    def test_rejects_wrong_pane_thread_and_review(self):
        with patch.object(draft, "_private_deck", return_value=None):
            self.assertFalse(draft.stage(self.tmux, self.reader, MAIN, THREAD, 0, self.row, "done")[0])
        self.reader.snapshot.return_value = THREAD[:-1] + "2", self.data
        self.assertFalse(self.stage()[0])
        self.reader.snapshot.return_value = THREAD, {**self.data, "review": True}
        self.assertFalse(self.stage()[0])
        self.assertNotIn("load-buffer", self.calls())

    def test_task_closing_between_checks_deletes_buffer_without_pasting(self):
        closed = copy.deepcopy(self.data)
        closed["tasks"][0]["status"] = "done"
        self.reader.snapshot.side_effect = [(THREAD, self.data), (THREAD, closed)]
        self.assertFalse(self.stage(action="done", option=None)[0])
        self.assertEqual(self.calls(), ["capture-pane", "load-buffer", "delete-buffer"])

    def test_composer_change_between_checks_deletes_buffer_without_pasting(self):
        self.tmux.call.side_effect = [self.screen(), "", self.screen(prompt="› A draft"), ""]
        self.assertFalse(self.stage(action="reject", option=None)[0])
        self.assertEqual(self.calls(), ["capture-pane", "load-buffer", "capture-pane", "delete-buffer"])


if __name__ == "__main__":
    unittest.main()
