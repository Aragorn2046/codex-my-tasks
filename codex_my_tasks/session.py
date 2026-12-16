"""Read the pinned Codex rollout without opening any other session."""
from __future__ import annotations

import copy
import errno
import hashlib
import json
import os
import re
import stat
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

_READ_SIZE = 512 * 1024
_READ_BUDGET = 8 * 1024 * 1024
_POLL_SECONDS = 0.05
_MAX_LINE = 1024 * 1024
_SCAN_STEPS = 2048
_HISTORY = 64
_IO_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
_UUID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_UUID = re.compile(_UUID_PATTERN, re.I | re.ASCII)
_TITLE_PREFIX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{5}", re.I | re.ASCII)
_ROLLOUT = re.compile(
    rf"rollout-\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}-\d{{2}}-\d{{2}}(?:\.\d+)?-({_UUID_PATTERN})\.jsonl",
    re.ASCII,
)
_ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b[\]PX^_]|[\x90\x98\x9d\x9e\x9f])[^\r\n]*?(?:\x07|\x1b\\|\x9c|(?=\r?\n)|$)"
    r"|\x1b[ -/]*[@-Z\\-~]?"
)
_SECRET = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)"
    r"|(?i:\bbearer\s+)[^\s,;)\"'<>]+"
    r"|(?i:\b(?:api[ _-]?key|access[ _-]?token|refresh[ _-]?token|session[ _-]?token|"
    r"auth[ _-]?token|token|password|passwd|secret|client[ _-]?secret)\b)[\"']?\s*[:=]\s*"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;)\"'<>]+)"
    r"|(?i:\b[a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@"
    r"|\b(?:sk[-_]|pk_(?:live|test)_|gh[pousr]_|github_pat_|xox[baprs]-|"
    r"AKIA|ASIA|AIza|eyJ)[A-Za-z0-9_.-]{8,}"
    r"|\b(?=[A-Za-z0-9_+-]{32,}\b)(?=[A-Za-z0-9_+-]*\d)[A-Za-z0-9_+-]+\b"
)
_ISO_TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?")
_INTERNAL = re.compile(
    r"<\s*/?(?:system(?:_reminder|_instructions)?|developer(?:_instructions)?|"
    r"user_instructions|environment_context|permissions(?: instructions)?|"
    r"developer_instructions|tool_result|tool_output|tool_response|terminal_output|"
    r"turn_aborted|subagent_notification)\b",
)
_ASYNC = re.compile(
    r"^\s*(?:\[(?:async[_ -])?(?:user[_ -])?(?:input|reply|response)[^\]\n]*\]"
    r"|<(?:async[_-])?user[_-](?:input|input_response|reply|response)\b"
    r"|(?:async(?:hronous)?\s+)?(?:the\s+)?user(?:\s+has)?\s+"
    r"(?:answered|replied|responded)\s+(?:to|with)\b"
    r"|user input (?:response|received)\b)",
    re.I,
)
_ASYNC_REPLY_START = "<send_user_message_question_reply>"
_ASYNC_REPLY_END = "</send_user_message_question_reply>"
_DRAFT_MARKER = "Task reply to "
_ACTIONS = {"answer": "Answer:", "done": "Mark this task done.", "reject": "Decline this task."}
_COMMAND = re.compile(
    r"(?:sudo|doas|sh|bash|zsh|fish|cmd|powershell|pwsh|python[23]?|node|npm|npx|"
    r"pip[23]?|curl|wget|git|rm|cp|mv|chmod|chown|ssh|scp|rsync|kill|docker|kubectl|"
    r"tmux|systemctl|apt|pacman|brew|exec|eval|source|export|cd|ls|cat|echo|pwd|whoami)"
    r"(?:\s+\S|$)", re.I,
)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _array(value):
    return value if isinstance(value, list) else []


def redact(value):
    return _SECRET.sub("[redacted]", value)


def _text(value, limit=1200, *, multiline=False):
    if not isinstance(value, str):
        return ""
    # Redact the complete bounded field before truncating its display text.
    value = _ANSI.sub("", value)
    if _INTERNAL.search(value):
        return ""
    if multiline:
        value = value.replace("\r\n", "\n")
    value = "".join(
        "\n" if multiline and char in "\n\u2028\u2029" else " " if char.isspace() else char
        for char in value
        if char == "\u200d" or char.isspace() or unicodedata.category(char)[0] != "C"
    )
    value = redact(value)
    value = _ISO_TIME.sub("[time]", value)
    value = value.strip() if multiline else " ".join(value.split())
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _decode(value):
    if isinstance(value, (str, bytes)):
        try:
            return json.loads(value)
        except (ValueError, UnicodeError, RecursionError):
            return None
    return value


def _uuid(value):
    return value.lower() if isinstance(value, str) and _UUID.fullmatch(value) else ""


def title_pin(value):
    """Return a full UUID or the exact 29-character native UUIDv7 prefix."""
    if full := _uuid(value):
        return full
    if isinstance(value, str) and value.endswith("...") and _TITLE_PREFIX.fullmatch(value[:-3]):
        return value[:-3].lower()
    return ""


def _name(value):
    if not isinstance(value, str) or len(value) > 200:
        return ""
    return re.split(r"__|[./]", value)[-1].lower()


def _status(value):
    if not isinstance(value, str) or len(value) > 40:
        return ""
    value = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-z])(?=[A-Z])", "_", value)
    return value.lower().replace("-", "_").replace(" ", "_")


@contextmanager
def _directory(parts):
    """Walk from / with no symlink traversal, including CODEX_HOME ancestors."""
    fd = os.open("/", _IO_FLAGS | os.O_DIRECTORY)
    try:
        for part in parts:
            child = os.open(part, _IO_FLAGS | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _directories(fd, width):
    with os.scandir(fd) as entries:
        for entry in entries:
            name = entry.name
            yield name if len(name) == width and name.isascii() and name.isdecimal() else None


def _uuid_days(pin):
    thread = uuid.UUID(pin.ljust(36, "0"))
    if thread.version != 7:
        return ()
    try:
        date = datetime.fromtimestamp((thread.int >> 80) / 1000, timezone.utc).date()
    except (ValueError, OverflowError, OSError):
        return ()
    try:
        return tuple(tuple((date + timedelta(days=offset)).isoformat().split("-"))
                     for offset in (0, -1, 1))
    except OverflowError:
        return ()


def _scan_day(fd, day, pin):
    with os.scandir(fd) as entries:
        for entry in entries:
            match = _ROLLOUT.fullmatch(entry.name)
            yield ((*day, entry.name), match[1]) if match and match[1].startswith(pin) else None


class _DayLookup:
    """Scan only the UUIDv7 date window and invalidate on directory changes."""

    def __init__(self, root):
        self.root = root
        self.key = None
        self.scan = None
        self.match = None

    def _stamps(self, days):
        result = []
        for day in days:
            try:
                with _directory((*self.root, *day)) as fd:
                    info = os.fstat(fd)
                    result.append((info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    raise
                result.append(None)
        return tuple(result)

    def _entries(self, days, pin):
        for day in days:
            try:
                with _directory((*self.root, *day)) as fd:
                    yield from _scan_day(fd, day, pin)
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    raise

    def find(self, pin):
        days = _uuid_days(pin)
        key = pin, self._stamps(days)
        if key != self.key:
            if self.scan is not None:
                self.scan.close()
            self.key = key
            self.scan = self._entries(days, pin)
            self.match = None
        if self.scan is None:
            return self.match
        try:
            for _ in range(_SCAN_STEPS):
                entry = next(self.scan)
                if entry is None:
                    continue
                if self.match is not None:
                    self.scan.close()
                    self.scan = self.match = None
                    return None
                self.match = entry
        except StopIteration:
            self.scan = None
            if self._stamps(days) != key[1]:
                self.key = self.match = None
            return self.match
        except OSError:
            self.scan = self.match = None
        return None


    def clear(self):
        if self.scan is not None:
            self.scan.close()
        self.key = self.scan = self.match = None


def _identifier(value):
    return value if isinstance(value, str) and 0 < len(value) <= 1200 else ""


def _draft_text(value, limit):
    if (not isinstance(value, str) or not 1 <= len(value) <= limit
            or not value[0].isalnum() or value.endswith(("...", "…"))
            or unicodedata.normalize("NFKC", value) != value or _text(value, limit) != value
            or re.search(r"\b(?:redacted|masked|withheld)\b| -{1,2}\w", value, re.I)
            or _COMMAND.match(value)):
        return ""
    if all(char in " .,-_'’()?:–—+" or unicodedata.category(char)[0] in "LMN" for char in value):
        return value
    return ""


def task_reply(task, action, option=None):
    ref, question = task.get("draft") or ("", "")
    if not re.fullmatch(r"[0-9a-f]{24}", ref) or not _draft_text(question, 240):
        return ""
    if action == "choose":
        choices = task["choices"]
        if type(option) is not int or not 0 <= option < len(choices):
            return ""
        label = _draft_text(choices[option][0], 150)
        if not label:
            return ""
        suffix = f"Choose option {option + 1} ({label})."
    else:
        suffix = _ACTIONS.get(action) if option is None else None
        if suffix is None:
            return ""
    return f"{_DRAFT_MARKER}{question} [task {ref}]: {suffix}"


def _call_id(payload):
    return _identifier(payload.get("call_id") or payload.get("id"))


_QUESTION_TOOLS = {"request_user_input", "request_user_input_async"}
_REPLY_EVENTS = {
    "user_input_response", "user_input_reply", "async_user_input_response",
    "request_user_input_response", "request_user_input_answered",
}


class Tasks:
    def __init__(self, thread=""):
        self.thread = thread
        self.records = []
        self.plan = []
        self.serial = 0
        self.review = False

    def view(self):
        return copy.deepcopy({"tasks": [record["row"] for record in self.records], "plan": self.plan,
                              "review": self.review})

    def event(self, payload):
        kind = _status(payload.get("type"))
        if kind in _QUESTION_TOOLS or kind == "agent_message":
            self.questions(payload, _identifier(payload.get("call_id")))
        elif kind in _REPLY_EVENTS:
            self.replies(payload, _identifier(payload.get("call_id")))
        elif kind == "plan_update":
            self.update_plan(payload)
        elif kind == "item_completed":
            self.item(_mapping(payload.get("item")))
        elif kind == "user_message":
            self.user_reply(payload.get("message"))
        elif kind in {"entered_review_mode", "review_started"}:
            self.review = True
        elif kind in {"exited_review_mode", "review_completed"}:
            self.review = False

    def item(self, item):
        kind = _status(item.get("type"))
        if kind == "user_message":
            self.user_reply(self.content(item.get("content", item.get("text")), {"text", "input_text"}))
        elif kind == "agent_message":
            self.questions(item, _identifier(item.get("call_id")))
        elif kind == "plan":
            self.update_plan(item)
        elif kind == "mcp_tool_call":
            call = _call_id(item)
            name = _name(item.get("name") or item.get("tool"))
            arguments = _mapping(_decode(item.get("arguments")))
            if name in _QUESTION_TOOLS:
                self.questions(arguments, call)
                if call:
                    self.tool_reply(item.get("result"), call)
            elif name == "update_plan":
                self.update_plan(arguments)

    @staticmethod
    def content(content, kinds):
        if isinstance(content, str):
            return content
        return "\n".join(
            part["text"]
            for part in _array(content)
            if isinstance(part, dict) and isinstance(part.get("text"), str)
            and _status(part.get("type", "text")) in kinds
        )

    def response(self, payload):
        kind = _status(payload.get("type"))
        if kind == "message":
            if payload.get("role") == "user":
                self.user_reply(self.content(payload.get("content"), {"input_text"}))
            elif payload.get("role") == "assistant":
                self.questions(payload, _identifier(payload.get("call_id")))
        elif kind in {"function_call", "custom_tool_call"}:
            name = _name(payload.get("name"))
            if name in _QUESTION_TOOLS or name == "update_plan":
                arguments = _mapping(_decode(payload.get("arguments", payload.get("input"))))
                if name in _QUESTION_TOOLS:
                    self.questions(arguments, _call_id(payload))
                else:
                    self.update_plan(arguments)
        elif kind in {"function_call_output", "custom_tool_call_output"}:
            call = _call_id(payload)
            if call and any(call in task["calls"] for task in self.records):
                self.tool_reply(payload.get("output"), call)

    def questions(self, payload, call):
        for question in _array(payload.get("questions"))[:_HISTORY]:
            values = _mapping(question)
            raw = values.get("question") or values.get("detail") or values.get("title") or question
            if not isinstance(raw, str) or _INTERNAL.search(raw):
                continue
            detail = _text(raw, 400)
            if not detail:
                continue
            raw_title = values.get("header") or values.get("title")
            if not isinstance(raw_title, str) or _INTERNAL.search(raw_title):
                raw_title = raw
            title = _text(raw_title, 100) or detail
            identifier = _identifier(values.get("id"))
            matching = [
                task for task in self.records
                if (identifier == task["id"] or not identifier or not task["id"])
                and raw == task["question"]
                and (not call or not task["calls"] or call in task["calls"])
                and (task["row"]["status"] == "open" or call in task["calls"])
            ]
            if len(matching) > 1:
                continue
            if matching:
                task = matching[0]
                if identifier and not task["id"]:
                    task["id"] = identifier
            else:
                self.serial += 1
                task = {
                    "id": identifier, "question": _identifier(raw),
                    "title": _identifier(raw_title), "calls": set(), "serial": self.serial,
                    "safe_options": True,
                    "row": {"title": title, "detail": detail if detail != title else "",
                            "choices": [], "status": "open"},
                }
                self.records.append(task)
                del self.records[:-_HISTORY]
            if call:
                task["calls"].add(call)
            if "options" in values:
                options = values["options"]
                choices, seen = [], set()
                valid = isinstance(options, list) and len(options) <= 32
                for option in _array(options)[:32]:
                    fields = _mapping(option)
                    original = fields.get("label") or fields.get("title") or fields.get("text") or option
                    label = _text(original, 150)
                    description = _text(fields.get("description"), 250)
                    unique = bool(label) and label.casefold() not in seen
                    valid = valid and unique and bool(_draft_text(original, 150))
                    if unique:
                        choices.append((label, description if description != label else ""))
                        seen.add(label.casefold())
                task["row"]["choices"] = choices
                task["safe_options"] = valid
            question = _draft_text(raw, 240)
            task["row"]["draft"] = None
            if question and task["safe_options"]:
                identity = (self.thread, task["serial"], task["id"], sorted(task["calls"]),
                            question, task["row"]["choices"])
                ref = hashlib.sha256(json.dumps(identity).encode("ascii")).hexdigest()[:24]
                task["row"]["draft"] = (ref, question)

    def tool_reply(self, output, call):
        decoded = _decode(output)
        fields = _mapping(decoded)
        if fields.get("isError") is True or fields.get("is_error") is True:
            return
        if isinstance(decoded, list):
            fields = {"content": decoded}
        structured = _mapping(fields.get("structuredContent", fields.get("structured_content")))
        body = self.content(fields.get("content"), {"text"})
        for value in (fields, structured, _mapping(_decode(body))):
            if isinstance(value.get("answers"), dict):
                self.replies(value, call)
                return

    def user_reply(self, raw):
        if not isinstance(raw, str):
            return
        message = raw.strip()
        if message.startswith(_ASYNC_REPLY_START) and message.endswith(_ASYNC_REPLY_END):
            replies = _decode(message[len(_ASYNC_REPLY_START):-len(_ASYNC_REPLY_END)])
            for entry in _array(replies)[:_HISTORY]:
                reply = _mapping(entry)
                title = _identifier(reply.get("question"))
                answer = reply.get("answer")
                if not title or not isinstance(answer, str) or not answer.strip():
                    continue
                matches = [task for task in self.records if task["title"] == title]
                if len(matches) > 1:
                    identifier = _identifier(reply.get("questionItemId"))
                    matches = [task for task in matches if identifier and identifier == task["id"]]
                if len(matches) == 1:
                    matches[0]["row"]["status"] = "done"
            return
        if _INTERNAL.search(raw):
            return
        if message.startswith(_DRAFT_MARKER):
            self.submitted_draft(message)
            return
        wrapper = _ASYNC.match(raw)
        if wrapper:
            start = raw.find("{", wrapper.end())
            if start != -1:
                try:
                    value, _ = json.JSONDecoder().raw_decode(raw[start:])
                except (ValueError, RecursionError):
                    return
                self.replies(_mapping(value))
            else:
                answers = dict(re.findall(
                    r"(?im)^\s*(?:[-*]\s*)?Question:\s*([^\n]+)\n"
                    r"\s*(?:[-*]\s*)?Answer:\s*([^\n]+)", raw[wrapper.end():]
                ))
                self.replies({"answers": answers})
        elif message.startswith("{"):
            self.replies(_mapping(_decode(message)))

    def submitted_draft(self, message):
        matches = []
        for task in self.records:
            row = task["row"]
            if row["status"] != "open" or not row["draft"]:
                continue
            prefix = task_reply(row, "answer") + " "
            if not message.startswith(prefix.rsplit("Answer: ", 1)[0]):
                continue
            replies = [task_reply(row, action) for action in ("done", "reject")]
            replies.extend(task_reply(row, "choose", index) for index in range(len(row["choices"])))
            if message in replies or (message.startswith(prefix) and message[len(prefix):].strip()):
                matches.append(row)
        if len(matches) == 1:
            matches[0]["status"] = "done"

    def replies(self, payload, call=""):
        for key, value in _mapping(payload.get("answers")).items():
            if isinstance(value, dict):
                value = value.get("answers", value.get("answer"))
            values = [value] if isinstance(value, str) else _array(value)
            if not key or not any(isinstance(answer, str) and answer.strip() for answer in values):
                continue
            candidates = [task for task in self.records if not call or call in task["calls"]]
            matches = [task for task in candidates if key == task["id"]]
            if not matches:
                matches = [task for task in candidates if key in (task["title"], task["question"])]
            if len(matches) == 1:
                matches[0]["row"]["status"] = "done"

    def update_plan(self, payload):
        plan = payload.get("plan")
        if not isinstance(plan, list):
            return
        rows = []
        for value in plan[:_HISTORY]:
            item = _mapping(value)
            raw = item.get("step")
            step = _text(raw, 300) if isinstance(raw, str) and not _INTERNAL.search(raw) else ""
            status = _status(item.get("status"))
            if step and status in {"pending", "in_progress", "completed"}:
                rows.append({"step": step, "status": status})
        self.plan = rows


class Reader:
    def __init__(self, home=None):
        home = home or os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
        self.root = Path(os.path.abspath(os.path.expanduser(home)), "sessions").parts[1:]
        self.lookup = _DayLookup(self.root)
        self.binding = None
        self._reset_stream()

    def _reset_stream(self):
        self.tasks = Tasks(self.binding[1] if self.binding else "")
        self.stamp = None
        self.offset = 0
        self.anchor = b""
        self.prefix = b""
        self.partial = b""
        self.dropping = False
        self.verified = False

    def _legacy_entries(self, directory, pin, relative=()):
        if len(relative) == 3:
            yield from _scan_day(directory, relative, pin)
            return
        for name in _directories(directory, 4 if not relative else 2):
            yield None
            if name is None:
                continue
            try:
                child = os.open(name, _IO_FLAGS | os.O_DIRECTORY, dir_fd=directory)
            except OSError as error:
                if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    continue
                raise
            try:
                yield from self._legacy_entries(child, pin, (*relative, name))
            finally:
                os.close(child)

    def _locate(self, pin):
        if _uuid_days(pin):
            return self.lookup.find(pin)
        if len(pin) != 36:
            return None
        # Older exact IDs have no embedded date. Bound directory work per poll.
        deadline = time.monotonic() + _POLL_SECONDS
        match = None
        with _directory(self.root) as directory:
            entries = self._legacy_entries(directory, pin)
            try:
                for index, entry in enumerate(entries):
                    if index >= 32768 or time.monotonic() >= deadline:
                        return None
                    if entry:
                        if match:
                            return None
                        match = entry
            finally:
                entries.close()
        return match

    def snapshot(self, title, *, for_draft=False):
        """Return the verified thread and its current task view, or no binding."""
        pin = title_pin(title)
        try:
            if not pin:
                self.lookup.clear()
            binding = self._locate(pin) if pin else None
            if binding != self.binding or not binding:
                self.binding = binding
                self._reset_stream()
            if binding:
                relative, thread = binding
                self._tail(relative, thread)
                complete = self.stamp and self.offset == self.stamp[2] and not (self.partial or self.dropping)
                if self.verified and (not for_draft or complete):
                    return thread, self.tasks.view()
        except (OSError, ValueError):
            self.lookup.clear()
            self._reset_stream()
        return "", {}

    def _tail(self, relative, thread):
        *day, name = relative
        with _directory((*self.root, *day)) as directory:
            candidate = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(candidate.st_mode) or candidate.st_nlink != 1:
                raise ValueError("Invalid rollout")
            fd = os.open(name, _IO_FLAGS | os.O_NONBLOCK, dir_fd=directory)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or (info.st_dev, info.st_ino) != (candidate.st_dev, candidate.st_ino)):
                    raise ValueError("Invalid rollout")
                self._read(fd, info, thread)
            finally:
                os.close(fd)

    def _read(self, fd, info, thread):
        stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if (
            self.stamp is None or stamp[:2] != self.stamp[:2]
            or info.st_size < self.offset
            or info.st_size == self.stamp[2] and stamp != self.stamp
            or os.pread(fd, len(self.prefix), 0) != self.prefix
            or os.pread(fd, len(self.anchor), self.offset - len(self.anchor)) != self.anchor
        ):
            self._reset_stream()
        self.stamp = stamp
        budget = min(_READ_BUDGET, info.st_size - self.offset)
        deadline = time.monotonic() + _POLL_SECONDS
        while budget > 0 and time.monotonic() < deadline:
            chunk = os.pread(fd, min(_READ_SIZE, budget), self.offset)
            if not chunk:
                break
            consumed = self._consume(chunk, deadline, thread)
            self.offset += consumed
            budget -= consumed
            self.prefix = (self.prefix + chunk[:min(256, consumed)])[:256]
            self.anchor = (self.anchor + chunk[max(0, consumed - 256):consumed])[-256:]
            if consumed < len(chunk):
                break

    def _consume(self, chunk, deadline, thread):
        start = 0
        lines = 0
        while start < len(chunk):
            end = chunk.find(b"\n", start)
            size = (len(chunk) if end < 0 else end) - start
            if not self.dropping and len(self.partial) + size <= _MAX_LINE:
                line = self.partial + chunk[start:start + size]
                if end < 0:
                    self.partial = line
                else:
                    self._line(line, thread)
            else:
                if not self.verified:
                    raise ValueError("Missing rollout metadata")
                self.partial = b""
                self.dropping = end < 0
            if end < 0:
                return len(chunk)
            self.partial = b""
            start = end + 1
            lines += 1
            if lines % 64 == 0 and time.monotonic() >= deadline:
                break
        return start

    def _line(self, line, thread):
        if not line.strip():
            return
        entry = _mapping(_decode(line))
        kind = entry.get("type")
        payload = _mapping(entry.get("payload"))
        if not self.verified or kind == "session_meta":
            if kind != "session_meta" or _uuid(payload.get("id")) != thread:
                raise ValueError("Rollout ID mismatch")
            self.verified = True
        elif kind == "event_msg":
            self.tasks.event(payload)
        elif kind == "response_item":
            self.tasks.response(payload)
