"""Native CLI routing and per-turn observation without model calls."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill/codex-board-tui/scripts"))
import native
from viewer import Board


class Native(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.db = Path(td.name)
        self.root = str(uuid4())
        self.channel = native.board_channel(self.root)
        self.members = native.team(self.root, "1", 2)
        self.log = self.db / "sessions" / (self.root + ".jsonl")
        self.log.parent.mkdir()
        self.board = self.db / "agent_message_board_1.sqlite"
        with closing(sqlite3.connect(self.db / "state_1.sqlite")) as c, c:
            c.execute("create table threads(id text,agent_path text,rollout_path text)")
            c.execute("insert into threads values(?,null,?)", (self.root, str(self.log)))
        with closing(sqlite3.connect(self.board)) as c, c:
            c.execute("create table posts(seq integer,board text,channel text,payload text)")
            c.execute("create table channels(board text,name text)")
            c.execute("insert into channels values(?,?)", (self.root, self.channel))
            c.execute("insert into posts values(1,?, 'other','bad')", (self.root,))
            c.execute("insert into posts values(2,'foreign',?,'bad')", (self.channel,))
        self.stage("current", 1, "离线阅读")
        self.emit("session_meta", id=self.root, session_id=self.root)
        self.emit(
            "event_msg", type="task_complete", turn_id="previous", last_agent_message="private"
        )
        self.emit("event_msg", type="task_started", turn_id="current")
        self.params = dict(
            home=self.db,
            db=self.db,
            root=self.root,
            channel=self.channel,
            workers=2,
            roles={"East": "体验"},
        )

    def stage(self, turn, seq, title, thread="1"):
        data = dict(
            metadata=dict(
                author="/root",
                channel_name=self.channel,
                message_id=str(seq),
                thread_id=thread,
                created_at="2025-01-01T12:00:00+00:00",
            ),
            text=native.stage_prefix(self.root, turn) + " " + title,
        )
        with closing(sqlite3.connect(self.board)) as c, c:
            c.execute(
                "insert into posts values(?,?,?,?)",
                (seq, self.root, self.channel, json.dumps(data)),
            )

    def follow(self, role):
        name = self.members[role]
        self.emit(
            "response_item",
            type="function_call",
            name="followup_task",
            call_id=name,
            arguments=json.dumps(dict(target="/root/" + name, message="private")),
        )
        self.emit("response_item", type="function_call_output", call_id=name, output="sent")

    def session(self):
        return native.NativeSession(**self.params)

    def emit(self, kind, **p):
        with self.log.open("ab") as f:
            f.write(json.dumps(dict(type=kind, payload=p)).encode() + b"\n")

    def spawn(self, name):
        name = self.members[name]
        self.emit(
            "response_item",
            type="function_call",
            name="spawn_agent",
            call_id=name,
            arguments=json.dumps(dict(task_name=name, message="private")),
        )
        self.emit(
            "response_item",
            type="function_call_output",
            call_id=name,
            output=json.dumps(dict(task_name="/root/" + name)),
        )

    def post(self, start=3):
        with closing(sqlite3.connect(self.board)) as c, c:
            for i, who in enumerate(self.members, start):
                data = dict(
                    metadata=dict(
                        author="/root/" + self.members[who],
                        channel_name=self.channel,
                        message_id=str(i),
                        thread_id="1",
                        created_at="2025-01-01T12:00:00",
                    ),
                    text="分享发现",
                )
                c.execute(
                    "insert into posts values(?,?,?,?)",
                    (i, self.root, self.channel, json.dumps(data)),
                )

    async def test_live(self):
        session = self.session()
        m = session.monitor
        app = Board(m.start(False))
        async with app.run_test(size=(132, 38)) as pilot:
            session.update()
            self.assertEqual(len(m.latest["posts"]), 1)
            self.spawn("east")
            self.spawn("west")
            self.emit("response_item", type="function_call", name="wait_agent", call_id="w")
            self.post()
            session.update()
            await pilot.pause(0.4)
            self.assertIn("NATIVE", app.desk.render().plain)
            self.assertIn("体验", app.desk.render().plain)
            self.assertEqual(m.latest["joined"], 2)
            self.assertTrue(m.latest["waiting"])
            app.desk.choose("4")
            await pilot.press("enter")
            self.assertEqual(len(app.desk.filtered), 3)
            self.emit("response_item", type="function_call_output", call_id="w", output="private")
            self.emit(
                "response_item",
                type="message",
                role="assistant",
                phase="commentary",
                content=[dict(type="output_text", text="private")],
            )
            self.emit(
                "event_msg", type="task_complete", turn_id="current", last_agent_message="会议结束"
            )
            self.emit("event_msg", type="task_started", turn_id="next")
            self.emit(
                "event_msg", type="task_complete", turn_id="next", last_agent_message="private"
            )
            session.update()
            await pilot.pause(0.4)
            self.assertEqual(m.finish()["cached"], 3)
            self.assertTrue(m.result["final_ack"])
            self.assertNotIn("private", json.dumps(m.latest))
            self.assertEqual(app.desk.thread, "1")
            await pilot.press("r")
            self.assertEqual(len(app.desk.filtered), 6)
            await pilot.press("m")
            self.assertEqual(app.desk.summary["body"], "会议结束")

    def test_identity(self):
        with patch.dict(
            os.environ,
            dict(
                CODEX_THREAD_ID=self.root,
                CODEX_SESSION_ID=self.root,
                CODEX_HOME=str(self.db),
                CODEX_SQLITE_HOME=str(self.db),
                CODEX_BOARD_CHILD="",
            ),
        ):
            b = native.bind(self.channel, 2, "Topic: 离线阅读\nEast: 体验")
            self.assertEqual(b["turn"], "current")
            self.assertEqual(b["stage"], "1")
            os.environ["CODEX_SESSION_ID"] = str(uuid4())
            with self.assertRaises(ValueError):
                native.bind(self.channel, 2, "")
        with self.assertRaises(ValueError):
            native.NativeSession(**self.params, turn="foreign")
        with self.assertRaises(ValueError):
            native.NativeSession(**dict(self.params, channel="cbt-notreal"))
        self.post()
        with self.assertRaises(ValueError):
            self.session()

    def test_auto_route(self):
        with (
            patch.dict(
                os.environ,
                dict(
                    CODEX_THREAD_ID=self.root,
                    CODEX_SESSION_ID=self.root,
                    CODEX_HOME=str(self.db),
                    CODEX_SQLITE_HOME=str(self.db),
                    CODEX_BOARD_CHILD="",
                ),
            ),
            patch.object(native.shutil, "which", return_value="wt.exe"),
            patch.object(native.subprocess, "Popen") as launch,
        ):
            self.assertEqual(native.plan("auto", False, 2)["mode"], "isolated")
            self.assertEqual(native.plan("native", False, 2)["mode"], "blocked")
            self.assertEqual(native.plan("isolated", True, 2)["mode"], "isolated")
            self.assertEqual(native.plan("auto", True, 2)["mode"], "blocked")
            self.emit("event_msg", type="task_started", turn_id="next")
            self.assertEqual(native.plan("auto", True, 2)["thread_id"], "1")
            self.assertIsNone(native.plan("native", True, 2, new_topic=True)["thread_id"])
            self.assertFalse(native.plan("native", True, 2)["create_channel"])
            with closing(sqlite3.connect(self.board)) as c, c:
                c.execute("delete from channels")
            self.assertTrue(native.plan("auto", True, 2)["create_channel"])
            os.environ["CODEX_SESSION_ID"] = str(uuid4())
            self.assertEqual(native.plan("auto", True, 2)["mode"], "isolated")
            self.assertEqual(native.plan("native", True, 2)["mode"], "blocked")
            os.environ["CODEX_BOARD_CHILD"] = "1"
            self.assertEqual(native.plan("auto", False, 2)["mode"], "blocked")
            launch.assert_not_called()

    async def test_consecutive_turns(self):
        first = self.session()
        self.spawn("east")
        self.spawn("west")
        self.post()
        self.emit(
            "event_msg", type="task_complete", turn_id="current", last_agent_message="first topic"
        )
        self.emit("event_msg", type="task_started", turn_id="second")
        first.update()
        before = first.monitor.latest
        self.assertTrue(before["ok"])
        with self.assertRaises(ValueError):
            self.session()
        self.stage("second", 5, "更新频率")
        session = native.NativeSession(**dict(self.params, workers=3))
        self.assertEqual(session.reuse, ["east", "west"])
        self.members = session.members
        session.monitor.past = before["activity"]
        self.follow("east")
        self.follow("west")
        self.spawn("north")
        self.post(start=6)
        self.emit(
            "event_msg", type="task_complete", turn_id="second", last_agent_message="second topic"
        )
        session.update()
        current = session.monitor.latest
        self.assertEqual(current["joined"], 3)
        self.assertEqual([p["id"] for p in current["posts"]], ["1", "3", "4", "5", "6", "7", "8"])
        self.assertEqual([p["id"] for p in before["posts"]], ["1", "3", "4"])
        self.assertTrue(current["ok"])
        self.assertIn("first topic", str(current))
        self.assertEqual([x["kind"] for x in current["activity"]].count("followup"), 2)
        self.assertEqual(before["activity"][-1]["text"], "first topic")
        app = Board()
        async with app.run_test(size=(132, 38)) as pilot:
            app.show_snapshot(before)
            await pilot.press("r")
            self.assertIn("离线阅读", app.desk.render().plain.splitlines()[1])
            app.show_snapshot(dict(current, end=False, posts=current["posts"][:4]))
            self.assertEqual(app.desk.member, "root")
            self.assertEqual(len(app.desk.posts), 4)
            await pilot.press("end")
            await pilot.press("left")
            app.show_snapshot(current)
            self.assertEqual([p["body"] for p in app.desk.notes], ["first topic", "second topic"])
            self.assertEqual(len(app.desk.posts), 7)
            self.assertEqual(app.desk.selected, "1")
            self.assertIn("第 1 / 2 轮", app.desk.render().plain)
            self.assertIn("离线阅读", app.desk.render().plain.splitlines()[1])
            await pilot.press("right")
            self.assertIn("第 2 / 2 轮", app.desk.render().plain)
            self.assertIn("更新频率", app.desk.render().plain.splitlines()[2])
            self.assertIn("议题  /  ROUNDS", app.desk.render().plain)
            row = next(y for y, key in app.desk.shortcuts.items() if key == 0)
            await pilot.click(offset=(6, row))
            self.assertEqual(app.desk.round_index, 1)
            await pilot.press("end")
            self.assertEqual(len(app.desk.posts), 7)
            await pilot.press("1")
            self.assertEqual([p["who"] for p in app.desk.filtered], ["east", "east"])
            await pilot.press("3")
            self.assertEqual([p["who"] for p in app.desk.filtered], ["north"])
            await pilot.press("m")
            self.assertEqual(app.desk.summary["body"], "second topic")
            await pilot.press("left", "end")
            self.assertTrue(app.desk.follow)
            self.assertEqual(app.desk.summary["body"], "second topic")
            for i in range(3, 15):
                app.show_snapshot(dict(current, channel=str(i)))
            self.assertEqual(len(app.rounds), 12)
            app.show_round(-1)
            self.assertEqual(app.active_slot, 0)
            self.assertEqual(app.desk.round_index, 2)

    def test_separate_topic_in_same_channel(self):
        old = self.session()
        self.post()
        self.emit("event_msg", type="task_started", turn_id="other")
        self.stage("other", 5, "新的议题", thread="5")
        fresh = self.session()
        self.assertNotEqual(old.thread, fresh.thread)
        self.assertTrue(set(old.members.values()).isdisjoint(fresh.members.values()))
        fresh.update()
        self.assertEqual(fresh.reuse, [])
        self.assertEqual([p["id"] for p in fresh.monitor.latest["posts"]], ["5"])
        self.assertNotIn("离线阅读", str(fresh.monitor.latest))
        self.assertEqual(fresh.monitor.latest["topic"], "新的议题")
        self.emit("event_msg", type="task_started", turn_id="stale")
        self.stage("stale", 6, "不可续接旧主题", thread="1")
        with self.assertRaises(ValueError):
            self.session()

    def test_no_implicit_reuse_from_history(self):
        self.post()
        self.emit("event_msg", type="task_started", turn_id="next")
        self.stage("next", 5, "追问")
        current = self.session()
        current.update()
        self.assertEqual(current.reuse, ["east", "west"])
        self.assertEqual(current.monitor.latest["joined"], 0)
        self.assertEqual(current.monitor.latest["posts"][0]["text"], "离线阅读")
        self.assertNotIn("[cbt:", str(current.monitor.latest))
        with self.assertRaises(ValueError):
            native.NativeSession(**self.params, stage="1")

    def test_partial_and_aborted(self):
        s = self.session()
        with self.log.open("ab") as f:
            f.write(b'{"type":"event_msg",')
        s.update()
        with self.log.open("ab") as f:
            f.write(b'"payload":{"type":"turn_aborted"}}\n')
        with self.assertRaises(ValueError):
            s.update()
        with self.assertRaises(ValueError):
            self.session()

    def test_foreign_log(self):
        self.log.write_text(
            json.dumps(
                dict(type="session_meta", payload=dict(id=self.root, session_id=str(uuid4())))
            )
            + "\n"
        )
        self.emit("event_msg", type="task_started", turn_id="current")
        with self.assertRaises(ValueError):
            self.session()
