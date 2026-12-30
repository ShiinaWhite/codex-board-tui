"""Read-only Textual spectator. Keeps recent rounds in memory for one conversation."""

import os
import re
import sys
import threading
import time
from datetime import datetime
from functools import lru_cache
from heapq import merge

import reading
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
THEMES = [
    ("Mocha", ()),
    (
        "Nord",
        (
            "#262e3c",
            "#19202b",
            "#202835",
            "#36445a",
            "#e5edf6",
            "#c9d6e3",
            "#99abc0",
            "#4d6078",
            "#88c0d0",
            "#81a1c1",
            "#b2bff3",
            "#a3d69f",
            "#ebcb8b",
            "#ef8183",
        ),
    ),
    (
        "Ember",
        (
            "#211c1b",
            "#120f0f",
            "#191515",
            "#41302e",
            "#f9e9d4",
            "#e0ccb4",
            "#b39c91",
            "#61463e",
            "#ffc278",
            "#89c9dc",
            "#ed9b92",
            "#a9d398",
            "#f5a36b",
            "#fd8686",
        ),
    ),
]


@lru_cache(maxsize=300)
def recolor(style, table):
    if not isinstance(style, str):
        return style
    for color, value in zip(
        (BG, BASE, PANEL, HOVER, INK, SUB, DIM, LINE, AQUA, BLUE, LILAC, GREEN, PEACH, RED),
        table,
        strict=True,
    ):
        style = style.replace(color, value)
    return style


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
        self.theme_index = 0
        self.hide_sidebar = False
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
        self.follow = True
        self.bookmark = None
        self.history = []
        self.unread = 0
        self.rows = []
        self.hits = {}
        self.shortcuts = {}
        self.left = self.area = 0
        self.page = 1
        self.top_line = 0
        self.stalled = False
        self.panel = None
        self.choice = 0
        self.scroll = 0
        self.query = ""
        self.toast = None
        self.pulse = {}
        self.jump_back = []
        self.stages = []
        self.notes = []
        self.pinned = None
        self.quote_hits = {}
        self.state = {}
        self.confirm = None
        self.max_scroll = 0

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
        seen = {}
        for post in self.posts:
            reading.resolve(post, seen)
            if post.get("quote"):
                post["source_no"] = seen[post["quote"]]["no"]
            if self.packet and post["id"] not in self.index and not packet["end"]:
                self.pulse[post["id"]] = time.monotonic() + 0.65
            seen[post["id"]] = post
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
                    stage_id=a.get("stage_id"),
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
        self.stages = [seen[k] for k in packet.get("stages", {}) if k in seen]
        self.notes = []
        number = 1
        for item in self.timeline:
            number = item.get("round", number)
            chapter = seen.get(item.get("stage_id"), {}).get("round", number)
            item["stage"] = chapter
            item["heading"] = (
                self.stages[chapter - 1]["body"]
                if 0 < chapter <= len(self.stages)
                else label(packet.get("topic") or "本场讨论")
            )
            if item.get("kind") == "summary":
                self.notes.append(item)
        if self.stages:
            self.round_count = len(self.stages)
            if self.follow:
                self.round_index = self.round_count
        self.state = packet.get("metrics", {}).get("phases", {})
        if not self.follow or self.panel:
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
        grouped = {}
        if self.packet.get("native") and not self.member:
            group = []
            for item in visible:
                if item.get("kind") not in ("assign", "followup"):
                    group = []
                    continue
                if group and (group[-1]["kind"], group[-1]["stage"]) != (
                    item["kind"],
                    item["stage"],
                ):
                    group = []
                group.append(item)
                grouped[item["id"]] = group
        for p in visible:
            who, mid = p["who"], p["id"]
            color = COLORS.get(who, LILAC)
            active = mid == self.selected
            bg = HOVER if active else BG
            if mid in grouped:
                group = grouped[mid]
                if p != group[0]:
                    continue
                head = txt(
                    ("  ◆ Root   ", "bold " + LILAC),
                    ("分配任务" if p["kind"] == "assign" else "↻ 追加任务", SUB),
                )
                for x in group:
                    head.append("   " + x["target"], "bold " + COLORS.get(x["target"].lower(), INK))
                rows.append((mid, -1, row(width, bg, head, txt((p["clock"] + "   ", DIM)))))
                continue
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
            fresh = self.pulse.get(mid, 0) > time.monotonic()
            rail = (" ▌ " if active or fresh else " │ ", color if active or fresh else LINE)
            head = txt(
                rail, ("● ", color), (who.capitalize(), "bold " + color), ("   " + p["no"], DIM)
            )
            if channels:
                head.append("  #" + p["channel"], AQUA)
            if p.get("quote"):
                q = self.index[p["quote"]]
                head.append(
                    "   ↳  " + q["no"] + "  " + q["who"].capitalize(), COLORS.get(q["who"], AQUA)
                )
            elif not self.packet.get("stage_id") and root and root["id"] != mid:
                head.append("   ↳  同串 " + root["no"] + "  " + root["who"].capitalize(), SUB)
            rows.append((mid, -1, row(width, bg, head, txt((p["clock"] + "   ", DIM)))))
            if p.get("quote"):
                railcolor = COLORS.get(q["who"], AQUA)
                rows.append(
                    (
                        mid,
                        -2,
                        row(
                            width,
                            bg,
                            txt(rail, ("  ╭  ", railcolor), (q["body"].replace("\n", " "), DIM)),
                        ),
                    )
                )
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

    def status(self, name):
        phase = self.state.get(name)
        busy = ("◜", "◝", "◞", "◟")[int(time.monotonic() * 4) % 4]
        if phase == "running" and not self.stop:
            return busy + " 执行中", AQUA
        if phase == "finished":
            return "✓ 已完成", GREEN
        if phase in ("error", "stopped"):
            return "! 已中断", RED
        latest = self.packet.get("activity", [])[self.packet.get("past_count", 0) :]
        action = next((a for a in reversed(latest) if a.get("target", "").lower() == name), None)
        if any(p["who"] == name and p["stage"] == max(1, self.round_count) for p in self.posts):
            return "● 已发帖", GREEN
        if action:
            return ("↻ 已追加" if action["kind"] == "followup" else "◇ 已分配"), PEACH
        return ("· 未确认", DIM) if self.stop else ("· 待命", DIM)

    def navigation(self, width, height):
        result = []

        def add(left="", color=SUB, right="", bg=PANEL, key=None, rc=DIM):
            if key is not None:
                self.shortcuts[len(result) + 1] = key
            result.append(row(width, bg, txt(("  " + left, color)), txt((right + "  ", rc))))

        add()
        add("工作区", "bold " + DIM, "BOARD")
        add(
            "◆ 讨论现场",
            "bold " + AQUA,
            str(len(self.posts)),
            HOVER if not self.member else PANEL,
            "0",
        )
        add("▤ 会议纪要", SUB, str(len(self.notes)), key="n")
        add(
            "◇ 主持记录",
            SUB,
            str(len(self.timeline) - len(self.posts)),
            HOVER if self.member == "root" else PANEL,
            "r",
        )
        add("◷ 用量", SUB, "u", key="u")
        add("─" * (width - 4), LINE)
        add(
            "团队",
            "bold " + DIM,
            f"{self.packet.get('joined', 0)} / {self.packet.get('expected', 3)}",
        )
        add(
            "r  ◆ Root", "bold " + LILAC, self.phase, HOVER if self.member == "root" else PANEL, "r"
        )
        verbose = height >= 29 and bool(self.packet.get("roles") or self.packet.get("native"))
        for i, name in enumerate(NAMES[: self.packet.get("expected", 3)], 1):
            num = sum(p["who"] == name for p in self.posts)
            status, tone = self.status(name)
            bg = HOVER if self.member == name else PANEL
            returning = name in self.packet.get("metrics", {}).get("returning", [])
            add(
                f"{i}  " + ("↻ " if returning else "● ") + name.capitalize(),
                "bold " + COLORS[name],
                status,
                bg,
                str(i),
                tone,
            )
            if verbose:
                role = label(self.packet.get("roles", {}).get(name.capitalize(), ""))
                add(
                    "   " + (role or ("原成员" if returning else "成员")),
                    DIM,
                    f"{num} 帖",
                    bg,
                    str(i),
                )
        if height >= 19:
            add("─" * (width - 4), LINE)
            add("议题  /  ROUNDS", "bold " + DIM, str(len(self.stages) or 1))
            current = max(0, self.round_index - 1)
            if self.stages:
                limit = max(1, min(5, (height - len(result) - 3) // 2))
                start = max(0, min(len(self.stages) - limit, current - limit // 2))
                for i in range(start, min(start + limit, len(self.stages))):
                    hot = i == current
                    color = "bold " + AQUA if hot else SUB
                    bg = HOVER if hot else PANEL
                    parts = wrap(self.stages[i]["body"], width - 8)
                    add(f"{i + 1:02}  " + parts[0][1], color, bg=bg, key=i)
                    if len(parts) > 1 and height >= 26:
                        add(
                            "    " + parts[1][1] + ("…" if len(parts) > 2 else ""),
                            color,
                            bg=bg,
                            key=i,
                        )
            else:
                add("01  " + label(self.packet.get("topic") or "本场讨论"), AQUA)
        while len(result) < height - 2:
            add()
        if len(result) < height:
            add("只读旁观", DIM, "f 专注")
        while len(result) < height:
            add()
        return result[:height]

    def detail(self, width, height):
        lines = []

        def put(text="", style=SUB):
            lines.append(row(width, PANEL, txt(("  " + text, style))))

        def body(text, n=4):
            for _, line in wrap(text, width - 5)[:n]:
                put(line, INK)

        p = self.index.get(self.selected)
        put()
        put("上下文  /  CONTEXT", "bold " + DIM)
        put("─" * (width - 4), LINE)
        if p:
            who = p["who"]
            put(
                who.capitalize() + "   " + p.get("no", ACTIONS.get(p.get("kind"), "")),
                "bold " + COLORS.get(who, AQUA),
            )
            put("第 " + str(p["stage"]) + " 轮   " + p["clock"], DIM)
            body(p["heading"], 2)
            put()
            if who != "root":
                put("当前分工", "bold " + LILAC)
                body(label(self.packet.get("roles", {}).get(who.capitalize(), "未提供")), 2)
                put()
            if p.get("quote"):
                src = self.index[p["quote"]]
                put("↳ " + src["no"] + "  " + src["who"].capitalize(), "bold " + AQUA)
                body(src["body"])
                put()
            if p.get("kind") == "summary":
                put("会议纪要", "bold " + AQUA)
                body(p["body"].replace("**", ""), 9)
            related = [x for x in self.posts if x.get("quote") == p["id"]]
            if related:
                put("回应此帖", "bold " + LILAC)
            else:
                related = [x for x in self.posts if x["stage"] == p["stage"] and x != p][-4:]
                put("本轮发言", "bold " + LILAC)
            for x in related:
                put(x["no"] + "  " + x["who"].capitalize(), COLORS.get(x["who"], SUB))
                body(x["body"], 2)
                put()
        while len(lines) < height:
            put()
        return lines[:height]

    def tinted(self, result):
        if not self.theme_index:
            return result
        table = THEMES[self.theme_index][1]
        result.spans = [span._replace(style=recolor(span.style, table)) for span in result.spans]
        return result

    def notice(self, text):
        self.toast = (time.monotonic() + 3, text)
        self.refresh()

    def panel_keys(self):
        if self.panel == "export":
            return [("Enter", "确认保存"), ("Esc", "取消")]
        if self.panel == "help":
            return [("↑↓", "滚动"), ("Esc", "关闭")]
        if self.panel == "usage":
            return [("←→", "轮次"), ("↑↓", "滚动"), ("t", "主题"), ("Esc", "返回")]
        if self.panel == "team":
            return [("←→", "换成员"), ("Enter", "筛选"), ("Esc", "返回")]
        if self.panel == "search":
            return [("↑↓", "选择"), ("Enter", "定位"), ("Esc", "返回")]
        return [
            ("↑↓", "选择"),
            ("Enter", "定位"),
            ("y", "复制"),
            ("a", "复制全部"),
            ("x", "导出"),
            ("Esc", "返回"),
        ]

    def panel_hint(self):
        return {
            "export": ("确认后写入本机", "Esc 取消"),
            "notes": (f"{len(self.notes)} 份纪要", "Enter 返回讨论"),
            "team": ("团队成员", "Enter 查看其发言"),
            "search": (f"{len(self.results())} 项匹配", "支持成员、关键词、#楼层"),
            "usage": ("只读统计 · 本地日志", "— 数据缺失"),
            "help": ("快捷键", "Esc 返回"),
        }[self.panel]

    def results(self):
        return reading.matches(self.timeline, self.query)

    def draw_panel(self, out, w, h):
        titles = {
            "help": "使用帮助    /    KEYS",
            "notes": "会议纪要    /    NOTES",
            "usage": "用量    /    USAGE",
            "team": "团队成员    /    TEAM",
            "export": "导出 Markdown",
            "search": "搜索    /    FIND",
        }
        width = min(w - 2, 96 if self.panel == "notes" else 84)
        inner = width - 6
        body = []
        focus = None

        def add(value="", color=SUB, bg=PANEL):
            body.append(row(width, bg, txt("   ", (value, color))))

        def para(value, color=INK, bg=PANEL):
            for _, line in wrap(value, inner):
                add(line, color, bg)

        if self.panel == "help":
            for key, description in [
                ("↑ ↓ · PgUp PgDn", "滚动时间线    Home 最早    End 最新"),
                ("← →", "上一轮 / 下一轮    [ ] 切换已缓存话题"),
                ("j k · Enter", "选帖 · 查看引用或同串    Esc 返回"),
                ("1 2 3 · r", "成员筛选 · Root 完整记录    0 全部"),
                ("Space · f · b", "暂停跟随 · 专注模式 · 收起侧栏"),
                ("/", "全文、成员、#楼层搜索    支持粘贴"),
                ("d · n · m", "成员详情 · 全部纪要 · 最新纪要"),
                ("y · x", "复制选中内容 · 导出当前话题"),
                ("u · t", "用量 · 切换配色    " + THEMES[self.theme_index][0]),
                ("q", "只退出旁观，不中断任务"),
            ]:
                para(key + "    " + description)
                add()
            para("↻ 表示原成员已再次执行。已同步仅表示面板收到末批，不能证明成员已读。", DIM)
        elif self.panel == "usage":
            for value, style in reading.usage_rows(self.packet, inner, self.round_index):
                para(
                    label(value),
                    {"title": "bold " + LILAC, "strong": "bold " + AQUA, "dim": DIM, **COLORS}.get(
                        style, INK
                    ),
                )
        elif self.panel == "team":
            role = ("root", *NAMES)[self.choice]
            color = COLORS[role]
            status = self.phase if role == "root" else self.status(role)[0]
            posts = [p for p in self.posts if p["who"] == role]
            add(role.capitalize() + "     " + status, "bold " + color)
            para(
                "协调与决策"
                if role == "root"
                else label(self.packet.get("roles", {}).get(role.capitalize(), "本轮未提供分工"))
            )
            add(f"{len(posts)} 帖    ·    {len({p['stage'] for p in posts})} 轮发言", DIM)
            add()
            if role in self.packet.get("metrics", {}).get("returning", []):
                add("↻  原成员已唤回", AQUA)
            add("发言记录", "bold " + LILAC)
            for p in reversed(posts):
                add()
                add(p["no"] + "   " + p["clock"] + "   第 " + str(p["stage"]) + " 轮", color)
                para(p["body"])
        elif self.panel == "notes":
            if not self.notes:
                add("还没有收到会议纪要。")
            for i, p in enumerate(self.notes):
                hot = i == self.choice
                if hot:
                    focus = len(body)
                add(
                    f"{'▸' if hot else ' '} {p['stage']:02}   {p['heading']}",
                    "bold " + (AQUA if hot else LILAC),
                    HOVER if hot else PANEL,
                )
                para(p["body"].replace("**", ""), INK if hot else SUB, HOVER if hot else PANEL)
                add()
        elif self.panel == "search":
            results = self.results()
            if not results:
                para("没有找到对应内容。" if self.query else "输入关键词、成员名或 #楼层号。")
            for i, p in enumerate(results):
                hot = i == self.choice
                if hot:
                    focus = len(body)
                add(
                    ("▸ " if hot else "  ")
                    + p.get("no", "◆")
                    + "   "
                    + p["who"].capitalize()
                    + "    第 "
                    + str(p["stage"])
                    + " 轮    "
                    + p["clock"],
                    "bold " + (AQUA if hot else SUB),
                    HOVER if hot else PANEL,
                )
                line = p["body"].replace("\n", " ")
                pos = max(0, line.casefold().find(self.query.casefold()) - 10)
                add(("…" if pos else "") + line[pos:], INK if hot else SUB, HOVER if hot else PANEL)
        elif self.panel == "export":
            para(
                "保存本次选择的全部纪要。"
                if self.confirm == "notes"
                else "保存当前话题的公开发言和会议纪要。"
            )
            add()
            para("位置  ~/Downloads/Codex Board TUI/", AQUA)
            add()
            para("内容可能含敏感信息。按 Enter 在本机创建新文件，不覆盖任何已有文件。", PEACH)
        top = 2 if h >= 16 else 1
        cap = h - top - 3
        if self.panel == "search":
            out[top + 1] = row(
                w, HOVER, txt(("   /  ", AQUA), (self.query[-max(2, (w - 13) // 2) :] + "▏", INK))
            )
            cap -= 1
        cap = max(1, cap)
        self.max_scroll = max(0, len(body) - cap)
        if focus is not None and self.auto_scroll:
            self.scroll = min(focus, self.max_scroll)
        self.scroll = min(self.max_scroll, max(0, self.scroll))
        indicator = ""
        if self.panel in ("search", "notes"):
            total = len(results) if self.panel == "search" else len(self.notes)
            indicator = f"{min(self.choice + 1, total)} / {total}"
        elif self.panel == "team":
            indicator = f"{self.choice + 1} / {1 + self.packet.get('expected', 3)}"
        elif self.max_scroll:
            indicator = f"{self.scroll + 1}–{min(self.scroll + cap, len(body))} / {len(body)}"
        out[top] = row(
            w,
            BASE,
            txt(("  ◆  " + titles[self.panel], "bold " + AQUA)),
            txt((f"  {indicator}  ", DIM)),
        )
        start = top + 1 + (self.panel == "search")
        for i in range(start, h - 2):
            k = i - start + self.scroll
            line = body[k] if k < len(body) else row(width, PANEL, txt())
            out[i] = row(w, BG, txt(" " * ((w - width) // 2), line))

    def toggle(self, panel):
        self.toast = None
        self.panel = None if self.panel == panel else panel
        if not self.panel and self.follow:
            self.unread = 0
        self.choice = max(0, len(self.notes) - 1) if panel == "notes" else 0
        self.scroll = 0
        self.auto_scroll = True
        self.query = ""
        self.refresh()

    def go(self, mid, remember=False):
        if mid not in self.index:
            return
        if remember:
            self.jump_back.append(
                (self.member, self.thread, self.selected, self.bookmark, self.follow, self.pinned)
            )
        self.panel = self.thread = None
        self.member = "root" if self.index[mid].get("kind") in ("assign", "followup") else None
        self.selected = self.pinned = mid
        self.bookmark = (mid, -1)
        self.follow = False
        self.history.clear()
        self.refresh()

    def chapter(self, i):
        if not self.stages:
            return
        self.go(self.stages[max(0, min(len(self.stages) - 1, i))]["id"])

    def clip(self, value):
        if not value:
            return self.notice("没有可复制的文本")
        try:
            reading.copy_text(value)
            self.notice("已复制到剪贴板")
        except Exception:
            self.notice("剪贴板不可用")

    def modal(self, key, char=None):
        page = self.panel
        if key == "escape" or key == {
            "notes": "n",
            "usage": "u",
            "team": "d",
            "help": "question_mark",
        }.get(page):
            self.toggle(page)
            return
        if page == "export":
            if key == "enter":
                subset = self.notes if self.confirm == "notes" else self.timeline
                self.panel = None
                try:
                    file = reading.export_view(
                        reading.markdown(label(self.packet.get("topic") or "讨论记录"), subset)
                    )
                    self.notice("已保存到 Downloads/Codex Board TUI/" + file.name)
                except OSError:
                    self.notice("不能写入下载目录")
            return
        if key == "t" and page != "search":
            self.change_theme()
        if page == "usage" and key in ("left", "right") and self.stages:
            target = self.round_index - 1 + (1 if key == "right" else -1)
            if 0 <= target < len(self.stages):
                self.chapter(target)
                self.toggle("usage")
            return
        if page == "team":
            if key in ("left", "right"):
                self.choice = (self.choice + (1 if key == "right" else -1)) % (
                    1 + self.packet.get("expected", 3)
                )
                self.scroll = 0
            if key == "enter":
                self.panel = None
                self.handle("r" if self.choice == 0 else str(self.choice))
        if page in ("notes", "search"):
            if page == "search":
                if key == "backspace" or (char and char.isprintable()):
                    self.query = (
                        self.query[:-1] if key == "backspace" else (self.query + char)[:128]
                    )
                    self.choice = self.scroll = 0
                    self.auto_scroll = True
            options = self.notes if page == "notes" else self.results()
            if key in ("up", "down"):
                self.choice = max(
                    0, min(len(options) - 1, self.choice + (1 if key == "down" else -1))
                )
                self.auto_scroll = True
            if options:
                self.choice = min(len(options) - 1, self.choice)
                item = options[self.choice]
                if key == "enter":
                    self.go(item["id"], True)
                elif page == "notes":
                    if key == "y":
                        self.clip(item["body"])
                    if key == "a":
                        self.clip(reading.notes_text(self.notes))
                    if key == "x":
                        self.confirm = "notes"
                        self.toggle("export")
            if key in ("up", "down"):
                return
        if key in ("up", "down", "pageup", "pagedown", "home", "end"):
            self.auto_scroll = False
            self.scroll = max(
                0,
                min(
                    self.max_scroll,
                    self.scroll
                    + {
                        "up": -1,
                        "down": 1,
                        "pageup": -max(1, self.size.height - 8),
                        "pagedown": max(1, self.size.height - 8),
                        "home": -self.max_scroll,
                        "end": self.max_scroll,
                    }[key],
                ),
            )

    def change_theme(self):
        self.theme_index = (self.theme_index + 1) % len(THEMES)
        self.notice("主题 · " + THEMES[self.theme_index][0])

    def render(self):
        w, h = self.size
        if w < 36 or h < 8:
            return txt(("  放大窗口以阅读 · q 退出", PEACH))
        self.hits = {}
        self.shortcuts = {}
        self.quote_hits = {}
        left = (
            max(22, min(34, w // 5 + 1))
            if w >= 104 and not self.focus_mode and not self.hide_sidebar
            else 0
        )
        right = max(34, min(45, w // 4)) if w >= 152 and not self.focus_mode else 0
        area = w - left - right
        self.left, self.area = left, area
        body_h = h - 3
        self.page = body_h - 2
        visible = self.filtered
        if visible and (self.follow or self.selected not in {p["id"] for p in visible}):
            self.selected = visible[-1 if self.follow else 0]["id"]
        self.rows = self.feed(area, visible)
        bottom = max(0, len(self.rows) - self.page)
        if self.follow:
            self.top_line = bottom
        elif self.bookmark:
            indices = [
                i
                for i, (key, off, _) in enumerate(self.rows)
                if key == self.bookmark[0]
                and (off == self.bookmark[1] or (off >= 0 and off < self.bookmark[1]))
            ]
            self.top_line = min(bottom, indices[-1] if indices else 0)
        else:
            self.top_line = 0
        if self.stages:
            if self.follow:
                self.round_index = len(self.stages)
            elif self.pinned in self.index:
                self.round_index = self.index[self.pinned]["stage"]
            elif self.rows:
                self.round_index = self.index[self.rows[self.top_line][0]]["stage"]
            self.round_index = max(1, min(self.round_index, len(self.stages)))
        ended = self.stop is not None
        tone = GREEN if self.packet.get("ok") else PEACH
        status = "● 直播中" if tone == GREEN else "◌ 同步中"
        if ended:
            if self.stalled or not self.packet.get("ok"):
                status, tone = "! 同步未确认", RED
            else:
                status = "✓ 已同步"
        top = txt(
            ("  ◈  ", "bold " + BASE + " on " + LILAC),
            ("  CODEX", "bold " + INK),
            (" BOARD", "bold " + LILAC),
            (" TUI", "bold " + AQUA),
        )
        if w >= 56:
            top.append("    ◆ NATIVE" if self.packet.get("native") else "    ◇ ISOLATED", LILAC)
        if self.round_count and w >= 76:
            top.append(f"     第 {self.round_index} / {self.round_count} 轮", "bold " + AQUA)
            if self.round_index != self.round_count and w >= 94:
                top.append("   回看", PEACH)
        elapsed = int((self.stop or time.monotonic()) - self.begin)
        ribbon = row(
            w,
            BASE,
            top,
            txt(
                (" " + status + " ", "bold " + BASE + " on " + tone),
                (f"   {elapsed // 60:02}:{elapsed % 60:02}  " if w >= 50 else "", SUB),
            ),
        )
        state = "跟随" if self.follow else "回看"
        title = label(
            self.packet.get("topic") or (self.posts[0]["channel"] if self.posts else "等待议题")
        )
        heading = txt(("  议题  ", "bold " + AQUA), (title, "bold " + INK))
        stats = txt(
            (f" {len(self.posts)} 帖   ", SUB), (state + "  ", AQUA if self.follow else PEACH)
        )
        sub = txt(("  " + "─" * (area - 4), LINE))
        if self.stages:
            sub = txt(
                (f"  {self.round_index:02} /   ", LILAC),
                (
                    self.stages[self.round_index - 1]["body"]
                    if len(self.stages) > 1
                    else "首轮讨论",
                    SUB,
                ),
            )
        if self.member or self.thread:
            sub = txt(
                ("  筛选  ", LILAC),
                (self.member.capitalize() if self.member else "同一讨论串", AQUA),
            )
        mid = [
            row(area, BG, heading, stats if heading.cell_len + stats.cell_len <= area else None),
            row(area, BG, sub),
        ]
        for key, off, t in self.rows[self.top_line : self.top_line + self.page]:
            y = len(mid) + 1
            self.hits[y] = key
            if off == -2:
                self.quote_hits[y] = key
            mid.append(t)
        if not visible:
            empty = (
                "此筛选下暂无帖子"
                if self.posts
                else "连接已断开"
                if self.stalled
                else "本场没有帖子"
                if ended
                else "等候第一条消息"
            )
            mid.extend(row(area, BG, txt()) for _ in range(max(0, self.page // 2 - 2)))
            for val, c in [
                ("─  ◇  ─  ◆  ─  ◇  ─", LILAC),
                (empty, INK),
                ("只读旁观 · 关闭窗口不影响讨论", DIM),
            ]:
                mid.append(row(area, BG, txt(" " * max(0, (area - cell_len(val)) // 2), (val, c))))
        while len(mid) < body_h:
            mid.append(row(area, BG, txt()))
        sidebar = self.navigation(left, body_h) if left else []
        detail = self.detail(right, body_h) if right else []
        out = [ribbon] + [
            txt(sidebar[i] if left else "", line, detail[i] if right else "")
            for i, line in enumerate(mid[:body_h])
        ]
        note = (
            "同步未确认"
            if tone == RED
            else "讨论已结束"
            if ended
            else self.phase
            if self.follow
            else "后台收帖"
        )
        if self.round_count > 1 and not self.follow:
            note += f"   ·   最新第 {self.round_count} 轮"
        if self.unread:
            note += f"    ↓ {self.unread} 条新动态"
        selected = self.index.get(self.selected, {})
        hint = (
            "Enter 查看引用"
            if selected.get("quote")
            else "Enter 同串"
            if selected.get("thread")
            else "r 主持记录"
        )
        if self.jump_back or self.member or self.thread:
            hint = "Esc 返回"
        if self.panel:
            self.draw_panel(out, w, h)
            note, hint = self.panel_hint()
        if self.toast and self.toast[0] > time.monotonic():
            note, hint = self.toast[1], ""
        out.append(
            row(
                w,
                HOVER,
                txt(("  " + note, tone if self.follow else PEACH)),
                txt((hint + "  ", SUB)),
            )
        )
        keys = [
            ("↑↓", "浏览"),
            ("←→", "轮次"),
            ("/", "搜索"),
            ("n", "纪要"),
            ("u", "用量"),
            ("d", "成员"),
            ("?", "帮助"),
            ("q", "退出"),
        ]
        if not self.follow:
            keys[0:2] = [("End", "最新"), ("y", "复制"), ("←→", "轮次")]
        if self.panel:
            keys = self.panel_keys()
        footer = txt("  ")
        for key, desc in keys:
            chunk = txt((key, "bold " + AQUA), (" " + desc + "   ", SUB))
            if footer.cell_len + chunk.cell_len > w:
                break
            footer.append(chunk)
        out.append(row(w, BASE, footer))
        return self.tinted(Text("\n").join(out))

    def position(self, offset):
        self.pinned = None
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

    def handle(self, key, char=None):
        if self.panel:
            self.modal(key, char)
            self.refresh()
            return
        self.toast = None
        if key in ("question_mark", "?", "f1", "slash", "/", "n", "u", "d"):
            self.toggle(
                {"slash": "search", "/": "search", "n": "notes", "u": "usage", "d": "team"}.get(
                    key, "help"
                )
            )
        elif key == "b":
            self.hide_sidebar = not self.hide_sidebar
        elif key == "t":
            self.change_theme()
        elif key == "x":
            if self.posts or self.notes:
                self.confirm = "thread"
                self.toggle("export")
        elif key == "y":
            self.clip(self.index.get(self.selected, {}).get("body"))
        elif key in ("left", "right") and self.stages:
            self.chapter(self.round_index - 1 + (1 if key == "right" else -1))
        elif key == "enter" and self.index.get(self.selected, {}).get("quote"):
            self.go(self.index[self.selected]["quote"], True)
        elif key == "escape" and self.jump_back:
            self.member, self.thread, self.selected, self.bookmark, self.follow, self.pinned = (
                self.jump_back.pop()
            )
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
            self.pinned = None
            self.jump_back.clear()
            self.history.clear()
            self.unread = 0
        elif key == "m" and self.summary:
            self.member = self.thread = None
            self.history.clear()
            self.selected = self.pinned = self.summary["id"]
            self.bookmark = (self.selected, -1)
            self.follow = False
            self.unread = 0
        elif key == "r" or (key in ("1", "2", "3") and int(key) <= self.packet.get("expected", 3)):
            self.pinned = None
            self.member = "root" if key == "r" else NAMES[int(key) - 1]
            self.follow = False
            self.thread = self.bookmark = self.selected = None
            self.history.clear()
        elif key in ("j", "k", "tab", "shift+tab"):
            ids = list(dict.fromkeys(r[0] for r in self.rows))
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
        if self.panel:
            return
        elif event.x < self.left:
            if event.y in self.shortcuts:
                shortcut = self.shortcuts[event.y]
                if isinstance(shortcut, int):
                    self.chapter(shortcut)
                else:
                    self.handle(shortcut)
        elif event.x < self.left + self.area and event.y in self.hits:
            if event.y in self.quote_hits:
                self.go(self.index[self.quote_hits[event.y]]["quote"], True)
                return
            self.choose(self.hits[event.y])
            if event.chain >= 2:
                self.handle("enter")

    def on_mouse_scroll_up(self):
        if self.panel:
            self.handle("up")
        else:
            self.position(self.top_line - 3)

    def on_mouse_scroll_down(self):
        if self.panel:
            self.handle("down")
        else:
            self.position(self.top_line + 3)


class Board(App):
    TITLE = "Codex Board TUI"
    BINDINGS = [("ctrl+c", "quit", "退出旁观")]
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
        self.active_slot = 0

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
        self.active_slot = index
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
        # One continuous timeline per topic, independent of the number of turns.
        if not previous or (previous.get("channel"), previous.get("thread_id")) != (
            packet.get("channel"),
            packet.get("thread_id"),
        ):
            if len(self.rounds) == 12:
                self.rounds.pop(0)
                self.round_offset += 1
            self.rounds.append((packet, now, stop))
            self.show_round(len(self.rounds) - 1)
        else:
            begin = self.rounds[-1][1]
            self.rounds[-1] = packet, begin, stop
            if self.active_slot == len(self.rounds) - 1:
                d = self.desk
                if previous.get("stage_id") != packet.get("stage_id"):
                    d.stop = None
                    d.stalled = False
                    if d.follow and not d.panel:
                        d.member = d.thread = d.selected = d.pinned = d.bookmark = None
                d.apply(packet)

    def compose(self) -> ComposeResult:
        yield self.desk

    def on_mount(self):
        if self.token:
            threading.Thread(target=self.receive, daemon=True).start()
        self.set_interval(0.10, self.check_mail)
        self.set_interval(0.24, self.tick)

    def tick(self):
        d = self.desk
        if d.pulse or d.toast or not d.stop:
            now = time.monotonic()
            d.pulse = {k: v for k, v in d.pulse.items() if v > now}
            if d.toast and now > d.toast[0]:
                d.toast = None
            d.refresh()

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
        key = event.key
        if self.desk.panel != "search" and len(key) == 1:
            key = key.lower()
        if not self.desk.panel:
            if key == "q":
                return self.exit()
            if key in ("left_square_bracket", "right_square_bracket"):
                self.show_round(self.active_slot + (1 if key == "right_square_bracket" else -1))
                return
            if key == "end" and self.rounds and self.active_slot != len(self.rounds) - 1:
                self.show_round(len(self.rounds) - 1)
        self.desk.handle(key, event.character)

    def on_paste(self, event):
        if self.desk.panel == "search":
            self.desk.handle("paste", label(event.text))


if __name__ == "__main__":
    # Only adjust the independent terminal process, never the parent environment.
    if sys.stdout.isatty():
        os.environ.pop("NO_COLOR", None)
        os.environ.update(TERM="xterm-256color", COLORTERM="truecolor")
    Board(sys.argv[1]).run()
