"""Incremental, allowlisted usage and lifecycle observations for one agent tree."""

import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import UUID

ZERO = (0, 0, 0)
ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, sqlite3.Error, OverflowError)


def totals(obj):
    values = tuple(obj[k] for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
    if any(type(n) is not int or n < 0 for n in values) or values[1] > values[0]:
        raise ValueError("invalid counters")
    return (values[0] - values[1], values[1], values[2])


def quotas(limits):
    result = []
    for kind in ("primary", "secondary"):
        item = limits.get(kind) or {}
        mins, pct = item.get("window_minutes"), item.get("used_percent")
        if type(mins) is int and mins > 0 and type(pct) in (float, int) and 0 <= pct <= 100:
            result.append([mins, pct])
    return result


class Tail:
    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.total = None
        self.base = ZERO
        self.current = None
        self.phase = None
        self.limits = []
        self.start = None
        self.had_history = False

    def scan(self, turn=None, since=None, root=False):
        with self.path.open("rb") as f:
            if f.seek(0, 2) < self.offset:
                raise ValueError("truncated log")
            f.seek(self.offset)
            while True:
                raw = f.readline()
                if not raw.endswith(b"\n"):
                    break
                self.offset = f.tell()
                if b"event_msg" not in raw:
                    continue
                try:
                    e = json.loads(raw)
                    if e.get("type") != "event_msg":
                        continue
                    p = e["payload"]
                    kind = p["type"]
                    if kind not in (
                        "token_count",
                        "task_started",
                        "task_complete",
                        "turn_aborted",
                        "error",
                    ):
                        continue
                    stamp = datetime.fromisoformat(e["timestamp"]).timestamp()
                    if root and turn and p.get("turn_id") == turn and kind == "task_started":
                        self.start = stamp
                    active = (
                        (not turn or self.start is not None)
                        if root
                        else (since is not None and stamp >= since)
                    )
                    if kind == "token_count":
                        if root and active and p.get("rate_limits"):
                            self.limits = quotas(p["rate_limits"]) or self.limits
                        info = (p.get("info") or {}).get("total_token_usage")
                        if not info:
                            continue
                        self.total = totals(info)
                        if not active:
                            self.base = self.total
                        else:
                            diff = tuple(a - b for a, b in zip(self.total, self.base, strict=True))
                            self.current = diff if min(diff) >= 0 else None
                    elif active:
                        self.phase = {
                            "task_started": "running",
                            "task_complete": "finished",
                            "turn_aborted": "stopped",
                            "error": "error",
                        }[kind]
                    elif kind == "task_complete":
                        self.had_history = True
                except ERRORS:
                    continue


class Tracker:
    def __init__(self, home, db, root, paths, turn=None):
        self.db = Path(db)
        self.sessions = (Path(home) / "sessions").resolve()
        self.root = root
        self.turn = turn
        self.paths = {"/root": "root", **paths}
        self.tails = {}
        self.last = 0
        self.snapshot = {}

    def discover(self):
        missing = {path: role for path, role in self.paths.items() if role not in self.tails}
        if not missing:
            return
        dbs = list(self.db.glob("state_*.sqlite"))
        if len(dbs) != 1:
            return
        with closing(
            sqlite3.connect(dbs[0].resolve().as_uri() + "?mode=ro", uri=True, timeout=0.06)
        ) as c:
            for path, role in missing.items():
                isroot = role == "root"
                rows = c.execute(
                    "SELECT id,rollout_path FROM threads WHERE id=?"
                    if isroot
                    else "SELECT id,rollout_path FROM threads WHERE agent_path=? ORDER BY rowid DESC LIMIT 16",
                    (self.root if isroot else path,),
                ).fetchall()
                for ident, filename in rows:
                    try:
                        if str(UUID(ident)) != ident:
                            continue
                        log = Path(filename).resolve(strict=True)
                        if not log.name.endswith(ident + ".jsonl") or not any(
                            parent.samefile(self.sessions) for parent in log.parents[:4]
                        ):
                            continue
                        with log.open("rb") as f:
                            e = json.loads(f.readline())
                        meta = e["payload"]
                        if (
                            e.get("type") != "session_meta"
                            or meta.get("id") != ident
                            or meta.get("session_id") != self.root
                        ):
                            continue
                        if isroot:
                            if meta.get("parent_thread_id") or meta.get("agent_path") not in (
                                None,
                                "/root",
                            ):
                                continue
                        elif (
                            meta.get("parent_thread_id") != self.root
                            or meta.get("agent_path") != path
                        ):
                            continue
                        self.tails[role] = Tail(log)
                        break
                    except ERRORS:
                        continue

    def poll(self, end=False):
        if not end and time.monotonic() - self.last < 0.55:
            return self.snapshot
        self.last = time.monotonic()
        try:
            self.discover()
            host = self.tails.get("root")
            if not host:
                return {}
            host.scan(self.turn, root=True)
            if self.turn and host.start is None:
                return {}
            for role, t in self.tails.items():
                if role != "root":
                    t.scan(since=host.start if self.turn else 0)
            self.snapshot = dict(
                phases={k: t.phase for k, t in self.tails.items() if t.phase},
                returning=[
                    k for k, t in self.tails.items() if t.had_history and t.phase and k != "root"
                ],
                usage={k: list(t.current) for k, t in self.tails.items() if t.current is not None},
                host=list(host.total) if host.total is not None else None,
                limits=host.limits,
            )
        except ERRORS:
            self.snapshot = {}
        return self.snapshot
