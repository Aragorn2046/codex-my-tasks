# Codex My Tasks

A Codex CLI task sidebar with pending questions, numbered choices and plan progress.

Keep your decisions separate from the work Codex is doing. Read pending questions and choices beside the prompt, then answer in Codex.

```text
My tasks

Pending (1)
 Field guide
 How should the guide group trail notes?
  1. By distance — List routes from the
     shortest to the longest.
  2. By terrain — Group routes with
     similar ground conditions.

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

## Try it locally

Use macOS or Linux with Python 3.11+, a recent tmux and an installed, signed-in Codex CLI. Run the demo before starting a live session. It uses fictional data.

```sh
git clone https://github.com/Aragorn2046/codex-my-tasks.git
cd codex-my-tasks
python3 -m codex_my_tasks --demo
```

## Install and launch

From the repository directory, install the command with [pipx](https://pipx.pypa.io/).

```sh
pipx install .
codex-my-tasks
```

Run `codex-my-tasks resume` to return to a conversation. Use `--help` for the available options. Start with a wide terminal and use one companion at a time.

F8 focuses the task panel. Scroll with the arrow keys. F9 toggles the panel. Esc returns to the composer. Only structured questions and plan events appear automatically.

## Motion

The live terminal animates its highlights. To reduce motion, set `CODEX_DECK_MOTION=0` before launch. The offline demo stays still so you can inspect the layout.

## Optional Codex skill

The GitHub marketplace includes a companion skill for use inside a chat. Installing the skill leaves your terminal layout unchanged. Start the live panel with `codex-my-tasks`.

```sh
codex plugin marketplace add Aragorn2046/codex-flightdeck
codex plugin add codex-my-tasks@codex-terminal-tools
```

In a new conversation, try `$decision-list`. List unresolved decisions and separate them from agent work when the user asks what needs their input.

## Data and limits

The companion runs locally. It reads the active session and displays data in your terminal. Anyone who can see that terminal may see conversation content. Use care with screen sharing. Your normal Codex account and network settings still apply.

Codex can change its status format and session records between releases. If the panel has no data, check the terminal width and the active session. Launch `codex` directly to use the standard interface.

## Development

```sh
python3 -m unittest discover -s tests
```

Remove the command with `pipx uninstall codex-my-tasks`.

## Credits

The interface takes inspiration from the Flightdeck, My Answers, Human in the Loop and Deck interfaces for Claude Code. The Codex implementation runs separately and needs no Claude installation.

## Related projects

- [Codex Flightdeck](https://github.com/Aragorn2046/codex-flightdeck)
- [Codex My Answers](https://github.com/Aragorn2046/codex-my-answers)
- [Codex My Tasks](https://github.com/Aragorn2046/codex-my-tasks)
- [Codex Usage Deck](https://github.com/Aragorn2046/codex-usage-deck)

Independent community software for Codex CLI. MIT licensed. See [LICENSE](LICENSE).
