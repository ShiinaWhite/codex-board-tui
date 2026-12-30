"""Read-only Textual spectator. Keeps recent rounds in memory for one conversation."""

import os
import re
import sys
import threading
import time
from datetime import datetime
from functools import lru_cache
from heapq import merge

from rich.cells import cell_len
from rich.text import Text
from textual.app import App, ComposeResult
from textual.widget import Widget
from wcwidth import iter_graphemes

BG, BASE, PANEL, HOVER = "#1e1e2e", "#11111b", "#181825", "#2b2c42"
INK, SUB, DIM, LINE = "#cdd6f4", "#bac2de", "#9399b2", "#45475a"
AQUA, BLUE, LILAC, GREEN, PEACH, RED = (
    "#89dceb",
    "#89b4fa",
    "#cba6f7",
    "#a6e3a1",
    "#fab387",
    "#f38ba8",
)
COLORS = {"east": BLUE, "west": GREEN, "north": PEACH, "root": LILAC}
NAMES = ("east", "west", "north")
ACTIONS = {
    "open": "开始主持",
    "assign": "分配任务",
    "followup": "追加任务",
    "wait": "等待成员反馈",
    "summary": "会议纪要",
}
CONTROL = re.compile(
    r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff\ud800-\udfff]"
)
UUID = re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b")


def plain(value):
    return CONTROL.sub("·", str(value).replace("\r\n", "\n").expandtabs(4))


def label(value):
    return plain(value).replace("\n", " ")


def txt(*parts):
    result = Text(no_wrap=True, overflow="crop")
    for part in parts:
        if isinstance(part, tuple):
            result.append(*part)
        else:
            result.append(part)
    return result


def fit(t, width, bg=None):
    out = t.copy()
    out.truncate(max(0, width), overflow="ellipsis", pad=True)
    if bg:
        out.stylize_before("on " + bg)
    return out


def row(width, bg, left, right=None):
    if right is None:
        return fit(left, width, bg)
    rw = min(width, right.cell_len)
    return txt(fit(left, width - rw, bg), fit(right, rw, bg))


@lru_cache(maxsize=180)
def wrap(body, width):
    """Each line remembers its source position across CJK terminal resizes."""
    result = []
    start = 0
    for paragraph in body.split("\n"):
        line, used = [], 0
        for char in iter_graphemes(paragraph):
            n = cell_len(char)
            if used + n > width and line:
                # Keep a short string of closing marks with its preceding grapheme.
                split = len(line)
                if char in "。！？，、；：）》】」』…％,.!?:;)]":
                    while split > 1 and line[split - 1] in "。！？，、；：）》】」』…％,.!?:;)]":
                        split -= 1
                    split = max(1, split - 1)
                while split > 1 and line[split - 1] in "（《【「『([":
                    split -= 1
                carry = line[split:]
                if cell_len("".join(carry)) + n > width:
                    split, carry = len(line), []
                part = "".join(line[:split])
                result.append((start, part))
                start += len(part)
                line, used = carry, cell_len("".join(carry))
            line.append(char)
            used += n
        result.append((start, "".join(line)))
        start += len(line) + 1
    return result


def local_time(stamp):
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return "--:--:--"


def timestamp_key(p):
    try:
        return datetime.fromisoformat(p["stamp"]).timestamp()
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        return 0


def timeline_key(p):
    # CLI events use local observation times. Preserve board order on equal stamps.
    if p.get("kind") == "summary":
        return float("inf")
    if p.get("kind") == "open":
        return float("-inf")
    return timestamp_key(p)


def summary_lines(body, width):
    """Style plain text headings and bold phrases without evaluating markup or links."""
    clean = Text()
    for line in body.split("\n"):
        if clean:
            clean.append("\n")
        heading = re.match(r"^#{1,6} +", line)
        if heading:
            line = line[heading.end() :]
        for i, segment in enumerate(re.split(r"\*\*([^*]+)\*\*", line)):
            clean.append(segment, "bold " + AQUA if heading or i % 2 else INK)
    for start, line in wrap(clean.plain, width):
        yield start, clean[start : start + len(line)]


class Desk(Widget):
    DEFAULT_CSS = "Desk { width: 100%; height: 100%; background: #1e1e2e; color: #cdd6f4; }"

    def __init__(self):
        super().__init__()
        self.round_index = self.round_count = 0
        self.reset_view()

    def reset_view(self):
        self.begin = time.monotonic()
        self.stop = None
        self.packet = {}
        self.posts = []
        self.timeline = []
        self.summary = None
        self.index = {}
        self.selected = None
        self.thread = None
        self.member = None
        self.focus_mode = False
        self.nav = False
        self.follow = True
        self.bookmark = None
        self.history = []
        self.unread = 0
        self.rows = []
        self.hits = {}
        self.shortcuts = {}
        self.page = 1
        self.top_line = 0
        self.stalled = False

    def apply(self, packet):
        if packet.get("disconnected"):
            self.stop = time.monotonic()
            self.stalled = True
            self.refresh()
            return
        self.packet = packet
        aliases = packet.get("aliases", {})

        def display(body):
            for path, short in aliases.items():
                body = body.replace(path, "/root/" + short)
            return body

        if packet["end"]:
            self.stop = time.monotonic()
        self.posts = [
            dict(
                p,
                no=f"#{i:02}",
                who=aliases.get(p["author"]) or label(p["author"]).rsplit("/", 1)[-1],
                body=display(plain(p["text"]).strip()),
                channel=label(p["channel"]),
                clock=local_time(p["stamp"]),
            )
            for i, p in enumerate(packet["posts"], 1)
        ]
        activity = []
        for i, a in enumerate(packet.get("activity", [])):
            if a["kind"] not in ACTIONS:
                continue
            activity.append(
                dict(
                    id=f"root:{i}",
                    kind=a["kind"],
                    who="root",
                    thread=None,
                    target=label(a["target"]),
                    body=display(plain(a["text"]).strip()),
                    clock=local_time(a["stamp"]),
                    stamp=a["stamp"],
                )
            )
        recent = activity[packet.get("past_count", 0) :]
        self.summary = next((a for a in reversed(recent) if a["kind"] == "summary"), None)
        if packet.get("stage_id"):
            lookup = {p["id"]: p for p in self.posts}
            for number, mid in enumerate(packet["stages"], 1):
                if mid in lookup:
                    lookup[mid]["round"] = number
            self.timeline = list(merge(self.posts, activity, key=timestamp_key))
        else:
            self.timeline = list(merge(self.posts, activity, key=timeline_key))
        if not self.follow:
            self.unread += sum(p["id"] not in self.index for p in self.timeline)
        self.index = {p["id"]: p for p in self.timeline}
        for p in self.timeline:
            p["body"] = UUID.sub(lambda m: self.index.get(m[0], {}).get("no", m[0]), p["body"])
        self.refresh()

    @property
    def filtered(self):
        return [
            p
            for p in self.timeline
            if (not self.thread or p["thread"] == self.thread)
            and (not self.member or p["who"] == self.member)
        ]

    def feed(self, width, visible):
        rows = []
        channels = len({p["channel"] for p in self.posts}) > 1
        for p in visible:
            who, mid = p["who"], p["id"]
            color = COLORS.get(who, LILAC)
            active = mid == self.selected
            bg = HOVER if active else BG
            if "kind" in p:
                summary = p["kind"] == "summary"
                rail = (" ▌ " if active else " │ ", LILAC if active or summary else LINE)
                head = txt(
                    rail,
                    ("◆ Root", "bold " + LILAC),
                    ("   " + ACTIONS[p["kind"]], "bold " + AQUA if summary else SUB),
                )
                if p["target"]:
                    head.append("  →  " + p["target"], COLORS.get(p["target"].lower(), INK))
                compact = p["kind"] == "assign" and self.member != "root"
                if compact and p["body"]:
                    head.append("   " + p["body"], DIM)
                rows.append((mid, -1, row(width, bg, head, txt((p["clock"] + "   ", DIM)))))
                if p["body"] and not compact:
                    lines = (
                        summary_lines(p["body"], width - 8)
                        if summary
                        else (
                            (off, Text(line, style=SUB)) for off, line in wrap(p["body"], width - 8)
                        )
                    )
                    for off, line in lines:
                        rows.append((mid, off, row(width, bg, txt(rail, "  ", line))))
                    rows.append((mid, len(p["body"]) + 1, row(width, BG, txt())))
                continue
            if p.get("round"):
                mark = txt(
                    (" ◆ ", "bold " + LILAC),
                    (f"第 {p['round']} 轮  ", "bold " + AQUA),
                    ("Root  " + p["no"] + "   ", SUB),
                    (p["body"], "bold " + INK),
                )
                rows.append((mid, -1, row(width, HOVER, mark, txt((p["clock"] + "   ", DIM)))))
                continue
            root = self.index.get(p["thread"])
            rail = (" ▌ " if active else " │ ", color if active else LINE)
            head = txt(
                rail, ("● ", color), (who.capitalize(), "bold " + color), ("   " + p["no"], DIM)
            )
            if channels:
                head.append("  #" + p["channel"], AQUA)
            if root and root["id"] != mid:
                head.append("   ↳  同串 " + root["no"] + "  " + root["who"].capitalize(), SUB)
            rows.append((mid, -1, row(width, bg, head, txt((p["clock"] + "   ", DIM)))))
            for off, line in wrap(p["body"], max(4, width - 8)):
                rows.append((mid, off, row(width, bg, txt(rail, "  ", (line, INK)))))
            rows.append((mid, len(p["body"]) + 1, row(width, BG, txt())))
        return rows

    @property
    def phase(self):
        if self.stalled:
            return "中断"
        if self.summary:
            return "已总结"
        if self.stop:
            return "已结束"
        if self.packet.get("waiting"):
            return "等待中"
        if self.packet.get("root"):
            return "主持中" if self.packet.get("joined") else "筹备中"
        return "连接中"

    def navigation(self, width, height):
        result = []

        def add(left="", color=SUB, right="", bg=PANEL, key=None):
            if key is not None:
                self.shortcuts[len(result) + 1] = key
            result.append(row(width, bg, txt(("  " + left, color)), txt((right + "  ", DIM))))

        add()
        add("会话  /  BOARD", "bold " + DIM)
        add()
        add(
            "◆ 全部动态",
            "bold " + AQUA if not self.member else SUB,
            str(len(self.timeline)),
            HOVER if not self.member and not self.thread else PANEL,
            key="0",
        )
        add("  讨论串", SUB, str(len({p["thread"] for p in self.posts})))
        add()
        add("团队  /  TEAM", "bold " + DIM)
        add()
        add(
            "r  ◆ Root",
            "bold " + LILAC,
            self.phase,
            HOVER if self.member == "root" else PANEL,
            key="r",
        )
        for i, name in enumerate(NAMES[: self.packet.get("expected", 3)], 1):
            num = sum(p["who"] == name for p in self.posts)
            add(
                f"{i}  ● {name.capitalize()}",
                "bold " + COLORS[name],
                str(num) if num else "·",
                HOVER if self.member == name else PANEL,
                key=str(i),
            )
        if height >= 19:
            add()
            add("─" * (width - 4), LINE)
            add()
            add("本场动态", DIM)
            add(
                "子代理",
                SUB,
                f"{self.packet.get('joined', 0)} / {self.packet.get('expected', '–')}",
            )
            add("最新帖子", SUB, self.posts[-1]["clock"] if self.posts else "—")
            if self.summary and height >= 20:
                add("m  会议纪要", "bold " + AQUA, "查看", key="m")
        if self.round_count > 1 and height >= 29:
            add()
            add("─" * (width - 4), LINE)
            add()
            add("议题  /  ROUNDS", "bold " + DIM)
            first = self.app.round_offset
            size = len(self.app.rounds)
            start = max(0, min(size - 3, self.round_index - first - 2))
            for i in range(start, min(start + 3, size)):
                packet = self.app.rounds[i][0]
                topic = label(
                    packet.get("stages", {}).get(packet.get("stage_id"))
                    or packet.get("topic")
                    or "未命名讨论"
                )
                number = first + i + 1
                active = number == self.round_index
                add(
                    f"{number:02}  {topic}",
                    "bold " + AQUA if active else SUB,
                    bg=HOVER if active else PANEL,
                    key=i,
                )
        while len(result) < height - 2:
            add()
        if len(result) < height:
            add("只读旁观", DIM)
        while len(result) < height:
            add()
        return result[:height]

    def detail(self, width, height):
        p = self.index.get(self.selected)
        if p and "kind" in p:
            result = [
                row(width, PANEL, txt()),
                row(
                    width,
                    PANEL,
                    txt(("  ◆ Root   /   主持记录", "bold " + LILAC)),
                    txt((self.phase + "  ", SUB)),
                ),
                row(width, PANEL, txt()),
            ]
            for a in self.timeline:
                if "kind" not in a:
                    continue
                result.append(
                    row(
                        width,
                        HOVER if p == a else PANEL,
                        txt(
                            ("  " + ACTIONS[a["kind"]], AQUA if p == a else SUB),
                            ("  " + a["target"], COLORS.get(a["target"].lower(), INK)),
                        ),
                        txt((a["clock"] + "  ", DIM)),
                    )
                )
            result.extend([row(width, PANEL, txt())] * max(0, height - len(result)))
            return result[:height]
        seq = [x for x in self.posts if p and x["thread"] == p["thread"]]
        result = [
            row(width, PANEL, txt()),
            row(
                width,
                PANEL,
                txt(("  同串  /  THREAD", "bold " + DIM)),
                txt((f"{len(seq)} 条  ", DIM)),
            ),
            row(width, PANEL, txt()),
        ]
        items = []
        for x in seq:
            hot = x == p
            bg = HOVER if hot else PANEL
            items.append(
                row(
                    width,
                    bg,
                    txt(
                        ("  " + x["no"] + "  ", DIM),
                        (x["who"].capitalize(), "bold " + COLORS.get(x["who"], LILAC)),
                    ),
                    txt((x["clock"] + "  ", DIM)),
                )
            )
            lines = wrap(x["body"], width - 4)
            for i, (_, s) in enumerate(lines[:5]):
                if i == 4 and len(lines) > 5:
                    s += "…"
                items.append(row(width, bg, txt(("  " + s, SUB))))
            items.append(row(width, PANEL, txt()))
        if p and seq and p != seq[0] and len(items) > height - 4:
            pos = next((i for i, t in enumerate(items) if t.plain.strip().startswith(p["no"])), 0)
            items = items[max(0, pos - (height - 4) // 2) :]
        result.extend(items)
        while len(result) < height:
            result.append(row(width, PANEL, txt()))
        return result[:height]

    def render(self):
        w, h = self.size
        if w < 36 or h < 8:
            return txt(("  放大窗口以阅读 · q 退出", PEACH))
        self.hits = {}
        self.shortcuts = {}
        seconds = int((self.stop or time.monotonic()) - self.begin)
        clock = f"{seconds // 60:02}:{seconds % 60:02}"
        top = txt(
            ("  ◈  ", "bold " + BASE + " on " + LILAC),
            ("  CODEX", "bold " + INK),
            (" BOARD", "bold " + LILAC),
            (" TUI", "bold " + AQUA),
        )
        if self.packet.get("native") and w >= 55:
            top.append("   ◆ NATIVE", "bold " + LILAC)
            if self.round_count and w >= 76:
                top.append(
                    f"    ‹  第 {self.round_index} / {self.round_count} 轮  ›", "bold " + AQUA
                )
                if self.round_index < self.round_count and w >= 90:
                    top.append("   回看", PEACH)
        elif w > 68:
            top.append("     /    ", LINE)
            top.append("   ◇ ISOLATED", AQUA)
        status, tone = ("● LIVE", GREEN) if self.packet.get("ok") else ("◌ 同步中", PEACH)
        if not self.packet:
            status, tone = "◌ 正在连接", DIM
        if self.stop:
            status, tone = (
                ("● 末批已缓存", GREEN)
                if self.packet.get("ok") and not self.stalled
                else ("! 末批未核实", RED)
            )
        ribbon = row(
            w,
            BASE,
            top,
            txt((" " + status + " ", "bold " + BASE + " on " + tone), ("   " + clock + "   ", SUB)),
        )
        left = 22 if w >= 104 and not self.focus_mode else 0
        right = 39 if w >= 152 and not self.focus_mode and not self.thread else 0
        area = w - left - right
        body_h = h - 3
        self.page = body_h - 2
        visible = self.filtered
        if visible and (self.follow or self.selected not in {x["id"] for x in visible}):
            self.selected = visible[-1 if self.follow else 0]["id"]
        posts = [p for p in visible if "kind" not in p]
        title = "# " + (
            posts[-1]["channel"] if posts else self.packet.get("channel") or "message-board"
        )
        if len({x["channel"] for x in posts}) > 1:
            title = "全部频道"
        if self.thread:
            title = "‹  讨论串  " + self.index.get(self.thread, {}).get("no", "")
        if self.member == "root":
            title = "◆ Root  /  主持记录"
        elif self.member:
            title += "   /   " + self.member.capitalize()
        count = f"{len(posts)} 帖"
        if len(visible) > len(posts) and area >= 60:
            count += f"  ·  {len(visible) - len(posts)} 动作"
        state = "追新" if self.follow else "回看" + (f"  +{self.unread}" if self.unread else "")
        subject = label(self.packet.get("topic") or "")
        heading = txt(("   " + title, "bold " + INK))
        stats = txt((count + "   ", DIM), (state + "   ", AQUA if self.follow else PEACH))
        divider = txt(("   " + "─" * (area - 6), LINE))
        if subject:
            heading = txt(("   议题  ", "bold " + AQUA), (subject, "bold " + INK))
            if len(self.packet.get("stages", {})) > 1:
                stage = label(self.packet["stages"][self.packet["stage_id"]])
                divider = txt(("   本轮  ", LILAC), (stage, SUB))
            if self.thread or self.member:
                scope = title if self.thread or self.member == "root" else self.member.capitalize()
                divider = txt(
                    ("   " + scope + "   ", LILAC), ("─" * max(0, area - cell_len(scope) - 9), LINE)
                )
            if heading.cell_len + stats.cell_len + 2 > area:
                divider = row(area, BG, divider, stats)
                stats = None
        mid = [row(area, BG, heading, stats), row(area, BG, divider)]
        self.rows = self.feed(area, visible)
        bottom = max(0, len(self.rows) - self.page)
        if self.follow:
            self.top_line = bottom
        elif self.bookmark:
            indices = [
                i
                for i, (key, off, _) in enumerate(self.rows)
                if key == self.bookmark[0] and off <= self.bookmark[1]
            ]
            self.top_line = min(bottom, indices[-1] if indices else 0)
        else:
            self.top_line = 0
        if visible:
            for key, _, t in self.rows[self.top_line : self.top_line + self.page]:
                self.hits[len(mid) + 1] = key
                mid.append(t)
        else:
            empty = (
                "此筛选下暂无帖子"
                if self.posts
                else "本场没有帖子"
                if self.stop and tone == GREEN
                else "连接已断开"
                if self.stalled
                else "本场记录未核实"
                if self.stop
                else "等候第一条消息"
                if self.packet.get("root")
                else "正在建立专属频道"
            )
            for _ in range(max(0, self.page // 2 - 2)):
                mid.append(row(area, BG, txt()))
            for s, c in [
                ("─  ◇  ─  ◆  ─  ◇  ─", LILAC),
                (empty, INK),
                ("在此只读旁观，退出窗口不影响任务", DIM),
            ]:
                mid.append(row(area, BG, txt(" " * max(0, (area - cell_len(s)) // 2), (s, c))))
        while len(mid) < body_h:
            mid.append(row(area, BG, txt()))
        sidebar = self.navigation(left, body_h) if left else []
        details = self.detail(right, body_h) if right else []
        self.left = left
        self.area = area
        output = [ribbon]
        for y, line in enumerate(mid[:body_h]):
            output.append(txt(sidebar[y] if left else "", line, details[y] if right else ""))
        note = (
            "末批未核实"
            if tone == RED
            else ("讨论结束 · 原生记录由当前 CLI 管理" if w >= 74 else "原生讨论结束")
            if self.stop and self.packet.get("native")
            else ("讨论结束 · 仅本窗口缓存，关闭后不归档" if w >= 96 else "已结束 · 不归档")
            if self.stop
            else "跟随最新"
            if self.follow
            else "后台继续收帖"
        )
        if not self.follow and self.unread:
            note += f"   ·   新动态 +{self.unread}"
        hint = (
            "Esc 返回"
            if self.thread or self.member
            else "Enter 同串"
            if self.selected in self.index and self.index[self.selected]["thread"]
            else "r 主持记录"
        )
        output.append(
            row(
                w,
                HOVER,
                txt(("  " + note, tone if self.follow else PEACH)),
                txt((("↑ ↓ 浏览     " if w >= 74 else "") + hint + "    End 追新  ", SUB)),
            )
        )
        keys = [
            ("q", "退出"),
            ("?", "帮助"),
            ("r", "Root"),
            ("m", "纪要" if self.summary else "待总结"),
            ("Space", "暂停" if self.follow else "追新"),
            ("f", "专注"),
            ("1–3", "成员"),
            ("0", "全部"),
            ("PgUp", "回看"),
            ("j/k", "选帖"),
        ]
        if self.round_count > 1:
            keys.insert(1, ("← →", "切换轮次"))
        footer = txt("  ")
        for key, desc in keys:
            chunk = txt((key, "bold " + AQUA), (" " + desc + "    ", SUB))
            if footer.cell_len + chunk.cell_len > w:
                break
            footer.append(chunk)
        output.append(row(w, BASE, footer))
        if self.nav:
            lines = [
                "◈   使用帮助",
                "",
                "↑ ↓   上下滚动       j k   选择帖子",
                "PgUp / PgDn   翻页    Home   最早",
                "Enter   进入同串      Esc   返回",
                "1 2 3   按成员筛选    0   全部",
                "r   Root 主持记录     m   跳到会议纪要",
                "◆ 主持动作不计入帖子，● 为频道发言",
                "Space   暂停 / 继续   End   追新",
                "f   专注阅读          q   仅退出旁观",
                "",
                "末批已缓存仅指窗口收齐，不表示成员已读。",
                "Esc 关闭",
            ]
            if self.round_count > 1:
                lines.insert(2, "← →   切换轮次        End   回到最新轮")
            start = max(1, (h - len(lines)) // 2)
            for i, s in enumerate(lines[: h - 2]):
                output[start + i] = row(
                    w, PANEL, txt(" " * max(2, (w - 42) // 2), (s, AQUA if i == 0 else INK))
                )
        return Text("\n").join(output)

    def position(self, offset):
        self.follow = False
        self.top_line = max(0, min(offset, len(self.rows) - self.page))
        self.bookmark = self.rows[self.top_line][:2] if self.rows else None
        if self.rows and not any(
            r[0] == self.selected for r in self.rows[self.top_line : self.top_line + self.page]
        ):
            self.selected = self.rows[self.top_line][0]
        self.refresh()

    def choose(self, mid):
        if not mid:
            return
        indexes = [i for i, r in enumerate(self.rows) if r[0] == mid]
        if indexes:
            self.selected = mid
            first, last = indexes[0], indexes[-1]
            self.position(
                first
                if first < self.top_line or last >= self.top_line + self.page
                else self.top_line
            )

    def handle(self, key):
        if self.nav:
            self.nav = False
        elif key in ("question_mark", "?", "f1"):
            self.nav = True
        elif key == "f":
            self.focus_mode = not self.focus_mode
        elif key in ("down", "up", "pageup", "pagedown", "home"):
            self.position(
                self.top_line
                + {
                    "down": 1,
                    "up": -1,
                    "pageup": 1 - self.page,
                    "pagedown": self.page - 1,
                    "home": -self.top_line,
                }[key]
            )
        elif key == "space" and self.follow:
            self.position(self.top_line)
        elif key in ("space", "end", "0"):
            self.thread = self.member = self.bookmark = None
            self.follow = True
            self.history.clear()
            self.unread = 0
        elif key == "m" and self.summary:
            self.member = self.thread = None
            self.history.clear()
            self.selected = self.summary["id"]
            self.bookmark = (self.selected, -1)
            self.follow = False
            self.unread = 0
        elif key == "r" or (key in ("1", "2", "3") and int(key) <= self.packet.get("expected", 3)):
            self.member = "root" if key == "r" else NAMES[int(key) - 1]
            self.follow = False
            self.thread = self.bookmark = self.selected = None
            self.history.clear()
        elif key in ("j", "k", "tab", "shift+tab"):
            ids = [p["id"] for p in self.filtered]
            if self.selected in ids:
                direction = 1 if key in ("j", "tab") else -1
                self.choose(ids[min(len(ids) - 1, max(0, ids.index(self.selected) + direction))])
        elif (
            key == "enter"
            and self.selected in self.index
            and not self.thread
            and self.index[self.selected]["thread"]
        ):
            self.position(self.top_line)
            self.history.append((self.member, self.bookmark, self.selected))
            self.thread = self.index[self.selected]["thread"]
            self.member = self.bookmark = None
        elif key == "escape":
            if self.history:
                self.thread = None
                self.member, self.bookmark, self.selected = self.history.pop()
            elif self.member or self.thread:
                self.handle("end")
            else:
                self.focus_mode = False
        self.refresh()

    def on_click(self, event):
        if self.nav:
            self.handle("escape")
        elif event.x < self.left:
            if event.y in self.shortcuts:
                shortcut = self.shortcuts[event.y]
                if isinstance(shortcut, int):
                    self.app.show_round(shortcut)
                else:
                    self.handle(shortcut)
        elif event.x < self.left + self.area and event.y in self.hits:
            self.choose(self.hits[event.y])
            if event.chain >= 2:
                self.handle("enter")

    def on_mouse_scroll_up(self):
        self.position(self.top_line - 3)

    def on_mouse_scroll_down(self):
        self.position(self.top_line + 3)


class Board(App):
    TITLE = "Codex Board TUI"
    BINDINGS = [("q", "quit", "退出旁观"), ("ctrl+c", "quit", "退出旁观")]
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, token=None):
        super().__init__()
        self.token = token
        self.desk = Desk()
        self.pending = None
        self.changed = threading.Event()
        self.lost = False
        self.rounds = []
        self.round_offset = 0

    def reconnect(self, token):
        self.check_mail()
        self.token = token
        self.pending = None
        self.lost = False
        threading.Thread(target=self.receive, daemon=True).start()

    def show_round(self, index):
        if not self.rounds:
            return
        index = min(max(index, 0), len(self.rounds) - 1)
        packet, begin, stop = self.rounds[index]
        self.desk.reset_view()
        self.desk.round_index = self.round_offset + index + 1
        self.desk.round_count = self.round_offset + len(self.rounds)
        self.desk.apply(packet)
        self.desk.begin, self.desk.stop = begin, stop

    def show_snapshot(self, packet):
        if not packet.get("native"):
            self.desk.apply(packet)
            return
        now = time.monotonic()
        stop = now if packet["end"] else None
        previous = self.rounds[-1][0] if self.rounds else {}
        if (
            not self.rounds
            or previous.get("channel") != packet["channel"]
            or previous.get("stage_id") != packet.get("stage_id")
        ):
            if len(self.rounds) == 12:
                self.rounds.pop(0)
                self.round_offset += 1
            self.rounds.append((packet, now, stop))
            self.show_round(len(self.rounds) - 1)
        else:
            self.rounds[-1] = packet, self.rounds[-1][1], stop
            if self.desk.round_index == self.desk.round_count:
                self.desk.apply(packet)

    def compose(self) -> ComposeResult:
        yield self.desk

    def on_mount(self):
        if self.token:
            threading.Thread(target=self.receive, daemon=True).start()
        self.set_interval(0.10, self.check_mail)
        self.set_interval(1, self.tick)

    def tick(self):
        if not self.desk.stop:
            self.desk.refresh()

    def receive(self):
        import link_pipe as pipe

        try:
            handle = pipe.connect(self.token)
            try:
                pipe.send(handle, {"hello": 1})
                while True:
                    snapshot = pipe.receive(handle)
                    self.pending = snapshot
                    self.changed.set()
                    pipe.send(handle, {"cached": pipe.receipt(snapshot)})
                    if snapshot["end"]:
                        return
            finally:
                handle.Close()
        except Exception:
            self.lost = True
            self.changed.set()

    def check_mail(self):
        if self.changed.is_set():
            self.changed.clear()
            if self.pending:
                self.show_snapshot(self.pending)
            if self.lost:
                self.desk.apply({"disconnected": True})

    def on_key(self, event):
        if not self.desk.nav and len(self.rounds) > 1 and event.key in ("left", "right", "end"):
            index = self.desk.round_index - self.round_offset - 1
            if event.key != "end":
                self.show_round(index + (1 if event.key == "right" else -1))
                return
            if index != len(self.rounds) - 1:
                self.show_round(len(self.rounds) - 1)
        self.desk.handle(event.key)


if __name__ == "__main__":
    # Only adjust the independent terminal process, never the parent environment.
    if sys.stdout.isatty():
        os.environ.pop("NO_COLOR", None)
        os.environ.update(TERM="xterm-256color", COLORTERM="truecolor")
    Board(sys.argv[1]).run()
