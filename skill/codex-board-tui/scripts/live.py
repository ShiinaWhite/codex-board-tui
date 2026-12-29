"""Optional observer. All model work and terminal I/O have separate lifetimes."""

import json
import shutil
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from pathlib import Path


def read_posts(db, root, after):
    paths = list(db.glob("agent_message_board_*.sqlite"))
    if len(paths) != 1 or not root:
        raise FileNotFoundError("board not ready")
    with closing(sqlite3.connect(paths[0].as_uri() + "?mode=ro", uri=True, timeout=0.08)) as c:
        rows = c.execute(
            "SELECT seq,payload FROM posts WHERE board=? AND seq>? ORDER BY seq", (root, after)
        ).fetchall()
    posts = []
    for seq, payload in rows:
        item = json.loads(payload)
        m = item["metadata"]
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


class Monitor:
    """At most one pending immutable snapshot. A slow client skips frames, never posts."""

    def __init__(self, expected):
        self.expected = expected
        self.latest = None
        self.ready = threading.Event()
        self.done = threading.Event()
        self.result = dict(state="connecting", live_counts=[])
        self.cache = {}
        self.cursor = 0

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
                rows = read_posts(db, root, 0 if end else self.cursor)
                updated = {} if end else self.cache.copy()
                for row in rows:
                    updated[row["id"]] = row
                self.cache = updated
                if rows:
                    self.cursor = rows[-1]["seq"]
                ok = success
            except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        snapshot = dict(
            posts=list(self.cache.values()),
            expected=self.expected,
            joined=children,
            root=bool(root),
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


def execute(cmd, folder, env, prompt, db, workers, records, view=True, timeout=1200):
    monitor = None
    report = {"state": "disabled"}
    if view:
        try:
            monitor = Monitor(workers)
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
            monitor.poll(db, root, len(children), end=True, success=success)
            report = monitor.finish()
    return proc.returncode, events, report
