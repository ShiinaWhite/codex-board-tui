"""Presentation helpers for the viewer. No access to Codex storage or network."""

import re
from datetime import datetime
from pathlib import Path

REPLY = re.compile(r"^\[reply:([a-zA-Z0-9_-]{1,128})\]\s*", re.I)


def resolve(post, seen):
    """Only exact, earlier messages can be quoted. Being in a thread isn't a reply."""
    match = REPLY.match(post["body"])
    if match:
        target = seen.get(match[1])
        if target and target.get("thread") == post["thread"]:
            post["quote"] = target["id"]
            post["body"] = post["body"][match.end() :]


def matches(items, query):
    term = query.strip().casefold()
    if not term:
        return []
    if re.fullmatch(r"#\d{1,7}", term):
        return [p for p in items if p.get("no") and int(p["no"][1:]) == int(term[1:])]
    return [
        p
        for p in items
        if term in (p["who"] + " " + p.get("target", "") + " " + p["body"]).casefold()
    ]


def notes_text(notes):
    return "\n\n".join(f"第 {p['stage']} 轮 · {p['heading']}\n{p['body']}" for p in notes)


def markdown(title, items):
    # Treat messages as literal text, including links, markup and code fences.
    lines = ["# Codex Board TUI", "", "    " + title, ""]
    for p in items:
        if "kind" in p and p["kind"] != "summary":
            continue
        if p.get("round"):
            tag = "第 %d 轮 · %s Root" % (p["round"], p["no"])
        elif "kind" in p:
            tag = "第 %d 轮 · 会议纪要" % p["stage"]
        else:
            tag = p["no"] + " · " + re.sub(r"[^A-Za-z0-9 _-]", "", p["who"].capitalize())
        if p.get("source_no"):
            tag += " · ↳ " + p["source_no"]
        lines.extend(["## " + tag + " · " + p["clock"], ""])
        lines.extend("    " + line for line in p["body"].split("\n"))
        lines.append("")
    return "\n".join(lines)


def export_view(content, folder=None):
    folder = folder or Path.home() / "Downloads" / "Codex Board TUI"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / ("board-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".md")
    with file.open("x", encoding="utf8", newline="\n") as f:
        f.write(content)
    return file


def copy_text(text):
    import win32clipboard as clip

    clip.OpenClipboard()
    try:
        clip.EmptyClipboard()
        clip.SetClipboardText(text, clip.CF_UNICODETEXT)
    finally:
        clip.CloseClipboard()


def combine(data):
    return tuple(map(sum, zip(*data, strict=True))) if data else None


def count(n):
    return f"{n:,}" if n is not None else "—"


def quota_label(minutes):
    if minutes % 1440 == 0:
        return f"{minutes // 1440} 天"
    if minutes % 60 == 0:
        return f"{minutes // 60} 小时"
    return f"{minutes} 分钟"


def usage_rows(packet, width, selected=None):
    info = packet.get("metrics", {})
    usage = info.get("usage", {})
    stages = packet.get("stages", {})
    current = packet.get("stage_id")
    history = {item["stage"]: item for item in packet.get("usage_history", [])}
    history[current] = dict(usage=usage, expected=packet.get("expected", 3))
    ids = list(stages) or [current]
    number = selected if selected and 0 < selected <= len(ids) else len(ids)
    item = history.get(ids[number - 1], {})
    usage = item.get("usage", {})
    roles = ["root", "east", "west", "north"][: item.get("expected", 3) + 1]

    def line(name, v):
        a, b, c = v or (None, None, None)
        total = sum(v) if v else None
        if width < 60:
            return f"{name:<7} {count(total):>12}"
        return f"{name:<7} {count(a):>11} {count(b):>13} {count(c):>9} {count(total):>13}"

    header = (
        "MEMBER    NEW INPUT        CACHED    OUTPUT         TOTAL"
        if width >= 60
        else "MEMBER         TOTAL"
    )
    yield (f"第 {number} 轮 · 成员用量  /  TOKENS", "title")
    yield (header, "dim")
    for role in roles:
        yield (line(role.capitalize(), usage.get(role)), role)
    total = combine(list(usage.values()))
    yield (line("TOTAL", total), "strong")
    if total:
        a, b, c = total
        if width < 60:
            yield (f"新输入 {a:,}  缓存 {b:,}  输出 {c:,}", "text")
        if a + b:
            ratio = b / (a + b)
            n = max(6, min(32, width - 22))
            full = round(ratio * n)
            yield ("输入缓存  " + "━" * full + "┄" * (n - full) + f"  {ratio:.1%}", "strong")
    yield ("", "dim")
    yield ("各轮合计  /  ROUNDS", "title")
    for i, stage in enumerate(ids, 1):
        v = combine(list(history.get(stage, {}).get("usage", {}).values()))
        yield (
            ("▸ " if i == number else "  ")
            + f"{i:02}   {count(sum(v) if v else None):>12}   "
            + (stages.get(stage) or packet.get("topic") or "本场讨论"),
            "strong" if i == number else "text",
        )
    observed = combine([x for h in history.values() for x in h["usage"].values()])
    yield ("本帖已观测   " + count(sum(observed) if observed else None), "strong")
    host = info.get("host")
    yield ("Root 会话累计（仅主代理）  " + count(sum(host) if host else None), "text")
    yield ("", "dim")
    yield ("共享额度快照  /  ACCOUNT", "title")
    for mins, used in info.get("limits", []):
        yield (f"{quota_label(mins)}窗口    已用 {used:g}%", "text")
    if not info.get("limits"):
        yield ("未收到可用的额度快照", "dim")
    yield ("快照可能滞后。共享额度不代表本帖消耗。", "dim")
    yield ("仅合计已观测的日志增量，缺失项用 — 表示。", "dim")
