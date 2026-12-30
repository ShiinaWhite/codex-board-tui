"""Synthetic viewer interactions and trusted, incremental usage events."""

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from rich.cells import cell_len

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill/codex-board-tui/scripts"))
import reading
import signals
from viewer import Board


def packet():
    roles = ("root", "east", "west", "north")
    posts = []
    for i in range(12):
        who = roles[i % 4]
        body = (
            "阅读体验"
            if i % 4 == 0
            else ("[reply:post2] " if i == 2 else "")
            + ("第一个建议" if i == 1 else "阅读笔记，保留光标和注释。" * 3)
        )
        posts.append(
            dict(
                id=f"post{i + 1}",
                text=body,
                thread="post1",
                channel="cbt-demo",
                author="/root" if who == "root" else "/root/" + who,
                stamp=f"2025-01-01T00:00:{i:02}Z",
            )
        )
    return dict(
        native=True,
        end=False,
        ok=True,
        root=True,
        expected=3,
        joined=3,
        channel="cbt-demo",
        thread_id="post1",
        stages={"post1": "阅读体验", "post5": "笔记", "post9": "批注"},
        stage_id="post9",
        posts=posts,
        roles={"East": "交互"},
        metrics=dict(
            phases={"east": "running", "north": "finished"},
            returning=["east"],
            usage={"root": [90, 200, 5], "east": [10, 30, 8]},
            limits=[[10080, 2.0]],
        ),
        activity=[
            dict(
                kind="summary",
                stamp="2025-01-01T00:00:04Z",
                text="第一轮决定",
                target="",
                stage_id="post1",
            )
        ],
    )


class Interaction(unittest.IsolatedAsyncioTestCase):
    async def test_review_round_usage_and_caps_lock(self):
        app = Board()
        async with app.run_test(size=(132, 25)) as pilot:
            snapshot = packet()
            snapshot["usage_history"] = [
                dict(stage="post1", expected=2, usage={"root": [1, 1000, 2]})
            ]
            app.show_snapshot(snapshot)
            await pilot.press("home", "U")
            shown = app.desk.render().plain
            self.assertIn("第 1 轮 · 成员用量", shown)
            self.assertIn("1,003", shown)
            self.assertNotIn("North", shown)
            self.assertIn("1,346", shown)
            await pilot.press("right")
            self.assertIn("第 2 轮 · 成员用量", app.desk.render().plain)
            self.assertRegex(app.desk.render().plain, r"Root +— +— +— +—")
            await pilot.press("escape", "end", "U")
            self.assertIn("第 3 轮 · 成员用量", app.desk.render().plain)

    def test_reject_unrelated_member(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            sessions = home / "sessions"
            sessions.mkdir()
            root, foreign, other, valid = (str(uuid4()) for _ in range(4))
            with sqlite3.connect(home / "state_0.sqlite") as db:
                db.execute("CREATE TABLE threads(id TEXT, rollout_path TEXT, agent_path TEXT)")
                for ident, path, parent in [
                    (root, None, None),
                    (valid, "/root/east", root),
                    (foreign, "/root/east", other),
                    (other, "/root/west", foreign),
                ]:
                    log = sessions / (ident + ".jsonl")
                    meta = dict(id=ident, session_id=root, parent_thread_id=parent, agent_path=path)
                    log.write_text(json.dumps(dict(type="session_meta", payload=meta)) + "\n")
                    db.execute("INSERT INTO threads VALUES(?,?,?)", (ident, str(log), path))
            db.close()
            tracker = signals.Tracker(
                home, home, root, {"/root/east": "east", "/root/west": "west"}
            )
            tracker.discover()
            self.assertEqual(set(tracker.tails), {"root", "east"})
            self.assertEqual(tracker.tails["east"].path.stem, valid)

    async def test_jumps_and_panels(self):
        app = Board()
        async with app.run_test(size=(160, 25)) as pilot:
            d = app.desk
            app.show_snapshot(packet())
            await pilot.press("home")
            self.assertEqual(d.round_index, 1)
            self.assertIn("第一个建议", d.render().plain)
            await pilot.press("end", "slash", "number_sign", "3", "enter")
            self.assertEqual(d.selected, "post3")
            self.assertEqual(d.rows[d.top_line][:2], ("post3", -1))
            await pilot.press("enter")
            self.assertEqual(d.selected, "post2")
            await pilot.press("escape")
            self.assertEqual(d.selected, "post3")
            with patch("reading.copy_text") as copy:
                await pilot.press("y")
                copy.assert_called_once()
                await pilot.press("n", "a")
                self.assertIn("第一轮决定", copy.call_args.args[0])
            await pilot.press("escape", "u")
            self.assertIn("7 天窗口", d.render().plain)
            await pilot.press("escape", "t", "d", "right")
            self.assertIn("原成员已唤回", d.render().plain)
            await pilot.press("escape", "b")
            self.assertEqual(d.left, 0)
            with patch("reading.export_view", return_value=Path("topic.md")) as save:
                await pilot.press("x", "escape")
                save.assert_not_called()
                await pilot.press("x", "enter")
                self.assertIn("第 3 轮", save.call_args.args[0])
            for width in [38, 80, 104, 132, 160]:
                await pilot.resize_terminal(width, 26)
                for key in ("u", "d", "n", "/", "?"):
                    d.handle(key)
                    lines = d.render().plain.splitlines()
                    self.assertEqual([cell_len(line) for line in lines], [width] * 26)
                    d.handle("escape")

    async def test_literal_search(self):
        app = Board()
        async with app.run_test(size=(100, 25)) as pilot:
            app.show_snapshot(packet())
            await pilot.press("slash", "q", "backspace", "e", "a", "s", "t")
            self.assertEqual(app.desk.query, "east")
            self.assertEqual(len(app.desk.results()), 3)
            await pilot.press("enter")
            self.assertEqual(app.desk.selected, "post2")

    def test_untrusted_markup_and_ambiguous_reply(self):
        for body in ("[reply:po] text", "[reply:other] text", "[reply:unknown] text"):
            item = dict(body=body, thread="one")
            reading.resolve(item, {"post": {"thread": "one"}, "other": {"thread": "two"}})
            self.assertNotIn("quote", item)
        with tempfile.TemporaryDirectory() as t:
            value = reading.markdown(
                "主帖",
                [
                    dict(
                        no="#01",
                        who="east",
                        clock="00:00",
                        body="![data](https://example.org)\n# heading",
                    )
                ],
            )
            self.assertIn("\n    ![", value)
            self.assertEqual(reading.export_view(value, Path(t)).read_text(encoding="utf8"), value)

    def test_tail(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "events"

            def line(kind, second, **fields):
                return (
                    json.dumps(
                        dict(
                            type="event_msg",
                            timestamp=f"2025-01-01T00:00:0{second}Z",
                            payload=dict(type=kind, **fields),
                        )
                    )
                    + "\n"
                )

            def usage(n):
                return dict(
                    total_token_usage=dict(
                        input_tokens=n, cached_input_tokens=n // 2, output_tokens=3
                    )
                )

            p.write_text(
                line("token_count", 1, info=usage(100))
                + line("task_started", 2, turn_id="active")
                + line("token_count", 3, info=usage(150))
                + line("task_complete", 4).strip()
            )
            t = signals.Tail(p)
            t.scan("active", root=True)
            self.assertEqual(t.current, (25, 25, 0))
            self.assertEqual(t.phase, "running")
            with p.open("a") as f:
                f.write("\n")
            t.scan("active", root=True)
            self.assertEqual(t.phase, "finished")
            self.assertEqual(t.current, (25, 25, 0))
            self.assertEqual(signals.Tracker(Path(td), Path(td), str(uuid4()), {}).poll(), {})
