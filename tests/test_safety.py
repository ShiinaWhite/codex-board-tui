"""Local receipts, explicit invocation and installation ownership."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "skill/codex-board-tui/scripts"))
sys.path.insert(0, str(root / "tools"))
import board
import manage


class Safety(unittest.TestCase):
    def test_unmanaged_directory_and_edited_files(self):
        with tempfile.TemporaryDirectory() as td:
            target = manage.location(Path(td))
            target.mkdir(parents=True)
            with self.assertRaises(ValueError):
                manage.install(target)
            (target / "scripts").mkdir()
            (target / "scripts/board.py").write_text("example", encoding="utf8")
            (target / "SKILL.md").write_text("example", encoding="utf8")
            marker = {"skill": manage.NAME, "files": manage.inventory(target)}
            (target / manage.MARKER).write_text(json.dumps(marker), encoding="utf8")
            manage.verify(target)
            extra = target / "personal.txt"
            extra.write_text("keep", encoding="utf8")
            with patch.object(sys, "argv", ["manage.py", "uninstall", "--home", td]):
                with self.assertRaises(ValueError):
                    manage.main()
            self.assertTrue(extra.exists())
            extra.unlink()
            (target / "SKILL.md").write_text("edited", encoding="utf8")
            with self.assertRaises(ValueError):
                manage.verify(target)

    def test_rollback_on_install_error(self):
        with tempfile.TemporaryDirectory() as td:
            target = manage.location(Path(td))
            adjacent = target.parent / "another-skill"
            adjacent.mkdir(parents=True)
            with (
                patch.object(manage.shutil, "which", return_value="mock.exe"),
                patch.object(manage.venv.EnvBuilder, "create", side_effect=OSError("offline")),
            ):
                with self.assertRaises(OSError):
                    manage.install(target)
            self.assertFalse(target.exists())
            self.assertTrue(adjacent.is_dir())

    def test_recursive_run_is_blocked(self):
        with (
            patch.dict(os.environ, {"CODEX_BOARD_CHILD": "1"}),
            patch.object(board, "find_cli") as cli,
        ):
            with self.assertRaises(ValueError):
                board.run(SimpleNamespace(explicit=True), "task")
            cli.assert_not_called()

    def test_communication_grades_and_log_scope(self):
        with tempfile.TemporaryDirectory() as td, patch.object(board, "HOME", Path(td)):
            db = Path(td)
            log = db / "sessions"
            log.mkdir()

            def receipt(author, mid):
                return (
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "agent_message",
                                "content": f"CHANNEL_POST /root/{author} {mid}",
                            },
                        }
                    )
                    + "\n"
                )

            with closing(sqlite3.connect(db / "state_5.sqlite")) as c, c:
                c.execute("create table threads(id text,agent_path text,rollout_path text)")
                for name in ("east", "west"):
                    c.execute(
                        "insert into threads values(?,?,?)",
                        (name, "/root/" + name, str(log / (name + ".jsonl"))),
                    )
                    (log / (name + ".jsonl")).touch()

            def grade():
                return board.inspect_board(db, "active", {"east", "west"}, 2)[0]

            with closing(sqlite3.connect(db / "agent_message_board_1.sqlite")) as c, c:
                c.execute("create table posts(board text,seq int,payload text)")
                c.execute("insert into posts values('unrelated',0,'unreadable')")
                c.commit()
                self.assertEqual(grade(), "unverified")
                for i, name in enumerate(("east", "west")):
                    data = {"metadata": {"message_id": "mid-" + name, "author": "/root/" + name}}
                    c.execute("insert into posts values('active',?,?)", (i, json.dumps(data)))
            (log / "east.jsonl").write_text(receipt("west", "mid-west"), encoding="utf8")
            self.assertEqual(grade(), "partial")
            (log / "west.jsonl").write_text(receipt("east", "mid-east"), encoding="utf8")
            self.assertEqual(grade(), "verified")
            (db / "west.jsonl").write_text(receipt("east", "mid-east"), encoding="utf8")
            with closing(sqlite3.connect(db / "state_5.sqlite")) as c, c:
                c.execute(
                    "update threads set rollout_path=? where id='west'", (str(db / "west.jsonl"),)
                )
            self.assertEqual(grade(), "partial")


if __name__ == "__main__":
    unittest.main()
