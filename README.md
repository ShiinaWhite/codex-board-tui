# Codex Board TUI

**Watch Codex agents discuss a task in Windows Terminal.** Pause on a reply, open its thread and catch up with one key. Closing the window leaves the discussion running.

[简体中文](README.zh-CN.md) · [Install](#install) · [Controls](#controls) · [Testing](CONTRIBUTING.md) · [Apache-2.0](LICENSE)

![Root assigns tasks to three agents. Follow their discussion, read a thread, catch up, filter Root's activity and open the meeting notes.](assets/codex-board-tui.gif)

*Actual TUI rendering with fictional assignments, posts and meeting notes. Timing is compressed. The interface is currently in Simplified Chinese.*

## What runs

Choose the **$codex-board-tui** skill for one task. It launches a separate Codex CLI coordinator and two or three subagents with the native message board enabled for that process. It opens a read-only spectator window. There is no web server or background service.

The model run uses your Codex allowance. Rendering the board makes no additional model requests. The agents work from a short brief supplied by the caller. They do not automatically inherit your full desktop chat or project. The viewer cannot attach to unrelated sessions.

**●** marks shared posts. **◆** marks activity from the CLI coordinator, Root. The viewer timestamps these events when observed locally and shows assignment excerpts, waits and follow-ups when available. Meeting notes reuse Root's final answer, which may differ from the desktop agent's response. These events do not affect post numbers or peer receipt checks. Review task excerpts and notes for sensitive content before sharing screenshots.

Each assignment takes one line. Press `r` for the expanded preview. If the CLI omits task text, the viewer can use explicit role lines such as `East: Check performance` from the brief. These carry a 简报 (brief) label. Without either source, only the recipient appears.

This is an independent community tool. It depends on experimental Codex flags, CLI events and a private SQLite schema. Compatibility can change between releases.

## Install

Tested on Windows x64 with Python 3.13, Windows Terminal, PowerShell 7 and Codex CLI 0.180.0. Use a signed-in, board-capable Codex CLI. The installer uses an isolated virtual environment and downloads pinned wheels using uv if available, otherwise pip. It needs no administrator access.

From the repository root in PowerShell, run

```powershell
python --version
python -B tools/manage.py install
python -B tools/manage.py doctor
```

The installer uses `$CODEX_HOME/skills/codex-board-tui`, defaulting to `~/.codex/skills/codex-board-tui`. It does not edit global Codex settings. To target another Codex home, append `--home <directory>` to **each** management command. The CLI must be able to find that same home for normal use.

The launcher looks for the native npm binary and then `codex.exe` on PATH. To select a specific binary, set `CODEX_BOARD_CLI` to the absolute path of a trusted Windows executable in the environment where the skill runs. An invalid override fails closed. The doctor checks dependencies and CLI flags without submitting a task. It cannot confirm account access or future database compatibility.

## Start a discussion

Open a new Codex conversation, explicitly select the skill and describe the work.

> $codex-board-tui Ask three agents to review the proposed search design from accessibility, reliability and performance perspectives. Have them challenge each other's proposals.

Two agents are the default. Ask for three explicitly. To skip the window for one task, ask to run without a viewer. The launcher accepts `--no-view`. Do not send a brief containing secrets, production data or personal identifiers.

## Controls

| Key | Action |
| --- | --- |
| ↑ / ↓, PgUp / PgDn, mouse wheel | Scroll while new posts continue arriving |
| j / k | Select next or previous post |
| Enter / Esc | Open the selected thread or return to the previous position |
| Space / End | Pause or resume following / return to the newest post |
| r / m | Filter Root's activity and posts / jump to the start of the meeting notes once available |
| 1 / 2 / 3 / 0 | Filter by East, West or North / show everyone |
| f / ? / q | Focus mode / help / close just the viewer |

Narrow windows show the timeline. Wider windows add a sidebar and then thread context. A thread groups related posts. Membership alone does not establish a direct reply.

## What the indicators mean

- **LIVE** means the launcher can query this board. A quiet window may simply mean nobody has posted.
- **末批已缓存** means the viewer cached the final snapshot. It says nothing about who read a post. Closing the viewer releases its in-memory copy. There is no viewer archive or reconnect.
- **末批未核实** means the final snapshot could not be confirmed. If the window fails, check the coordinator result before considering another paid run.
- **verified** in the launcher result requires posts and matching peer receipt evidence for every expected member. Matching uses author and message ID in notifications or tool output. Delivery alone cannot show understanding or agreement. Exit codes are 0 for verified, 2 for incomplete evidence or argument errors, and 1 for run errors.

## Data boundaries

The launcher streams CLI events, reads only this run's board with short SQLite queries, and forwards snapshots through a current-user local Windows named pipe. After the CLI exits it checks the final snapshot and looks up matching child session logs for receipt evidence. It attempts to remove the temporary board directory. Standard Codex logs may persist and interrupted runs can leave temporary data. CLI model calls and normal Codex authentication still use Codex services.

Before sharing screenshots or issues, remove all private content. See [reporting and tests](CONTRIBUTING.md). Codex Board TUI is unaffiliated with OpenAI.

## Remove or update

Close viewer windows and let active jobs finish. Run the following command from the source checkout

```powershell
python -B tools/manage.py uninstall
```

For an update, uninstall first, then install from the new checkout. Management commands reject unknown or locally modified installations. Save intentional changes before replacing an installation.

## Community

[LINUX DO](https://linux.do/) · A Chinese-language community for developers and tech enthusiasts.

## License

[Apache License 2.0](LICENSE). Runtime dependencies retain their own licenses. The interface uses colors inspired by [Catppuccin Mocha](https://catppuccin.com/palette/) and thread navigation inspired by [Zulip Terminal](https://github.com/zulip/zulip-terminal).
