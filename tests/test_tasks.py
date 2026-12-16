from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_my_tasks.cli import inspect_args, main
from codex_my_tasks.session import Reader, Tasks, title_pin
from codex_my_tasks.ui import Keys, Mouse, cell_width, task_lines, wrap


THREAD = "018cc251-f400-7000-8000-000000000001"
OTHER = THREAD[:-1] + "2"
DAY = ("2024", "01", "01")
QUESTION = {
    "id": "layout-choice", "header": "Trail guide",
    "question": "How should the routes be grouped?",
    "options": [{"label": "By terrain", "description": "Group routes with similar conditions."}],
}


def record(kind, payload):
    return json.dumps({"type": kind, "payload": payload}) + "\n"


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.tasks = Tasks()

    def ask(self, call="sample-call", question=QUESTION):
        self.tasks.response({
            "type": "function_call", "name": "mcp__sample__request_user_input_async",
            "call_id": call, "arguments": json.dumps({"questions": [question]}),
        })

    def status(self):
        return [row["status"] for row in self.tasks.view()["tasks"]]

    def test_exact_calls_and_no_plain_text_guess(self):
        self.ask()
        self.ask("second-call")
        self.tasks.event({"type": "user_message", "message": "By terrain"})
        self.tasks.replies({"answers": {"layout-choice": "By terrain"}})
        self.assertEqual(self.status(), ["open", "open"])
        self.tasks.response({
            "type": "function_call_output", "call_id": "sample-call",
            "output": json.dumps({"answers": {"layout-choice": {"answers": ["By terrain"]}}}),
        })
        self.assertEqual(self.status(), ["done", "open"])
        self.ask()
        self.assertEqual(self.status(), ["done", "open"])

    def test_async_reply_and_mcp_duplicate(self):
        self.tasks.event({"type": "request_user_input_async", "questions": [QUESTION]})
        self.ask()
        body = json.dumps([{"question": "Trail guide", "answer": "By terrain"}])
        self.tasks.event({
            "type": "user_message",
            "message": f"<send_user_message_question_reply>{body}</send_user_message_question_reply>",
        })
        self.assertEqual(self.status(), ["done"])
        self.ask()
        self.assertEqual(self.status(), ["done"])

    def test_separate_checklist_and_wrapped_choices(self):
        self.ask()
        self.tasks.event({"type": "plan_update", "plan": [
            {"step": "Check the legend", "status": "in_progress"},
        ]})
        view = self.tasks.view()
        lines = task_lines(view, 26)
        self.assertIn("Pending (1)", lines)
        self.assertIn("Plan checklist", lines)
        self.assertIn("[~] Check the legend", lines)
        self.assertTrue("similar conditions." in " ".join(" ".join(lines).split()))
        self.assertTrue(all(cell_width(line) <= 26 for line in lines))
        self.assertEqual(wrap("山山山", 4), ["山山", "山"])

    def test_terminal_sanitization_and_internal_text(self):
        self.ask(question={**QUESTION, "header": "\x1b]0;Hidden\x07Trail\u202eguide"})
        self.ask("internal", {**QUESTION, "question": "<tool_output>hidden"})
        view = self.tasks.view()
        self.assertEqual(view["tasks"][0]["title"], "Trailguide")
        self.assertEqual(len(view["tasks"]), 1)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        home = Path(self.temporary.name).resolve()
        self.directory = home.joinpath("sessions", *DAY)
        self.directory.mkdir(parents=True)
        self.reader = Reader(home)

    def rollout(self, thread=THREAD):
        return self.directory / f"rollout-2024-01-01T00-00-00-{thread}.jsonl"

    def test_reads_only_pinned_rollout_and_handles_partial_append(self):
        path = self.rollout()
        path.write_text(record("session_meta", {"id": THREAD}))
        self.rollout(OTHER).write_text(record("session_meta", {"id": OTHER}) + record(
            "event_msg", {"type": "request_user_input", "questions": ["Different thread?"]},
        ))
        self.assertEqual(self.reader.snapshot(THREAD)[1]["tasks"], [])
        entry = record("event_msg", {"type": "request_user_input", "questions": [QUESTION]})
        with path.open("a") as output:
            output.write(entry[:-1])
        self.assertEqual(self.reader.snapshot(THREAD)[1]["tasks"], [])
        self.assertEqual(self.reader.snapshot(THREAD, for_draft=True), ("", {}))
        with path.open("a") as output:
            output.write("\n")
        thread, data = self.reader.snapshot(THREAD)
        self.assertEqual(thread, THREAD)
        self.assertEqual(data["tasks"][0]["title"], "Trail guide")
        self.assertEqual(self.reader.snapshot("ordinary title"), ("", {}))

    def test_ambiguous_prefix_and_exact_duplicate_fail_closed(self):
        self.rollout().write_text(record("session_meta", {"id": THREAD}))
        prefix = THREAD[:29] + "..."
        self.assertEqual(title_pin(prefix), THREAD[:29])
        self.assertEqual(self.reader.snapshot(prefix)[0], THREAD)
        self.rollout(OTHER).write_text(record("session_meta", {"id": OTHER}))
        self.assertEqual(self.reader.snapshot(prefix), ("", {}))
        duplicate = self.directory / f"rollout-2024-01-01T00-00-01-{THREAD}.jsonl"
        duplicate.write_text(record("session_meta", {"id": THREAD}))
        self.assertEqual(self.reader.snapshot(THREAD), ("", {}))

    def test_wrong_metadata_and_symlink_are_rejected(self):
        path = self.rollout()
        path.write_text(record("session_meta", {"id": OTHER}))
        self.assertEqual(self.reader.snapshot(THREAD), ("", {}))
        path.unlink()
        target = self.directory / "fixture.jsonl"
        target.write_text(record("session_meta", {"id": THREAD}))
        path.symlink_to(target)
        self.assertEqual(self.reader.snapshot(THREAD), ("", {}))

    def test_exact_older_id(self):
        older = THREAD.replace("-7000-", "-4000-")
        self.rollout(older).write_text(record("session_meta", {"id": older}))
        self.assertEqual(self.reader.snapshot(older)[0], older)


class InterfaceTests(unittest.TestCase):
    def test_native_dispatch_and_overrides(self):
        self.assertEqual(inspect_args(["-p", "sample", "exec", "--json"]), (False, False))
        self.assertEqual(inspect_args(["resume", "--last", "-m", "sample"]), (True, False))
        self.assertEqual(inspect_args(["--", "exec"]), (True, False))
        self.assertEqual(inspect_args(["--config=tui.terminal_title=[]", "resume"]), (True, True))
        self.assertEqual(inspect_args(["-ctui.status_line=[]", "resume"]), (True, False))

    def test_demo_requires_no_executable_lookup(self):
        output = io.StringIO()
        with patch("codex_my_tasks.cli.shutil.which", side_effect=AssertionError), redirect_stdout(output):
            self.assertEqual(main(["--demo"]), 0)
        self.assertIn("My tasks", output.getvalue())
        self.assertIn("Plan checklist", output.getvalue())

    def test_missing_codex_is_actionable(self):
        error = io.StringIO()
        with patch("codex_my_tasks.cli.shutil.which", return_value=None), redirect_stderr(error):
            self.assertEqual(main([]), 127)
        self.assertIn("put codex on PATH", error.getvalue())

    def test_machine_commands_keep_exact_arguments(self):
        requested = ["exec", "--json", "Test $(fiction); # payload"]
        with patch("codex_my_tasks.cli.shutil.which", return_value="codex"), patch(
            "codex_my_tasks.cli.os.execve", side_effect=SystemExit(28),
        ) as native, patch("codex_my_tasks.cli.launch", side_effect=AssertionError):
            with self.assertRaisesRegex(SystemExit, "28"):
                main(requested)
        binary, argv, _ = native.call_args.args
        self.assertEqual(argv, [binary, *requested])

    def test_interactive_resume_keeps_exact_arguments_and_status_override(self):
        requested = ["resume", THREAD, "-c", 'tui.status_line=["model-with-reasoning"]']
        with patch("codex_my_tasks.cli.shutil.which", return_value="codex"), patch(
            "codex_my_tasks.cli.sys.stdin.isatty", return_value=True,
        ), patch("codex_my_tasks.cli.sys.stdout.isatty", return_value=True), patch(
            "codex_my_tasks.cli.sys.stderr.isatty", return_value=True,
        ), patch("codex_my_tasks.cli.launch", return_value=0) as launch:
            self.assertEqual(main(requested), 0)
        command = launch.call_args.args[0]
        self.assertEqual(command[1:], ["-c", 'tui.terminal_title=["session-id"]', *requested])

    def test_scrolling_and_fragmented_paste(self):
        keys = Keys()
        self.assertEqual(keys.feed(b"j\x1b[", 1), ["down"])
        self.assertEqual(keys.feed(b"Ak", 1.01), ["up", "up"])
        self.assertEqual(keys.feed(b"\x1b[200~j\x1b[20", 2), [Mouse("cancel", 0, 0)])
        self.assertEqual(keys.feed(b"1~k", 2.01), ["up"])
        self.assertEqual(keys.feed(b"\x1b", 3), [])
        self.assertEqual(keys.feed(b"", 3.1), ["escape"])


if __name__ == "__main__":
    unittest.main()
