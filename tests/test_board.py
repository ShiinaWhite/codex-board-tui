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
    async def test_topic_before_posts(self):
        self.assertEqual(live.brief_topic("Private brief\nTopic: hidden"), "")
        self.assertEqual(live.brief_topic("East: 体验"), "")
        topic = live.brief_topic("议题：要不要离线同步？\nprivate")
        self.assertEqual(topic, "要不要离线同步？")
        monitor = live.Monitor(2, topic=topic)
        monitor.poll(None, None, 0)
        app = Board()
        async with app.run_test(size=(48, 22)) as pilot:
            app.show_snapshot(monitor.latest)
            await pilot.press("r")
            lines = app.desk.render().plain.splitlines()
            self.assertIn(topic, lines[1])
            self.assertNotIn("private", str(lines))
            self.assertEqual([cell_len(line) for line in lines], [48] * 22)

    async def test_root_timeline(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)
            fill(db, 2)
            with closing(sqlite3.connect(db / "state_1.sqlite")) as c, c:
                c.execute("create table threads(id text, agent_path text)")
                c.execute("insert into threads values('worker','/root/west')")
            m = live.Monitor(3)
            events = [
                dict(type="thread.started", thread_id="test"),
                dict(type="item.started", item=dict(tool="spawn_agent")),
                dict(
                    type="item.completed",
                    item=dict(
                        tool="spawn_agent",
                        sender_thread_id="test",
                        receiver_thread_ids=["worker"],
                        prompt="核实数据来源\x1b" * 30,
                    ),
                ),
                dict(type="item.started", item=dict(tool="wait_agent")),
            ]
            m.activity.observe(events, "test")
            m.poll(db, "test", 1)
            self.assertTrue(m.latest["waiting"])
            self.assertEqual(m.latest["activity"][1]["target"], "West")
            self.assertEqual(len(m.latest["activity"][1]["text"]), 116)
            app = Board()
            async with app.run_test(size=(132, 38)) as pilot:
                d = app.desk
                d.apply(m.latest)
                await pilot.pause()
                self.assertIn("等待中", d.render().plain)
                await pilot.click(d, offset=(5, 9))
                self.assertEqual(d.member, "root")
                self.assertNotIn("\x1b", d.render().plain)
                self.assertIn("核实数据来源", d.render().plain)
                await pilot.press("enter")
                self.assertIsNone(d.thread)
                events.extend(
                    [
                        dict(type="item.completed", item=dict(tool="wait_agent")),
                        dict(
                            type="item.completed",
                            item=dict(
                                tool="followup_task",
                                receiver_thread_ids=["worker"],
                                prompt="private",
                            ),
                        ),
                        dict(
                            type="item.completed",
                            item=dict(type="agent_message", phase="commentary", text="private"),
                        ),
                        dict(type="item.completed", item=dict(type="reasoning", text="private")),
                        dict(
                            type="item.completed",
                            item=dict(
                                sender_thread_id="worker",
                                type="agent_message",
                                phase="final_answer",
                                text="private",
                            ),
                        ),
                        dict(
                            type="item.completed",
                            item=dict(
                                type="agent_message",
                                phase="final_answer",
                                text="结论\n" + "中文讨论记录" * 600,
                            ),
                        ),
                    ]
                )
                m.activity.observe(events, "test")
                m.poll(db, "test", 1, True)
                packet = m.latest
                self.assertNotIn("private", json.dumps(packet))
                self.assertEqual(
                    [a["kind"] for a in packet["activity"]],
                    ["open", "assign", "wait", "followup", "summary"],
                )
                self.assertEqual(len(packet["posts"]), 2)
                packet["posts"][0]["author"] = "/root"
                d.apply(packet)
                await pilot.pause()
                self.assertEqual(len(d.filtered), 6)
                self.assertEqual(d.index["1"]["no"], "#01")
                await pilot.press("j", "enter")
                self.assertEqual(d.thread, "1")
                await pilot.press("escape")
                self.assertEqual(d.member, "root")
                await pilot.click(
                    d, offset=(4, next(y for y, k in d.shortcuts.items() if k == "n"))
                )
                self.assertEqual(d.panel, "notes")
                await pilot.press("enter")
                self.assertEqual(d.selected, d.summary["id"])
                self.assertIn("结论", d.render().plain)
                await pilot.press("1", "m")
                for width in (80, 132, 160):
                    await pilot.resize_terminal(width, 30)
                    await pilot.pause()
                    lines = d.render().plain.splitlines()
                    self.assertEqual([cell_len(line) for line in lines], [width] * 30)
                    self.assertIn("会议纪要", lines[3])
                await pilot.click(d, offset=(4, 10))
                self.assertEqual(d.member, "east")
                await pilot.press("0", "r", "escape")
                self.assertTrue(d.follow)

    def test_root_missing_fields(self):
        a = live.RootActivity()
        events = [
            dict(type="item.completed", item=dict(tool="spawn_agent", status="failed")),
            dict(type="item.completed", item=dict(tool="spawn_agent", receiver_thread_ids=["id"])),
        ]
        a.observe(events, "root")
        a.observe(events, "root")
        with tempfile.TemporaryDirectory() as td:
            actions = a.snapshot(Path(td))
            self.assertEqual(len(actions), 1)
            self.assertEqual(actions[0]["target"], "成员")
            self.assertFalse(actions[0]["text"])

    def test_root_roles_from_brief(self):
        a = live.RootActivity()
        a.roles = live.brief_roles(
            "只读。East 评估新用户发现性，West 评估阅读打扰，North 评估证据和额度。"
        )
        self.assertEqual(
            a.roles, dict(East="评估新用户发现性", West="评估阅读打扰", North="评估证据和额度")
        )
        self.assertEqual(
            live.brief_roles("East: design\nWest: cost\nEast: quality\nNo SQL"),
            {"East": "", "West": "cost"},
        )
        a.names["id"] = "East"
        a.observe(
            [
                dict(
                    type="item.completed",
                    item=dict(tool="spawn_agent", receiver_thread_ids=["id"], prompt=None),
                )
            ],
            "root",
        )
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(a.snapshot(Path(td))[0]["text"], "简报 · 评估新用户发现性")

    async def test_root_summary_does_not_interrupt_reading(self):
        app = Board()
        async with app.run_test(size=(80, 20)) as pilot:
            d = app.desk
            with tempfile.TemporaryDirectory() as td:
                db = Path(td)
                fill(db, 4, True)
                m = live.Monitor(3)
                a = m.activity
                a.names["id"] = "East"
                events = [
                    dict(
                        type="item.completed",
                        item=dict(
                            tool="spawn_agent", receiver_thread_ids=["id"], prompt="长任务" * 40
                        ),
                    )
                ]
                a.observe(events, "test")
                m.poll(db, "test", 3)
                d.apply(m.latest)
                await pilot.pause()
                self.assertEqual(sum(r[0] == "root:0" for r in d.rows), 1)
                await pilot.press("pageup")
                old = (d.selected, d.bookmark)
                events.append(
                    dict(
                        type="item.completed",
                        item=dict(
                            type="agent_message",
                            phase="final_answer",
                            text="## 纪要\n**共识** [bold]字面内容[/]",
                        ),
                    )
                )
                a.observe(events, "test")
                m.poll(db, "test", 3, True)
                d.apply(m.latest)
                await pilot.pause()
                self.assertEqual(old, (d.selected, d.bookmark))
                self.assertEqual(d.unread, 1)
                await pilot.press("m")
                self.assertIn("共识 [bold]字面内容[/]", d.render().plain)
                self.assertNotIn("**", d.render().plain)
                await pilot.press("r")
                self.assertGreater(sum(r[0] == "root:0" for r in d.rows), 1)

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
