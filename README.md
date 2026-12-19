# Codex My Tasks

A Codex CLI task sidebar with pending questions, numbered choices and plan progress.

Keep your decisions separate from the work Codex is doing. Read pending questions and choices beside the prompt, then answer in Codex.

```text
▌ My tasks · 1 pending

Pending (1)
 Field guide
 How should the guide group trail notes?
  1. By distance — List routes from the
     shortest to the longest.
  2. By terrain — Group routes with
     similar ground conditions.
 [Reply] [Done] [Reject]

Done (1)
 Map labels
 Include elevation markers?
  1. Include markers
  2. Use plain labels

Plan checklist
[x] Sort trail notes
[~] Draft the route index
[ ] Check the map legend

F8 Focus · F9 Toggle · j/k/↑↓ Scroll · Esc Codex
```

My Tasks uses color to distinguish pending decisions from completed ones. The checklist keeps the current step visible.

## Install the terminal tool

Use Python 3.11 or later, modern tmux and a signed-in Codex CLI on macOS or Linux. Install with [pipx](https://pipx.pypa.io/) from the tagged source.

```sh
pipx install git+https://github.com/Aragorn2046/codex-my-tasks.git@v0.3.0
codex-my-tasks --demo
codex-my-tasks
```

The offline demo uses fictional data. To resume an existing conversation, run `codex-my-tasks resume`. Use one companion at a time.

Click a choice to prepare a draft in Codex. Review the draft and press Enter yourself. If the prompt is busy or occupied, use native Codex controls. F8 focuses the task panel, F9 toggles it and Esc returns to Codex.

## Optional Codex skill

This companion skill works inside chat. Start the terminal command above for the live interface.

```sh
codex plugin marketplace add Aragorn2046/codex-flightdeck
codex plugin add codex-my-tasks@codex-terminal-tools
```

In a new conversation, try `$decision-list`. List unresolved decisions and separate them from agent work when the user asks what needs their input.

## Privacy and compatibility

The panel reads local data for the current thread. Anyone who can see your screen may see conversation content. Your normal Codex account settings still apply. The tool adds no telemetry. Session records and terminal behavior can change between Codex releases. Some information appears only after the first turn.

Launch `codex` directly for the standard interface. Run `pipx uninstall codex-my-tasks` to remove the terminal command.

## Run from source

```sh
git clone https://github.com/Aragorn2046/codex-my-tasks.git
cd codex-my-tasks
python3 -m unittest discover -s tests
python3 -m codex_my_tasks --demo
```

The interface takes inspiration from the Flightdeck, My Answers, Human in the Loop and Deck interfaces for Claude Code. The Codex implementation runs separately and needs no Claude installation.

## Related projects

- [Codex Flightdeck](https://github.com/Aragorn2046/codex-flightdeck)
- [Codex My Answers](https://github.com/Aragorn2046/codex-my-answers)
- [Codex My Tasks](https://github.com/Aragorn2046/codex-my-tasks)
- [Codex Usage Deck](https://github.com/Aragorn2046/codex-usage-deck)
- [Codex Tabs](https://github.com/Aragorn2046/codex-tabs)
- [Codex History](https://github.com/Aragorn2046/codex-history)

Independent community software for Codex CLI. MIT licensed. See [LICENSE](LICENSE).
