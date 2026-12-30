"""Optional observer. All model work and terminal I/O have separate lifetimes."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from signals import Tracker


def read_posts(db, root, after, channel=None):
    paths = list(db.glob("agent_message_board_*.sqlite"))
    if len(paths) != 1 or not root:
        raise FileNotFoundError("board not ready")
    with closing(sqlite3.connect(paths[0].as_uri() + "?mode=ro", uri=True, timeout=0.08)) as c:
        sql = "SELECT seq,payload FROM posts WHERE board=? AND seq>?"
        params = [root, after]
        if channel is not None:
            sql += " AND channel=?"
            params.append(channel)
        rows = c.execute(sql + " ORDER BY seq", params).fetchall()
    posts = []
    for seq, payload in rows:
        item = json.loads(payload)
        m = item["metadata"]
        if channel is not None and m["channel_name"] != channel:
            raise ValueError("channel mismatch")
        posts.append(
            dict(
                seq=seq,
                id=m["message_id"],
                thread=m.get("thread_id") or m["message_id"],
                channel=m["channel_name"],
                author=m["author"],
                stamp=m["created_at"],
                text=item["text"],
            )
        )
    return posts


def member_names(db, ids):
    """Resolve only children spawned in this run. Never infer roles from spawn order."""
    names = {}
    paths = list(db.glob("state_*.sqlite"))
    if len(paths) != 1:
        return names
    with closing(sqlite3.connect(paths[0].as_uri() + "?mode=ro", uri=True, timeout=0.05)) as c:
        for child in ids:
            row = c.execute("SELECT agent_path FROM threads WHERE id=?", (child,)).fetchone()
            if row and row[0] in ("/root/east", "/root/west", "/root/north"):
                names[child] = row[0].split("/")[-1].capitalize()
    return names


def brief_topic(brief):
    """Only the explicit heading is public. Never infer it from evidence or the prompt."""
    line = brief.strip().partition("\n")[0].strip()
    match = re.fullmatch(r"(?:topic|主题|议题)\s*[:：]\s*(.+)", line, re.I)
    return " ".join(match[1].split())[:80] if match else ""


def brief_roles(brief):
    """Extract only explicit, short, named role clauses. Skip ambiguous assignments."""
    roles = {}
    for clause in re.split(r"[\n，,。；;]", brief):
        match = re.fullmatch(
            r"(east|west|north)\s*(?:[:：]\s*|(?=负责|评估|评审|检查))(.{1,80})",
            clause.strip(),
            re.I,
        )
        if match:
            name = match[1].capitalize()
            roles[name] = match[2].strip() if name not in roles else ""
    return roles


class RootActivity:
    """Allowlisted coordinator events. No tool dumps, reasoning or child transcripts."""

    def __init__(self):
        self.items = []
        self.names = {}
        self.roles = {}
        self.waiting = False
        self.cursor = 0

    def observe(self, events, root):
        # One reader appends complete JSON events. Only the polling thread builds snapshots.
        for event in events[self.cursor :]:
            self.cursor += 1
            self.observe_event(event, root)

    def observe_event(self, event, root):
        kind = event.get("type")
        item = event.get("item") or {}
        tool = item.get("tool")
        if item.get("sender_thread_id") not in (None, root):
            return
        stamp = datetime.now(UTC).isoformat()
        if kind == "thread.started":
            self.items.append(("open", stamp, (), ""))
        elif tool in ("wait", "wait_agent") and kind in ("item.started", "item.completed"):
            self.waiting = kind == "item.started"
            if self.waiting and (not self.items or self.items[-1][0] != "wait"):
                self.items.append(("wait", stamp, (), ""))
        elif kind == "item.completed":
            if tool in ("spawn_agent", "followup_task"):
                if item.get("status") in ("failed", "error"):
                    return
                targets = tuple(item.get("receiver_thread_ids") or ())
                action = "assign" if tool == "spawn_agent" else "followup"
                # Show only a short preview of the task, never a private follow-up.
                prompt = item.get("prompt") if action == "assign" else None
                preview = " ".join(prompt.split()) if isinstance(prompt, str) else ""
                if len(preview) > 116:
                    preview = preview[:115] + "…"
                self.items.append((action, stamp, targets, preview))
            elif item.get("type") == "agent_message" and item.get("phase") == "final_answer":
                if isinstance(item.get("text"), str) and item["text"].strip():
                    self.items.append(("summary", stamp, (), item["text"]))

    def snapshot(self, db):
        missing = {t for _, _, targets, _ in self.items for t in targets if t not in self.names}
        if missing:
            try:
                self.names.update(member_names(db, missing))
            except (sqlite3.Error, OSError):
                pass
        actions = []
        for kind, stamp, targets, text in self.items:
            target = " · ".join(self.names.get(t, "成员") for t in targets)
            if kind == "assign" and not text and self.roles.get(target):
                text = "简报 · " + self.roles[target]
            actions.append(dict(kind=kind, stamp=stamp, target=target, text=text))
        return actions


class Monitor:
    """At most one pending immutable snapshot. A slow client skips frames, never posts."""

    def __init__(self, expected, channel=None, topic=""):
        self.expected = expected
        self.channel = channel
        self.topic = topic
        self.thread = None
        self.stages = {}
        self.tracker = None
        self.prior_usage = []
        self.past = []
        self.aliases = {}
        self.latest = None
        self.ready = threading.Event()
        self.done = threading.Event()
        self.result = dict(state="connecting", live_counts=[])
        self.cache = {}
        self.cursor = 0
        self.activity = RootActivity()

    def start(self, open_window=True):
        import link_pipe as pipe

        self.pipe = pipe
        token, handle = pipe.create()
        try:
            if open_window:
                wt = shutil.which("wt.exe")
                if not wt:
                    raise FileNotFoundError("Windows Terminal")
                ui = Path(__file__).resolve().with_name("viewer.py")
                subprocess.Popen(
                    [
                        wt,
                        "-w",
                        "new",
                        "--size",
                        "132,38",
                        "new-tab",
                        "--title",
                        "Codex Board TUI",
                        "--suppressApplicationTitle",
                        "-d",
                        str(ui.parent),
                        str(pipe.PYTHON),
                        "-E",
                        "-s",
                        "-X",
                        "utf8",
                        "-B",
                        str(ui),
                        token,
                    ],
                    cwd=ui.parent,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            threading.Thread(target=self._serve, args=(handle,), daemon=True).start()
        except Exception:
            handle.Close()
            raise
        return token

    def _serve(self, handle):
        pipe = self.pipe
        try:
            pipe.accept(handle)
            if pipe.receive(handle, 128) != {"hello": 1}:
                raise ValueError("handshake")
            self.result["state"] = "connected"
            while True:
                self.ready.wait()
                self.ready.clear()
                packet = self.latest
                pipe.send(handle, packet)
                if pipe.receive(handle, 256) != {"cached": pipe.receipt(packet)}:
                    raise ValueError("bad receipt")
                n = len(packet["posts"])
                if packet["end"]:
                    self.result.update(
                        state="complete" if packet["ok"] else "unconfirmed",
                        cached=n,
                        final_ack=True,
                        root_actions=[a["kind"] for a in packet["activity"]],
                    )
                    break
                counts = self.result["live_counts"]
                if not counts or counts[-1] != n:
                    counts.append(n)
        except Exception as err:
            self.result.update(state="disconnected", error=type(err).__name__)
        finally:
            handle.Close()
            self.done.set()

    def poll(self, db, root, children, end=False, success=True):
        if self.done.is_set():
            return
        ok = False
        if root:
            try:
                rows = read_posts(db, root, 0 if end else self.cursor, self.channel)
                if self.thread:
                    rows = [p for p in rows if p["thread"] == self.thread]
                    for p in rows:
                        if p["id"] in self.stages:
                            p["text"] = self.stages[p["id"]]
                updated = {} if end else self.cache.copy()
                for row in rows:
                    updated[row["id"]] = row
                self.cache = updated
                if rows:
                    self.cursor = rows[-1]["seq"]
                ok = success
            except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        metrics = self.tracker.poll(end) if self.tracker else {}
        snapshot = dict(
            metrics=metrics,
            usage_history=self.prior_usage,
            roles=self.activity.roles.copy(),
            posts=list(self.cache.values()),
            native=self.channel is not None,
            channel=self.channel,
            topic=self.topic,
            thread_id=self.thread,
            stages=self.stages,
            stage_id=next(reversed(self.stages), None),
            past_count=len(self.past),
            aliases=self.aliases,
            expected=self.expected,
            joined=children,
            root=bool(root),
            activity=self.past
            + [
                dict(a, stage_id=next(reversed(self.stages), None))
                for a in self.activity.snapshot(db)
            ],
            waiting=self.activity.waiting and not end,
            end=end,
            ok=ok,
        )
        if snapshot != self.latest:
            self.latest = snapshot
            self.ready.set()

    def finish(self):
        if not self.done.wait(3):
            return dict(self.result, state="unconfirmed", final_ack=False)
        return self.result


def execute(cmd, folder, env, prompt, db, workers, records, view=True, timeout=1200, brief=""):
    monitor = None
    report = {"state": "disabled"}
    if view:
        try:
            monitor = Monitor(workers, topic=brief_topic(brief))
            monitor.activity.roles = brief_roles(brief)
            monitor.start()
        except Exception as err:
            monitor = None
            report = dict(state="unavailable", error=type(err).__name__)

    events = []
    root = None
    children = set()
    received = threading.Event()

    def drain(proc):
        nonlocal root
        with proc.stdout:
            for event in records(proc.stdout):
                events.append(event)
                item = event.get("item") or {}
                if event.get("type") == "thread.started":
                    root = event.get("thread_id")
                if event.get("type") == "item.completed" and item.get("tool") == "spawn_agent":
                    children.update(item.get("receiver_thread_ids") or [])
                received.set()

    def feed(proc):
        try:
            with proc.stdin:
                proc.stdin.write(prompt.encode("utf8"))
        except OSError:
            pass

    success = False
    try:
        with subprocess.Popen(
            cmd,
            cwd=folder,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            reader = threading.Thread(target=drain, args=(proc,), daemon=True)
            reader.start()
            threading.Thread(target=feed, args=(proc,), daemon=True).start()
            deadline = time.monotonic() + timeout
            try:
                while proc.poll() is None:
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(cmd, timeout)
                    if monitor:
                        if root and monitor.tracker is None:
                            paths = {"/root/" + n: n for n in ("east", "west", "north")[:workers]}
                            monitor.tracker = Tracker(
                                os.environ.get("CODEX_HOME") or Path.home() / ".codex",
                                db,
                                root,
                                paths,
                            )
                        monitor.activity.observe(events, root)
                        monitor.poll(db, root, len(children))
                    received.wait(0.32)
                    received.clear()
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                reader.join(5)
            success = proc.returncode == 0 and any(
                e.get("type") == "turn.completed" for e in events
            )
    finally:
        if monitor:
            monitor.activity.observe(events, root)
            monitor.poll(db, root, len(children), end=True, success=success)
            report = monitor.finish()
    return proc.returncode, events, report
