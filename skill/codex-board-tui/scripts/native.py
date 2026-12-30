"""Auto routing and native spectator. One persistent conversation, explicit turns and a read-only spectator."""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid5

from live import Monitor, brief_roles, read_posts
from signals import Tracker


def board_channel(root):
    return "cbt-" + uuid5(UUID(root), "discussion").hex[:12]


def stage_prefix(root, turn):
    return "[cbt:" + uuid5(UUID(root), turn).hex[:12] + "]"


def team(root, thread, workers):
    suffix = uuid5(UUID(root), thread).hex[:10]
    return {k: f"{k}_{suffix}" for k in ("east", "west", "north")[:workers]}


def stages(db, root, channel):
    """Only a root-authored marked opener can change the active discussion."""
    history = read_posts(db, root, 0, channel)
    active = []
    for post in history:
        if post["author"] != "/root":
            continue
        match = re.fullmatch(r"(\[cbt:[a-f0-9]{12}\])\s+([^\r\n]{1,120})", post["text"].strip())
        if not match:
            continue
        if post["thread"] == post["id"]:
            active = []
        elif not active or post["thread"] != active[0]["id"]:
            raise ValueError("Stage refers to a different discussion")
        active.append(dict(post, prefix=match[1], title=match[2].strip()))
    if history and not active:
        raise ValueError("No recognized root topic")
    return active, history


def connect(db, pattern):
    matches = list(db.glob(pattern))
    if len(matches) != 1:
        raise ValueError("Expected exactly one local " + pattern)
    return sqlite3.connect(matches[0].resolve().as_uri() + "?mode=ro", uri=True, timeout=0.15)


def root_log(home, db, root):
    with closing(connect(db, "state_*.sqlite")) as c:
        row = c.execute(
            "SELECT agent_path,rollout_path FROM threads WHERE id=?", (root,)
        ).fetchone()
    if not row or row[0] not in (None, "", "/root") or not row[1]:
        raise ValueError("No persistent root")
    log = Path(row[1]).resolve(strict=True)
    # The same physical Windows path can arrive with or without a long-path prefix.
    sessions = (home / "sessions").resolve(strict=True)
    if not log.name.endswith(root + ".jsonl") or not any(
        parent.samefile(sessions) for parent in log.parents[:4]
    ):
        raise ValueError("Untrusted session path")
    with log.open("rb") as f:
        meta = json.loads(f.readline())["payload"]
    if (
        meta.get("id") != root
        or meta.get("session_id") != root
        or meta.get("parent_thread_id")
        or meta.get("agent_path") not in (None, "/root")
    ):
        raise ValueError("Not this agent tree's root")
    return log


def active_turn(log):
    """Bound the backwards read. Never guess from timestamps or the latest file."""
    with log.open("rb") as f:
        start = max(0, f.seek(0, 2) - 8 * 1024 * 1024)
        f.seek(start)
        if start:
            f.readline()
        start = f.tell()
        data = f.read()
    complete = data[: data.rfind(b"\n") + 1]
    offset = start + len(complete)
    for line in reversed(complete.splitlines(keepends=True)):
        offset -= len(line)
        if (
            b"task_started" not in line
            and b"task_complete" not in line
            and b"turn_aborted" not in line
        ):
            continue
        e = json.loads(line)
        if e.get("type") != "event_msg":
            continue
        p = e["payload"]
        if p.get("type") in ("task_complete", "turn_aborted"):
            break
        if p.get("type") == "task_started" and p.get("turn_id"):
            return p["turn_id"], offset + len(line)
    raise ValueError("No active turn found")


class NativeSession:
    def __init__(self, home, db, root, channel, workers, roles, turn=None, stage=None):
        if str(UUID(root)) != root or not re.fullmatch(r"cbt-[a-z0-9-]{6,40}", channel):
            raise ValueError("Invalid root or channel")
        self.home, self.db, self.root = Path(home), Path(db), root
        self.log = root_log(self.home, self.db, root)
        self.turn, self.offset = active_turn(self.log)
        if turn is not None and self.turn != turn:
            raise ValueError("Host turn changed")
        if channel != board_channel(root):
            raise ValueError("Foreign discussion channel")
        rounds, posts = stages(self.db, root, channel)
        if not rounds or rounds[-1]["prefix"] != stage_prefix(root, self.turn):
            raise ValueError("Missing Root post for current turn")
        current = rounds[-1]
        if (stage is not None and current["id"] != stage) or posts[-1]["id"] != current["id"]:
            raise ValueError("Stage changed or delegates already posted")
        self.stage = current["id"]
        self.thread = rounds[0]["id"]
        self.members = team(root, self.thread, workers)
        all_members = team(root, self.thread, 3)
        self.aliases = {v: k for k, v in self.members.items()}
        self.monitor = Monitor(workers, channel, rounds[0]["title"])
        self.monitor.aliases = {"/root/" + v: k for k, v in all_members.items()}
        self.monitor.stages = {r["id"]: r["title"] for r in rounds}
        self.monitor.thread = self.thread
        self.monitor.tracker = Tracker(
            self.home, self.db, root, {"/root/" + v: k for k, v in self.members.items()}, self.turn
        )
        previous = {r["author"] for r in posts if r["thread"] == self.thread}
        self.reuse = [k for k, v in self.members.items() if "/root/" + v in previous]
        self.monitor.activity.roles = roles
        self.joined = set()
        self.pending = {}
        self.summary = ""
        self.finished = False
        self.monitor.activity.names.update({n: k.capitalize() for n, k in self.aliases.items()})
        self.observe({"type": "thread.started"})

    def observe(self, event):
        self.monitor.activity.observe_event(event, self.root)

    def action(self, tool, targets=(), started=False):
        self.observe(
            dict(
                type="item.started" if started else "item.completed",
                item=dict(tool=tool, receiver_thread_ids=targets),
            )
        )

    def consume(self, event):
        p = event.get("payload") or {}
        kind = p.get("type")
        if event.get("type") == "event_msg":
            if kind in ("task_started", "turn_aborted"):
                raise ValueError("Host stopped or changed turn")
            if kind == "task_complete":
                if p.get("turn_id") != self.turn:
                    raise ValueError("Mismatched final turn")
                final = self.summary or p.get("last_agent_message")
                if isinstance(final, str) and final.strip() and self.joined:
                    self.observe(
                        dict(
                            type="item.completed",
                            item=dict(type="agent_message", phase="final_answer", text=final),
                        )
                    )
                self.finished = True
            return
        if event.get("type") != "response_item":
            return
        if kind == "message" and p.get("role") == "assistant" and p.get("phase") == "final_answer":
            self.summary = "\n".join(
                x["text"]
                for x in p.get("content", [])
                if x.get("type") == "output_text" and isinstance(x.get("text"), str)
            )
        call = p.get("call_id")
        if not call:
            return
        if kind == "function_call":
            tool = p.get("name")
            if tool == "wait_agent" and self.joined:
                self.action(tool, started=True)
                self.pending[call] = (tool, "")
            elif tool in ("spawn_agent", "followup_task"):
                try:
                    args = json.loads(p["arguments"])
                except (KeyError, ValueError, TypeError):
                    return
                name = args.get("task_name") if tool == "spawn_agent" else args.get("target")
                if isinstance(name, str):
                    name = name.removeprefix("/root/")
                    if name in self.aliases:
                        self.pending[call] = (tool, name)
        if kind == "function_call_output" and call in self.pending:
            tool, name = self.pending.pop(call)
            if tool == "wait_agent":
                self.action(tool)
            elif tool == "spawn_agent":
                try:
                    result = json.loads(p["output"])
                except (ValueError, TypeError, KeyError):
                    return
                if (
                    isinstance(result, dict)
                    and result.get("task_name") in (name, "/root/" + name)
                    and name not in self.joined
                ):
                    self.joined.add(name)
                    self.monitor.activity.names[name] = self.aliases[name].capitalize()
                    self.action(tool, [name])
            elif tool == "followup_task" and not str(p.get("output", "")).lower().startswith(
                ("error", "failed")
            ):
                self.joined.add(name)
                self.action(tool, [name])

    def update(self):
        with self.log.open("rb") as f:
            if f.seek(0, 2) < self.offset:
                raise ValueError("Session truncated")
            f.seek(self.offset)
            while not self.finished:
                line = f.readline()
                if not line.endswith(b"\n"):
                    break
                self.offset = f.tell()
                self.consume(json.loads(line))
        self.monitor.poll(
            self.db,
            self.root,
            len(self.joined),
            end=self.finished,
            success=not self.finished
            or (
                len(self.joined) == len(self.aliases)
                and self.monitor.activity.items[-1][0] == "summary"
            ),
        )

    def watch(self, timeout=1200):
        deadline = time.monotonic() + timeout
        try:
            while not self.monitor.done.is_set() and time.monotonic() < deadline:
                self.update()
                if self.finished:
                    return self.monitor.finish()
                self.monitor.done.wait(0.32)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        self.monitor.poll(self.db, self.root, len(self.joined), end=True, success=False)
        return self.monitor.finish()


def host():
    root = os.environ.get("CODEX_THREAD_ID", "")
    if (
        not root
        or os.environ.get("CODEX_SESSION_ID", root) != root
        or os.environ.get("CODEX_BOARD_CHILD")
    ):
        raise ValueError("Run inside a native root session")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    if not os.environ.get("CODEX_SQLITE_HOME"):
        candidates = []
        for p in (home, home / "sqlite"):
            if not list(p.glob("agent_message_board_*.sqlite")):
                continue
            try:
                root_log(home, p, root)
            except (ValueError, OSError, sqlite3.Error):
                continue
            candidates.append(p)
        if len(candidates) != 1:
            raise ValueError("Cannot uniquely identify the board store")
        db = candidates[0]
    else:
        db = Path(os.environ["CODEX_SQLITE_HOME"]).resolve()
    return home, db, root


def plan(mode, tools, workers, new_topic=False):
    if os.environ.get("CODEX_BOARD_CHILD"):
        return dict(mode="blocked", reason="recursive request")
    if mode == "isolated":
        return dict(mode="isolated", reason="requested")
    fallback = "isolated" if mode == "auto" else "blocked"
    if not tools:
        return dict(mode=fallback, reason="native tools unavailable")
    try:
        home, db, root = host()
        turn, _ = active_turn(root_log(home, db, root))
        if not shutil.which("wt.exe"):
            return dict(mode=fallback, reason="Windows Terminal unavailable")
        channel = board_channel(root)
        with closing(connect(db, "agent_message_board_*.sqlite")) as c:
            exists = bool(
                c.execute(
                    "SELECT 1 FROM channels WHERE board=? AND name=?", (root, channel)
                ).fetchone()
            )
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError):
        return dict(mode=fallback, reason="local board or active root unavailable")
    prefix = stage_prefix(root, turn)
    try:
        rounds, posts = stages(db, root, channel) if exists else ([], [])
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError, AttributeError):
        return dict(mode="blocked", reason="cannot verify existing discussion")
    if any(p["author"] == "/root" and p["text"].startswith(prefix) for p in posts):
        return dict(mode="blocked", reason="already posted this turn")
    thread = rounds[0]["id"] if rounds and not new_topic else None
    return dict(
        mode="native", channel=channel, create_channel=not exists, thread_id=thread, prefix=prefix
    )


def bind(channel, workers, brief):
    home, db, root = host()
    roles = brief_roles(brief)
    session = NativeSession(home, db, root, channel, workers, roles)
    return dict(
        home=str(home),
        db=str(db),
        root=root,
        channel=channel,
        workers=workers,
        roles=roles,
        turn=session.turn,
        stage=session.stage,
    )


def inbox(root):
    return uuid5(UUID(root), "codex-board-tui/native/v4").hex


def terminal(token):
    import link_pipe as pipe
    from viewer import Board

    os.environ.pop("NO_COLOR", None)
    os.environ.update(TERM="xterm-256color", COLORTERM="truecolor")
    first = pipe.connect(token)
    request = pipe.receive(first, 32768)
    binding = request["binding"]
    initial = NativeSession(**binding)
    identity = {k: binding[k] for k in ("home", "db", "root")}
    _, listener = pipe.create(inbox(initial.root))
    viewer = Board(initial.monitor.start(False))

    def watch(handle, session, wait, number):
        deadline = time.monotonic() + 8
        while session.monitor.result["state"] == "connecting" and time.monotonic() < deadline:
            time.sleep(0.05)
        if session.monitor.result["state"] != "connected":
            raise RuntimeError("Viewer not connected")
        session.update()
        viewer.call_from_thread(viewer.check_mail)
        pipe.send(
            handle,
            dict(
                ready=True,
                reused=number > 1,
                round=number,
                mode="native",
                channel=session.monitor.channel,
                thread_id=session.thread,
                stage_id=session.stage,
                members=session.members,
                previous_members=session.reuse,
            ),
        )
        result = session.watch()
        viewer.call_from_thread(viewer.check_mail)
        if wait:
            # The user may be reading an earlier round.
            latest = viewer.rounds[-1][0]
            actions = latest["activity"][latest["past_count"] :]
            pipe.send(
                handle,
                dict(
                    result,
                    displayed=len(latest["posts"]),
                    native=latest["native"],
                    summary=any(a["kind"] == "summary" for a in actions),
                    assignments=[a["target"] for a in actions if a["kind"] == "assign"],
                ),
            )

    def serve():
        try:
            watch(first, initial, request["wait"], 1)
        finally:
            first.Close()
        number = 1
        last = initial.turn
        while True:
            pipe.accept(listener)
            try:
                # A reattachment may select only a fresh turn of the original local root.
                msg = pipe.receive(listener, 32768)
                if msg["turn"] == last or msg["workers"] not in (2, 3):
                    raise ValueError("Duplicate or invalid round")
                session = NativeSession(
                    **identity,
                    **{k: msg[k] for k in ("channel", "workers", "roles", "turn", "stage")},
                )
                if viewer.rounds:
                    previous = viewer.rounds[-1][0]
                    if previous.get("thread_id") == session.thread:
                        session.monitor.past = previous["activity"]
                        session.monitor.prior_usage = previous.get("usage_history", []) + [
                            dict(
                                stage=previous["stage_id"],
                                expected=previous["expected"],
                                usage=previous.get("metrics", {}).get("usage", {}),
                            )
                        ]
                        session.monitor.activity.roles = {
                            **previous.get("roles", {}),
                            **session.monitor.activity.roles,
                        }
                last = session.turn
                number += 1
                viewer.call_from_thread(viewer.reconnect, session.monitor.start(False))
                watch(listener, session, msg["wait"], number)
                if msg["wait"]:
                    pipe.wf.FlushFileBuffers(listener)
            except (
                pipe.pywintypes.error,
                OSError,
                RuntimeError,
                ValueError,
                TypeError,
                KeyError,
                EOFError,
                sqlite3.Error,
            ):
                # Reject stale clients without losing previously cached meetings.
                pass
            finally:
                pipe.wp.DisconnectNamedPipe(listener)

    threading.Thread(target=serve, daemon=True).start()
    viewer.run()


def attach(binding, wait=False):
    import link_pipe as pipe

    try:
        handle = pipe.connect(inbox(binding["root"]))
    except pipe.pywintypes.error as exc:
        if exc.winerror != 2:
            raise RuntimeError("Existing viewer unavailable") from exc
    else:
        result = {}

        def reuse():
            try:
                msg = {k: binding[k] for k in ("channel", "workers", "roles", "turn", "stage")}
                pipe.send(handle, dict(msg, wait=wait))
                result.update(pipe.receive(handle, 1024))
                if wait:
                    result.update(pipe.receive(handle, 32768))
            except (pipe.pywintypes.error, OSError, ValueError, EOFError):
                result["error"] = "Viewer disconnected"
            finally:
                handle.Close()

        worker = threading.Thread(target=reuse, daemon=True)
        worker.start()
        worker.join(1220 if wait else 15)
        if not result.get("ready") or worker.is_alive():
            raise RuntimeError("Existing viewer could not accept this round")
        return result

    wt = shutil.which("wt.exe")
    if not wt:
        raise ValueError("Windows Terminal unavailable")
    token, handle = pipe.create()
    ready = threading.Event()
    result = {}

    def serve():
        try:
            pipe.accept(handle)
            pipe.send(handle, dict(binding=binding, wait=wait))
            result.update(pipe.receive(handle, 1024))
            ready.set()
            if wait:
                result.update(pipe.receive(handle, 32768))
        except Exception as exc:
            result["error"] = type(exc).__name__
        finally:
            handle.Close()
            ready.set()

    script = Path(__file__).resolve()
    try:
        subprocess.Popen(
            [
                wt,
                "-w",
                "new",
                "--size",
                "132,38",
                "new-tab",
                "--title",
                "Codex Board TUI · Native",
                "--suppressApplicationTitle",
                "-d",
                str(script.parent),
                str(pipe.PYTHON),
                "-E",
                "-s",
                "-X",
                "utf8",
                "-B",
                str(script),
                "--viewer",
                token,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        handle.Close()
        raise
    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    if not ready.wait(15) or not result.get("ready"):
        raise RuntimeError("Native viewer failed to attach")
    if wait:
        worker.join(1220)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", choices=("auto", "native", "isolated"))
    parser.add_argument(
        "--new-topic", action="store_true", help="Start a separate thread on explicit request"
    )
    parser.add_argument("--tools", choices=("present", "absent"))
    mode.add_argument("--attach", metavar="CHANNEL")
    mode.add_argument("--viewer", help=argparse.SUPPRESS)
    parser.add_argument("--workers", type=int, choices=(2, 3), default=2)
    parser.add_argument(
        "--wait", action="store_true", help="External observer only. Wait for a final receipt."
    )
    args = parser.parse_args()
    if args.plan:
        if args.plan != "isolated" and not args.tools:
            parser.error("Report board tool availability with --tools present or absent")
        print(json.dumps(plan(args.plan, args.tools == "present", args.workers, args.new_topic)))
        return
    if args.viewer:
        terminal(args.viewer)
        return
    brief = "" if sys.stdin.isatty() else sys.stdin.buffer.read(4096).decode("utf-8-sig")
    result = attach(bind(args.attach, args.workers, brief), args.wait)
    print(json.dumps(result))
    if args.wait and result.get("state") != "complete":
        sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, sqlite3.Error, KeyError) as exc:
        print(
            json.dumps(
                {
                    "mode": "native",
                    "ready": False,
                    "error": type(exc).__name__,
                    "reason": str(exc)
                    if isinstance(exc, (ValueError, RuntimeError))
                    else "Check the local root, channel and viewer.",
                }
            )
        )
        sys.exit(1)
