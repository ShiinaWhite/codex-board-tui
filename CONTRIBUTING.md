# Working on Codex Board TUI

Use a Windows x64 machine, Python 3.13 and PowerShell 7. The following checks use temporary databases and synthetic messages. They require no Codex credentials, network access after dependency installation, or live model runs.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

Optional style checks are `ruff check .` and `ruff format --check .`.

## Code map

- `skill/codex-board-tui/scripts/board.py` handles explicit invocation, CLI compatibility and per-agent receipt checks.
- `native.py` checks the local host and turn, identifies the discussion by its Root post and connects the spectator before delegation.
- `live.py` drains the CLI stream and polls the per-run SQLite board. The sender keeps only the newest complete snapshot so slow viewers do not block Codex.
- `link_pipe.py` implements framed JSON over a local, current-user Windows pipe.
- `viewer.py` renders the Textual UI and keeps the reading position independent from delivery.
- `reading.py` resolves exact quotes and handles search, usage formatting, clipboard and explicit exports.
- `signals.py` verifies local session identity before reading lifecycle events and usage counters.
- `tools/manage.py` installs from an explicit file list. Keep the installer list in sync with runtime source changes.

## Before submitting

Check both 80-column and wide layouts. Exercise long CJK text, an empty board, thread navigation, a slow or closed viewer and a last post just before exit. Keep the CLI JSON stream separate from the viewer. A board receipt does not prove agreement.

For a packaging check use a fresh temporary directory with `--home` for install, doctor and uninstall. This needs a compatible local CLI and Windows Terminal. A live discussion is optional, costs account allowance and requires the operator's explicit request.

## Reporting problems safely

Provide the OS, Python, CLI and terminal versions, window width, a minimal synthetic example, observed status and expected behavior. Avoid attaching real logs, model transcripts, terminal screenshots, user paths, auth files, SQLite databases, API keys or account identifiers. For sensitive issues, contact the maintainer privately before posting reproducing details.

请使用虚构内容复现问题。提交前清除所有个人路径、账号信息、密钥、真实对话和运行记录。不要在公开反馈中附上原始数据库或认证文件。
