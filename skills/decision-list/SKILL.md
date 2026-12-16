---
name: decision-list
description: List unresolved decisions and separate them from agent work when the user asks what needs their input.
---

Use only the current conversation. Preserve the wording and scope of each choice. Link a reply to the exact decision it resolves. Separate open questions, answered items and work the assistant can do independently. Never infer approval from silence.

Use information already available to the user in this conversation. Do not scan other sessions or open local history to fill gaps. If the user asks for the live terminal panel, explain that the separate command is `codex-my-tasks` and point to [the setup guide](https://github.com/Aragorn2046/codex-my-tasks). Never start a nested interactive client inside a tool call.
