"""班底 · 每天 AI 简报（AIHOT 源）—— 取数 → 成稿 → 存档 → 飞书推送。

**这是运营工具**：只读 AIHOT 公开接口、只发飞书，不改班底业务代码/契约。
放在 `var/ai-briefs/` 下（运行产物目录，不入库）。

用法：
    python var/ai-briefs/brief.py             # 取数 + 成稿 + 存档 + 飞书推送
    python var/ai-briefs/brief.py --no-send   # 只取数成稿，不推送（看效果）
    python var/ai-briefs/brief.py --date 2026-11-08

失败语义（**不许静默**）：
    * AIHOT 拉不到 ⇒ 打印「今日 AIHOT 不可用 + 原因 + 时间」，exit 2，**绝不编新闻**；
    * 飞书发不出去 ⇒ 打印原因 + 存档路径，exit 3。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import gzip
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO = Path(r"G:\Agentwork_v2")
VAR = REPO / "var"
BRIEF_DIR = VAR / "ai-briefs"
RAW_DIR = BRIEF_DIR / "_raw"
CREDENTIALS = Path(r"G:\DSH-Home\.credentials.yaml")
UA = "bandi-brief/1.0 (+local)"
API = "https://aihot.news/api/v1/agent"
TZ = timezone(timedelta(hours=8))
MAX_VISIBLE_CHARS = 600

#: 「跟班底有关」的关键词 → 一句话含义（按顺序取第一个命中）。
BANDI_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("智能体记忆", "agent memory", "记忆"),
        "智能体记忆该「会话里记笔记、离线再整理」——班底的热记忆 + 交接件正是这套分工。",
    ),
    (
        ("多智能体", "multi-agent", "多 agent"),
        "多智能体协作开始被量化——班底的多员工编排可借它的口径衡量协作效果。",
    ),
    (
        ("审批", "approval", "沙箱", "sandbox", "权限"),
        "安全与审批的新案例——班底「危险动作先问人、拒绝零副作用」可据此校准闸门。",
    ),
    (
        ("额度", "quota", "预算", "计费", "价格"),
        "额度与计费在变——班底的 micro-USD 预留→结算契约正需要这种价源口径。",
    ),
    (
        ("agent", "智能体", "工作流", "workflow"),
        "智能体又有新能力——班底应把它收进「工具 + 审批」链路，而不是直接交给模型。",
    ),
)


# ────────────────────────── 取数 ──────────────────────────


def _now() -> datetime:
    return datetime.now(TZ)


def _fetch(path_url: str, name: str, *, retries: int = 1, timeout: int = 20) -> str:
    """拉一个接口；返回 Markdown。失败重试一次，仍失败抛 RuntimeError。"""
    url = API + path_url
    last_error = ""
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": UA,
                    "Accept": "*/*",
                    # AIHOT 自 2026-11-29 起对没有 Accept-Encoding 的请求返回 406。
                    "Accept-Encoding": "gzip, deflate",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                encoding = str(resp.headers.get("Content-Encoding") or "").lower()
                if "gzip" in encoding:
                    raw = gzip.decompress(raw)
                elif "deflate" in encoding:
                    try:
                        raw = zlib.decompress(raw)
                    except zlib.error:
                        raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                body = raw.decode("utf-8", errors="replace")
            RAW_DIR.mkdir(parents=True, exist_ok=True)
            (RAW_DIR / f"{name}.md").write_text(body, encoding="utf-8")
            return body
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(2.0)
    raise RuntimeError(last_error)


def _strip_noise(md: str) -> str:
    """去掉安全边界外的说明与「回答提示」段。"""
    start = md.find("开始］")
    end = md.find("结束］")
    if start != -1 and end != -1:
        md = md[start + 3 : end]
    tip = md.find("## 回答提示")
    if tip != -1:
        md = md[:tip]
    return md


# ────────────────────────── 解析 ──────────────────────────


@dataclass
class Item:
    title: str
    url: str
    meta: str = ""
    body: str = ""
    section: str = ""
    story: str = ""

    @property
    def key(self) -> str:
        """去重键：aihot.news 的 item id（没有就给标题）。"""
        m = re.search(r"/items/([0-9a-z]+)", self.url)
        return m.group(1) if m else self.title


@dataclass
class Daily:
    headline: str = ""
    headline_url: str = ""
    sections: dict[str, list[Item]] = field(default_factory=dict)
    quick: list[Item] = field(default_factory=list)


def parse_latest(md: str) -> list[Item]:
    md = _strip_noise(md)
    items = re.findall(
        r"^\d+\.\s+\[([^\]]+)\]\(([^)]+)\)\s*$([\s\S]*?)(?=^\d+\.\s+|\Z)",
        md,
        re.MULTILINE,
    )
    out: list[Item] = []
    for title, url, block in items:
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip()]
        meta = lines[0] if lines else ""
        body = " ".join(
            ln.removeprefix("摘要：").strip() for ln in lines[1:] if ln.startswith("摘要：")
        )
        out.append(Item(title=title.strip(), url=url.strip(), meta=meta, body=body))
    return out


def parse_hot(md: str) -> list[Item]:
    md = _strip_noise(md)
    out: list[Item] = []
    for m in re.finditer(
        r"^第\s*\d+\s*名：\[([^\]]+)\]\(([^)]+)\)([\s\S]*?)(?=^第\s*\d+\s*名：|\Z)",
        md,
        re.MULTILINE,
    ):
        title, url, block = m.group(1).strip(), m.group(2).strip(), m.group(3)
        story = ""
        sm = re.search(r"来龙去脉：(\S+)", block)
        if sm:
            story = sm.group(1)
        src = re.search(r"信源：([^·\n]+)", block)
        out.append(
            Item(
                title=title,
                url=url,
                meta=(src.group(1).strip() if src else ""),
                story=story,
            )
        )
    return out


def parse_daily(md: str) -> Daily:
    md = _strip_noise(md)
    daily = Daily()
    hm = re.search(r"头条：(.+)", md)
    if hm:
        daily.headline = hm.group(1).strip()
    current = ""
    for line in md.splitlines():
        s = line.strip()
        sec = re.fullmatch(r"【(.+?)】", s)
        if sec:
            current = sec.group(1)
            daily.sections.setdefault(current, [])
            continue
        m = re.match(r"^\d+\.\s+\[([^\]]+)\]\(([^)]+)\)\s*·?\s*(.*)$", s)
        if m:
            item = Item(
                title=m.group(1).strip(),
                url=m.group(2).strip(),
                meta=m.group(3).strip(),
                section=current,
            )
            if current == "快讯":
                daily.quick.append(item)
            else:
                daily.sections.setdefault(current, []).append(item)
            continue
        q = re.match(r"^-\s+\d{2}-\d{2}\s+\d{2}:\d{2}\s+·\s+\[([^\]]+)\]\(([^)]+)\)", s)
        if q:
            daily.quick.append(Item(title=q.group(1).strip(), url=q.group(2).strip()))
    if daily.headline and not daily.headline_url:
        for items in daily.sections.values():
            for it in items:
                if daily.headline[:12] in it.title:
                    daily.headline_url = it.url
                    break
    return daily


# ────────────────────────── 成稿 ──────────────────────────


def _brief_line(it: Item, *, max_title: int = 0) -> str:
    """一条：标题（可点）+ 一句说明（≤1 行）。

    `max_title` > 0 ⇒ 显示时截断标题（列表区省字数；链接仍指向原文）。
    """
    title = it.title if max_title <= 0 or len(it.title) <= max_title else it.title[: max_title - 1] + "…"
    return f"[{title}]({it.url})"


def _visible_len(text: str) -> int:
    """可见字数：链接目标不计（飞书里点标题即可，不显示 URL）。"""
    return len(re.sub(r"\(https?://[^)]+\)", "", text))


def _pick_bandi_relevant(pool: list[Item]) -> str:
    haystack = "\n".join(f"{it.title} {it.body}" for it in pool)
    for keywords, sentence in BANDI_RULES:
        for kw in keywords:
            if kw.lower() in haystack.lower():
                hit = next(
                    (it for it in pool if kw.lower() in f"{it.title} {it.body}".lower()),
                    None,
                )
                if hit is not None:
                    return f"{sentence}（今日对应：{hit.title}）"
    return "今日无"


def compose(
    *,
    today: str,
    latest: list[Item],
    hot: list[Item],
    daily: Daily,
) -> tuple[dict[str, Any], str, str]:
    """返回 (飞书卡片, 存档 Markdown, 纯文本摘要)。可见字数 ≤600。"""
    # 一句话总览：去来源前缀 + 叠两件最热（不编，全是标题）
    head = daily.headline or (latest[0].title if latest else "今日无新增")
    head = re.sub(r"^[^：]{1,10}：", "", head).strip()
    top3 = hot[:3]
    # 一句话只放「最值得知道的那件」；最热三件在下一段，不重复占字数
    overview = head

    used = {it.key for it in top3}
    if daily.headline:
        for items in daily.sections.values():
            for it in items:
                if it.title == daily.headline:
                    used.add(it.key)

    # 先保证五类都露面（模型2 / 产品1 / 行业1 / 论文1），再用「教程」与余量补到 5–8 条
    picks: list[tuple[str, Item]] = []
    plan: tuple[tuple[str, str, int], ...] = (
        ("模型发布/更新", "模型", 2),
        ("产品发布/更新", "产品", 1),
        ("行业动态", "行业", 1),
        ("论文研究", "论文", 1),
    )
    for section, label, quota in plan:
        taken = 0
        for it in daily.sections.get(section, []):
            if taken >= quota:
                break
            if it.key in used:
                continue
            picks.append((label, it))
            used.add(it.key)
            taken += 1
    # 教程优先（分类要齐），再补「动态」
    for it in latest:
        if len(picks) >= 8:
            break
        if it.key in used or "教程" not in it.meta:
            continue
        picks.append(("教程", it))
        used.add(it.key)
    for it in latest:
        if len(picks) >= 8:
            break
        if it.key in used:
            continue
        picks.append(("动态", it))
        used.add(it.key)
    picks = picks[:8]

    bandi = _pick_bandi_relevant(list(hot) + list(latest) + [i for _, i in picks])

    # —— 正文（可见部分）——
    lines: list[str] = [f"**一句话**：{overview}", "", "**🔥 最热 3 件**"]
    for idx, it in enumerate(top3, 1):
        lines.append(f"{idx}. {_brief_line(it)}")
        if it.story:
            lines.append(f"   [来龙去脉]({it.story})")
    lines.append("")
    lines.append("**📌 值得点开**")
    for label, it in picks:
        lines.append(f"· {label}：{_brief_line(it)}")
    lines.append("")
    lines.append(f"**🎯 跟班底有关**：{bandi}")

    body_md = "\n".join(lines)

    # —— 超长保护：逐条砍 picks，再砍来龙去脉 ——
    def build(picks_: list[tuple[str, Item]], include_story: bool) -> str:
        out = [f"**一句话**：{overview}", "", "**🔥 最热 3 件**"]
        for i, it in enumerate(top3, 1):
            out.append(f"{i}. {_brief_line(it)}")
            if include_story and it.story:
                out.append(f"   [来龙去脉]({it.story})")
        out += ["", "**📌 值得点开**"]
        for label, it in picks_:
            out.append(f"· {label}：{_brief_line(it, max_title=28)}")
        out += ["", f"**🎯 跟班底有关**：{bandi}"]
        return "\n".join(out)

    while _visible_len(build(picks, True)) > MAX_VISIBLE_CHARS and len(picks) > 4:
        picks.pop()
    while _visible_len(build(picks, False)) > MAX_VISIBLE_CHARS and len(picks) > 3:
        picks.pop()
    body_md = build(picks, _visible_len(build(picks, True)) <= MAX_VISIBLE_CHARS)
    visible = _visible_len(body_md)

    card: dict[str, Any] = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"班底 AI 简报 · {today[5:]}"},
            "template": "blue",
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": body_md}},
            {"tag": "hr"},
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": f"来源 AIHOT · 内部使用 · {today} 08:30 · 可见 {visible} 字",
                    }
                ],
            },
        ],
    }

    plain = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 \2", body_md)
    archive = f"# 班底 AI 简报 · {today}\n\n来源：AIHOT（https://aihot.news）· 内部使用\n\n{plain}\n"
    return card, archive, plain


# ────────────────────────── 推送 ──────────────────────────


def send_feishu(card: dict[str, Any]) -> str:
    """用班底飞书机器人把卡片发给老大（复用 v2 的 FeishuApi，只读用）。"""
    sys.path.insert(0, str(REPO))
    from v2.touch.config import load_config_with_dir
    from v2.touch.feishu_api import FeishuApi

    config = load_config_with_dir(data_dir=VAR, credentials=CREDENTIALS)
    chats = sorted(config.allowed_chat_ids)
    if not chats:
        raise RuntimeError("var/feishu-allow.json 里没有 allowed_chat_ids")
    api = FeishuApi(config.app_id, config.app_secret)
    return api.send_card(chats[0], card)


def send_feishu_text(text: str) -> str:
    """发一条纯文本给老大（**失败也要报出来**：AIHOT 挂了时用它报原因）。"""
    sys.path.insert(0, str(REPO))
    from v2.touch.config import load_config_with_dir
    from v2.touch.feishu_api import FeishuApi

    config = load_config_with_dir(data_dir=VAR, credentials=CREDENTIALS)
    chats = sorted(config.allowed_chat_ids)
    if not chats:
        raise RuntimeError("var/feishu-allow.json 里没有 allowed_chat_ids")
    api = FeishuApi(config.app_id, config.app_secret)
    return api.send_text(chats[0], text)


# ────────────────────────── 主流程 ──────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="班底 AI 简报（AIHOT 源）")
    parser.add_argument("--no-send", action="store_true", help="只成稿，不推送")
    parser.add_argument("--date", default="", help="存档日期（默认今天，北京时间）")
    parser.add_argument("--force", action="store_true", help="忽略今日已发标记／并发锁，强制再发一次")
    args = parser.parse_args(argv)

    now = _now()
    today = args.date or now.strftime("%Y-%m-%d")
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    BRIEF_DIR.mkdir(parents=True, exist_ok=True)

    # ── 单实例锁（防多个调度器同时跑）──
    # 为什么需要：2026-11-09 排查发现 3 个 cron 任务 + 1 个 loop 脚本同时指向本文件，
    # 08:30 与 22:41 各发出两份简报。调度侧已去重（删掉 3 个 cron 任务），
    # 这里再加一道硬闸：同一时刻只允许一个实例跑，超过 10 分钟的锁视为残留。
    lock_path = BRIEF_DIR / ".brief.lock"
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{os.getpid()} {now.isoformat(timespec='seconds')}".encode())
        os.close(fd)
    except FileExistsError:
        try:
            age_s = now.timestamp() - lock_path.stat().st_mtime
        except OSError:
            age_s = 0
        if age_s < 600 and not args.force:
            print(f"另一个简报实例正在跑（锁 {age_s:.0f}s），本次跳过 —— 避免重复推送")
            return 0
        try:
            lock_path.unlink()
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {now.isoformat(timespec='seconds')}".encode())
            os.close(fd)
        except OSError:
            print("清残留锁失败，本次跳过（避免重复推送）")
            return 0

    import atexit

    def _release_lock() -> None:
        try:
            lock_path.unlink()
        except OSError:
            pass

    atexit.register(_release_lock)

    # ── 今日已发哨兵（防「同一调度器重试/补跑」造成重复）──
    sent_marker = BRIEF_DIR / f".sent-{today}"

    try:
        latest_md = _fetch("/latest?limit=20", f"{today}-latest")
        hot_md = _fetch("/hot?limit=10", f"{today}-hot")
        daily_md = _fetch("/daily", f"{today}-daily")
    except RuntimeError as exc:
        msg = (
            f"班底 AI 简报：今日 AIHOT 不可用（{exc}），"
            f"时间 {now.isoformat(timespec='seconds')}。不编新闻，已停止。"
        )
        print(msg)
        try:
            mid = send_feishu_text(msg)
            print(f"已把失败原因推给老大：message_id={mid}")
        except Exception as send_exc:  # noqa: BLE001 - 推不出去也必须报出来
            print(f"失败原因也推不出去：{type(send_exc).__name__}: {send_exc}")
        return 2

    latest = parse_latest(latest_md)
    hot = parse_hot(hot_md)
    daily = parse_daily(daily_md)
    card, archive, plain = compose(today=today, latest=latest, hot=hot, daily=daily)

    archive_path = BRIEF_DIR / f"{today}.md"
    archive_path.write_text(archive, encoding="utf-8")
    (BRIEF_DIR / f"{today}.card.json").write_text(
        json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"已存档：{archive_path}")

    if args.no_send:
        print("--no-send：未推送")
        print("\n" + plain)
        return 0

    if sent_marker.exists() and not args.force:
        prev = sent_marker.read_text(encoding="utf-8").strip()
        print(f"今日已推送过（标记 {sent_marker.name}：{prev}）⇒ 本次不再重复发送")
        return 0

    try:
        message_id = send_feishu(card)
    except Exception as exc:  # noqa: BLE001 - 推送失败必须报出来
        print(f"飞书推送失败：{type(exc).__name__}: {exc}")
        print(f"存档仍在：{archive_path}")
        return 3
    try:
        sent_marker.write_text(f"{message_id} {now.isoformat(timespec='seconds')}\n", encoding="utf-8")
    except OSError:
        pass
    print(f"已推送飞书：message_id={message_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
