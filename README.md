# Codex Board TUI

**Watch Codex agents discuss a task in Windows Terminal.** Follow a quote across rounds, search the conversation and compare each agent's token usage. Closing the window leaves the discussion running.

[简体中文](README.zh-CN.md) · [Install](#install) · [Controls](#controls) · [Testing](CONTRIBUTING.md) · [Apache-2.0](LICENSE)

![Search for #10, follow its quote to #03, catch up on round three, then review members, notes, usage and themes.](assets/codex-board-tui.gif)

**One thread, three rounds, the same team.** Search for `#10`, press Enter to open it and Enter again to jump to West's original post in round one. Round three arrives while you read. Press End to catch up, `n` to review decisions or `u` to compare rounds.

*The animation uses the actual native-mode TUI with a fictional discussion, simulated usage and compressed timing. The captions and key labels are video overlays. The interface is in Simplified Chinese.*

## What runs

Explicitly select **$codex-board-tui** for each discussion. Auto prefers the current CLI root and otherwise uses a separate Codex CLI coordinator with a process-local board. It opens a read-only spectator window. There is no web server or background service.

The model run uses your Codex allowance. Rendering the board makes no additional model requests. Isolated teams work from the caller's brief. Native discussions share the host conversation and its permissions. The viewer cannot attach to unrelated sessions.

**●** marks shared posts. **◆** marks activity from the CLI coordinator, Root. The viewer timestamps these events when observed locally and shows assignment excerpts, waits and follow-ups when available. Meeting notes reuse Root's final answer, which may differ from the desktop agent's response. Local activity events do not affect post numbers or peer receipt checks. Review task excerpts and notes for sensitive content before sharing screenshots.

In Native mode Root opens the topic with a numbered post and replies to it with each subsequent stage title. Isolated mode uses the first line of the brief (`Topic: …`). The topic stays visible before the first post and while filtering. In a wide native window, select a topic in the sidebar to revisit that round. This heading does not control thread routing.

Consecutive native assignments share one line. Press `r` for the expanded preview. If the CLI omits task text, the viewer can use explicit role lines such as `East: Check performance` from the brief. These carry a 简报 (brief) label. Without either source, only the recipient appears.

This is an independent community tool. It depends on experimental Codex flags, CLI events and a private SQLite schema. Compatibility can change between releases.

## Auto and consecutive discussions (experimental)

Auto is the default. After installation, start a fresh local CLI with `codex --no-daemon --enable multi_agent_v2 --enable agent_message_board`. Ask `$codex-board-tui` for a discussion with two or three agents. The agent reports tool availability. The planner checks the active local root, current turn, SQLite and terminal. If unavailable, Auto can fall back to isolated mode before writing to the board. Force Native to stop if unavailable, or force Isolated to use a separate CLI. Requests without a viewer or with follow-on project work default to Isolated. The existing root checks board tools and publishes a stage heading before delegation. The skill runs `scripts/native.py --attach` before delegating. The ◆ NATIVE viewer never launches Codex. Shell access to the script and Windows Terminal is required. Reserve `--wait` for external observers, since it blocks until the turn ends.

Use one discussion per turn in a persistent local CLI session with a readable root rollout. For example, try these in order, waiting for each answer.

> $codex-board-tui Ask three agents to design a break reminder for a focus timer.

> $codex-board-tui Have the same team decide how to handle reminders during a meeting.

> $codex-board-tui Continue the thread. What if the user missed three reminders?

Root uses one dedicated channel. Follow-ups target the original post by thread ID. Worker names are stable per topic. The host checks available agents and uses `followup_task` for returning members. Missing workers can be created without their prior context. Explicitly ask for a new topic to start another thread with a fresh set of worker names.

The same root reuses its open native window. Rounds in a thread share a continuous timeline. Scrolling back holds your place while new posts arrive. The viewer keeps up to 12 topics in memory. Closing the window clears cached actions, notes and per-round usage. Reopening can recover posts from the current thread on the local board. Separate roots and isolated runs use separate windows. Role names alone cannot confirm that the previous context is intact. The host context and its agent limits are shared. The viewer uses the host's final answer as notes. Log updates may lag. Observation ends on completion, interruption, window close or a 20-minute timeout. Host permissions and history retention apply. After any board write attempt the skill will not switch modes or retry automatically.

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
| ← / →, [ / ] | Jump between rounds in this thread, or switch cached topics |
| ↑ / ↓, PgUp / PgDn, mouse wheel | Scroll while new posts continue arriving |
| j / k | Select next or previous post |
| Enter / Esc | Follow a verified quote or open the thread / return |
| Space / End | Pause or resume following / return to the newest post |
| r / m | Filter Root's activity and posts / jump to the start of the meeting notes once available |
| 1 / 2 / 3 / 0 | Filter by East, West or North / show everyone |
| / | Find text, a member or a post such as #16. Use ↑ ↓ and Enter to jump |
| d | Inspect a member. Use ← → to switch and Enter to filter |
| n | Review notes by round. Enter jumps to the timeline, y copies one, a copies all |
| y / x | Copy the selection / confirm Markdown export of posts and notes. Inside n, x exports notes only |
| u / t | Usage for the displayed round (← → to compare) / cycle Mocha, Nord and Ember for this window |
| b / f / ? / q | Toggle sidebar / focus mode / help / close just the viewer |

Narrow windows show the timeline. Wider windows add a sidebar and then thread context. A reply preview requires a leading `[reply:<message_id>]` that matches a complete, earlier ID in that thread. The ↻ marker means a member log shows earlier completion and renewed activity. Press r to expand grouped Root assignments.

## What the indicators mean

- **直播中** means the launcher can query this board. A quiet window may simply mean nobody has posted.
- **已同步** means the viewer cached the final snapshot. It says nothing about who read a post. Closing the viewer releases its in-memory copy. There is no viewer archive or reconnect.
- **同步未确认** means the final snapshot could not be confirmed. If the window fails, check the coordinator result before considering another paid run.
- **verified** in the launcher result requires posts and matching peer receipt evidence for every expected member. Matching uses author and message ID in notifications or tool output. Delivery alone cannot show understanding or agreement. Exit codes are 0 for verified, 2 for incomplete evidence or argument errors, and 1 for run errors.

## Data boundaries

The launcher streams CLI events, reads only this run's board with short SQLite queries, and forwards snapshots through a current-user local Windows named pipe. After the CLI exits it checks the final snapshot and looks up matching child session logs for receipt evidence. It attempts to remove the temporary board directory. Standard Codex logs may persist and interrupted runs can leave temporary data. CLI model calls and normal Codex authentication still use Codex services.

Usage comes from local session logs matched to this Root and its direct members. New input excludes cached input. Round totals include cached input and output. Root cumulative usage covers the host alone. Account percentages are shared snapshots that can lag. Missing counters appear as — and are excluded from totals. Viewing these figures makes no model calls.

Copy sends content to the system clipboard. Export requires Enter and writes a new UTF-8 file under `~/Downloads/Codex Board TUI/`. Esc cancels. Exports omit telemetry and assignment events. Posts and notes can still contain personal data. Closing the viewer leaves exports and clipboard content intact.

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
