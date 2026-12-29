"""Offline checks. No Codex calls, real posts or windows."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "skill" / "codex-board-tui" / "scripts")
)
import board
import link_pipe
import live
from viewer import Board, cell_len, wrap

SAMPLE = [
    ("north", 1, "建议用 Textual 做独立旁观窗口。保留原来的桌面输出，让每次讨论都有自己的终端。"),
    (
        "west",
        2,
        "启动器可以每隔 320 毫秒只读查询本场的新帖。队列太慢时跳过旧画面，但保留所有帖子。",
    ),
    ("east", 3, "我希望上翻时能安心读完长消息。有人回复就显示未读数，按 End 再追到最新。"),
    (
        "west",
        1,
        "同意 North 的建议。窗口关闭只结束旁观。最后一批消息写入缓存后，启动器再清理数据库。",
    ),
    (
        "north",
        3,
        "窗口从 160 列缩小到 80 列后，中文会重新换行。建议按正文中的字符位置找回刚才那一段。",
    ),
    (
        "east",
        2,
        "采纳 West 的补充。讨论结束时如果还在读旧帖，可以继续停留，右上角独立显示同步状态。",
    ),
]


def fill(folder, n=6, long=False):
    with closing(sqlite3.connect(folder / "agent_message_board_1.sqlite")) as c, c:
        c.execute("pragma journal_mode=wal")
        c.execute("create table if not exists posts(seq int,board text,payload text)")
        c.execute("delete from posts")
        c.execute("insert into posts values(0,'foreign','invalid')")
        for i, (who, thread, text) in enumerate(SAMPLE[:n], 1):
            if long and i == 2:
                text = text * 30 + "\x1b[31m\u202e[bold red]text[/]"
            data = dict(
                text=text,
                metadata=dict(
                    message_id=str(i),
                    thread_id=str(thread),
                    author="/root/" + who,
                    channel_name="design-review",
                    created_at=f"2025-01-01T12:15:{10 + i * 3}+08:00",
                ),
            )
            c.execute("insert into posts values(?, 'test',?)", (i, json.dumps(data)))


class Check(unittest.IsolatedAsyncioTestCase):
    async def test_reading(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)
            fill(db, 4, True)
            m = live.Monitor(3)
            app = Board(m.start(False))
            async with app.run_test(size=(160, 34)) as pilot:
                m.poll(db, "test", 3)
                await pilot.pause(0.35)
                d = app.desk
                self.assertEqual(len(d.posts), 4)
                self.assertNotIn("\x1b", d.posts[1]["body"])
                self.assertNotIn("\u202e", d.posts[1]["body"])
                await pilot.press("pageup")
                self.assertFalse(d.follow)
                a = d.bookmark
                await pilot.resize_terminal(80, 26)
                await pilot.pause()
                self.assertEqual(d.rows[d.top_line][0], a[0])
                self.assertLessEqual(d.rows[d.top_line][1], a[1])
                for width in [80, 120, 160]:
                    await pilot.resize_terminal(width, 30)
                    await pilot.pause()
                    lines = d.render().plain.splitlines()
                    self.assertEqual([cell_len(line) for line in lines], [width] * 30)
                fill(db, 6, True)
                m.poll(db, "test", 3, True)
                await pilot.pause(0.35)
                self.assertTrue(m.finish()["final_ack"])
                self.assertEqual(d.unread, 2)
                self.assertEqual(a, d.bookmark)
                await pilot.press("end", "enter")
                self.assertEqual(d.thread, "2")
                self.assertEqual(len(d.filtered), 2)
                await pilot.press("escape", "1")
                self.assertEqual([p["who"] for p in d.filtered], ["east", "east"])
                await pilot.press("0", "space", "f")
                self.assertFalse(d.follow)
                self.assertEqual(d.left, 0)
                await pilot.press("end")
                self.assertEqual(d.selected, "6")
                self.assertTrue(d.follow)

    def test_isolation_and_disconnect(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)
            fill(db)
            a, b = live.Monitor(3), live.Monitor(3)
            x, y = a.start(False), b.start(False)
            self.assertNotEqual(x, y)
            first, second = link_pipe.connect(x), link_pipe.connect(y)
            link_pipe.send(first, {"hello": 1})
            link_pipe.send(second, {"hello": 1})
            a.poll(db, "missing", 0)
            b.poll(db, "test", 3)
            self.assertEqual(link_pipe.receive(first)["posts"], [])
            first.Close()
            packet = link_pipe.receive(second)
            self.assertEqual(len(packet["posts"]), 6)
            link_pipe.send(second, {"cached": link_pipe.receipt(packet)})
            b.poll(db, "test", 3, True)
            packet = link_pipe.receive(second)
            link_pipe.send(second, {"cached": link_pipe.receipt(packet)})
            second.Close()
            self.assertEqual(a.finish()["state"], "disconnected")
            self.assertEqual(b.finish()["state"], "complete")

    def test_process(self):
        with tempfile.TemporaryDirectory() as td:
            cmd = [
                sys.executable,
                "-c",
                'import sys;sys.stdin.read();print(\'{"type":"thread.started","thread_id":"test"}\');print(\'{"type":"turn.completed"}\')',
            ]
            rc, events, result = live.execute(
                cmd, td, None, "模拟", Path(td), 3, board.records, False
            )
            self.assertEqual((rc, len(events), result["state"]), (0, 2, "disabled"))
            with self.assertRaises(subprocess.TimeoutExpired):
                live.execute(
                    [sys.executable, "-c", "import time;time.sleep(5)"],
                    td,
                    None,
                    "",
                    Path(td),
                    3,
                    board.records,
                    False,
                    timeout=0.1,
                )

    def test_exit_race_and_closed_window(self):
        # Synthetic stdout, real SQLite, process and local transport.
        command = [
            sys.executable,
            "-B",
            "-c",
            """
from pathlib import Path
import sys
sys.path.insert(0,sys.argv[1])
from test_board import fill
import time
sys.stdin.read()
print('{"type":"thread.started","thread_id":"test"}', flush=True)
fill(Path.cwd(), 2)
time.sleep(.85)
fill(Path.cwd(), 6)
print('{"type":"turn.completed"}', flush=True)
""",
            str(Path(__file__).parent),
        ]
        for close in (True, False):
            starter = live.Monitor.start

            def start(m, starter=starter, close=close):
                token = starter(m, False)

                def client():
                    link = link_pipe.connect(token)
                    link_pipe.send(link, {"hello": 1})
                    while True:
                        data = link_pipe.receive(link)
                        if close:
                            break
                        link_pipe.send(link, {"cached": link_pipe.receipt(data)})
                        if data["end"]:
                            break
                    link.Close()

                threading.Thread(target=client, daemon=True).start()

            with tempfile.TemporaryDirectory() as td, patch.object(live.Monitor, "start", start):
                rc, events, r = live.execute(
                    command, td, dict(os.environ), "test", Path(td), 3, board.records
                )
                self.assertEqual(rc, 0)
                self.assertEqual(events[-1]["type"], "turn.completed")
                if close:
                    self.assertEqual(r["state"], "disconnected")
                else:
                    self.assertIn(2, r["live_counts"])
                    self.assertEqual(r["cached"], 6)
                    self.assertTrue(r["final_ack"])

    def test_cjk_punctuation(self):
        for body in ("这是一句中文。接着说", "请回看「引用」。明白吗？", "甲乙丙丁戊己，下一句"):
            for width in [10, 12, 14]:
                lines = wrap(body, width)
                self.assertEqual("".join(line for _, line in lines), body)
                for start, line in lines:
                    self.assertTrue(body.startswith(line, start))
                    self.assertLessEqual(cell_len(line), width)
                    self.assertFalse(line.startswith(("。", "，", "」", "？")))
                    self.assertFalse(line.endswith("「"))

    def test_cli_resolution(self):
        with tempfile.TemporaryDirectory() as temp:
            prefix = Path(temp)
            native = prefix / "custom dir/cli.exe"
            native.parent.mkdir()
            native.touch()
            with patch.dict(os.environ, {"CODEX_BOARD_CLI": str(native)}):
                self.assertEqual(board.find_cli(), native.resolve())
            with patch.dict(os.environ, {"CODEX_BOARD_CLI": "relative.exe"}):
                with self.assertRaises(RuntimeError):
                    board.find_cli()
            with (
                patch.dict(os.environ, {"APPDATA": temp, "CODEX_BOARD_CLI": ""}),
                patch.object(
                    board.shutil,
                    "which",
                    side_effect=lambda name: str(native) if name == "codex.exe" else None,
                ),
            ):
                self.assertEqual(board.find_cli(), native.resolve())
                exe = (
                    prefix / "npm/node_modules/@openai/codex-win32-arm64/vendor/arm64/bin/codex.exe"
                )
                exe.parent.mkdir(parents=True)
                exe.touch()
                self.assertEqual(board.find_cli(), exe.resolve())

    def test_guard(self):
        from types import SimpleNamespace

        for allow, brief in [(False, "test"), (True, " ")]:
            with self.assertRaises(ValueError):
                board.run(SimpleNamespace(explicit=allow), brief)
        m = live.Monitor(2)
        m.poll(Path("."), None, 0, True)
        self.assertFalse(m.latest["ok"])


if __name__ == "__main__":
    unittest.main()
