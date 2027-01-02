"""AI 生成的节目：新闻早报、AI 讲堂。生成后缓存成音频。"""
import asyncio
import calendar
import hashlib
import html
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone

import feedparser
import httpx

from . import config, llm, resources, voice

log = logging.getLogger("content")
CST = timezone(timedelta(hours=8))
WEEK = "一二三四五六日"
NEWS_TTL = 3 * 3600  # 新闻稿 3 小时内复用
_jobs: dict = {}  # key → asyncio.Task，避免同一节目被重复生成


def today_text() -> str:
    n = datetime.now(CST)
    return f"{n.year}年{n.month}月{n.day}日，星期{WEEK[n.weekday()]}"


def _clean(s: str) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", "", s or ""))
    return re.sub(r"\s+", " ", s).strip()


async def fetch_news(hours: int = 24, per_feed: int = 12, topic: str = None) -> list:
    feeds = resources.feeds()
    if topic and topic not in ("综合", ""):
        picked = [f for f in feeds if f["topic"] == topic]
        feeds = picked or feeds
    cutoff = time.time() - hours * 3600

    async def one(c, f):
        try:
            r = await c.get(f["url"])
            parsed = feedparser.parse(r.content)
        except Exception as e:  # noqa: BLE001
            log.warning("新闻源失败 %s: %s", f["name"], e)
            return []
        out = []
        for e in parsed.entries:
            t = e.get("published_parsed") or e.get("updated_parsed")
            ts = calendar.timegm(t) if t else time.time()
            if ts < cutoff:
                continue
            out.append({"title": _clean(e.get("title")), "summary": _clean(e.get("summary", ""))[:160],
                        "topic": f["topic"], "ts": ts, "link": e.get("link", "")})
            if len(out) >= per_feed:
                break
        return out

    async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": "BabaRadio/1.0 (podcast client)"}) as c:
        groups = await asyncio.gather(*(one(c, f) for f in feeds))
    seen, items = set(), []
    for it in sorted((x for g in groups for x in g), key=lambda x: -x["ts"]):
        k = it["title"][:18]
        if k and k not in seen:
            seen.add(k)
            items.append(it)
    return items


NEWS_SYSTEM = (
    "你是一位亲切稳重的广播电台新闻主播，听众是一位六七十岁的老人，他眼睛不好，只能用耳朵听。"
    "你写的稿子会直接交给语音合成念出来。"
)


def news_prompt(items: list, topic: str) -> str:
    lines = "\n".join(f"- [{x['topic']}] {x['title']}：{x['summary']}" for x in items[:60])
    focus = f"本期重点是「{topic}」新闻。" if topic and topic != "综合" else "时政、民生、国际、经济、健康、体育都照顾到，老百姓关心的优先。"
    return f"""今天是{today_text()}。下面是过去24小时的新闻素材：
{lines}

请写一篇约1000字的新闻口播稿：
1. 开头简短问候，报出日期和星期。
2. 挑选8到10条最重要的新闻。{focus}
3. 每条用两三句大白话讲清楚是什么事、和老百姓有什么关系；数字要好念，比如"百分之五"而不是"5%"。
4. 条与条之间用自然的过渡，比如"再来看一条国际消息"。
5. 结尾简短道别，提醒注意身体。
6. 只能使用上面素材里的信息，不要编造任何细节。
7. 只输出要念出来的正文：不要标题、编号、星号、括号说明或任何格式符号。"""


def fallback_news_script(items: list) -> str:
    parts = [f"您好，今天是{today_text()}。下面为您播报最新新闻。"]
    for i, x in enumerate(items[:8]):
        parts.append(f"{'第一条' if i == 0 else '下一条'}，{x['title']}。{x['summary'][:80]}")
    parts.append("以上就是今天的新闻。（提示：还没有配置 AI，所以只是简单念标题。）")
    return "\n".join(parts)


async def _make_news(topic: str) -> dict:
    t0 = time.time()
    items = await fetch_news(topic=topic)
    if not items:
        raise RuntimeError("没有抓到新闻，可能是网络问题")
    try:
        script = await llm.write(NEWS_SYSTEM, news_prompt(items, topic))
        writer = config.status()["writer"]
    except llm.LLMUnavailable as e:
        log.warning("AI 写稿不可用，用模板: %s", e)
        script, writer = fallback_news_script(items), "模板"
    t1 = time.time()
    meta = {"topic": topic, "script": script, "made_at": time.time(), "writer": writer,
            "news_count": len(items), "write_sec": round(t1 - t0, 1)}
    (config.CACHE / "news" / f"latest_{topic}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    log.info("新闻早报生成完毕: %s", {k: v for k, v in meta.items() if k != "script"})
    return meta


async def audio(script: str, folder: str):
    """稿子合成成音频文件（要花钱）。平板自带朗读能用时走不到这里；听的人中途走开也合成完，免得白花。"""
    key = f"audio:{folder}:{hash(script)}"
    if key not in _jobs or _jobs[key].done():
        _jobs[key] = asyncio.create_task(voice.tts_file(script, config.CACHE / folder))
    return await asyncio.shield(_jobs[key])


async def news(topic: str = "综合", force: bool = False) -> dict:
    topic = topic or "综合"
    f = config.CACHE / "news" / f"latest_{topic}.json"
    if not force and f.exists():
        meta = json.loads(f.read_text("utf-8"))
        if time.time() - meta["made_at"] < NEWS_TTL:
            return meta
    key = f"news:{topic}"
    if key not in _jobs or _jobs[key].done():
        _jobs[key] = asyncio.create_task(_make_news(topic))
    return await asyncio.shield(_jobs[key])


# ───────────── AI 讲堂 ─────────────
PROGRAM_SYSTEM = (
    "你是一位很会讲故事的广播节目主讲人，风格像评书和广播讲座，听众是一位喜欢历史和评书的老人，只能用耳朵听。"
    "你写的稿子会直接交给语音合成念出来。"
)


async def _make_program(topic: str, key: str) -> dict:
    prompt = f"""请就「{topic}」讲一期大约五分钟（约1200字）的音频节目。
要求：口语化、有故事性、有起承转合；史实要准确，拿不准的细节就不讲；
开头一句话点题，结尾一句话总结；
涉及健康的，只讲公认的常识，不说用药剂量，提醒身体不舒服要听医生的；
只输出要念出来的正文，不要标题、编号、星号、括号或任何格式符号。"""
    script = await llm.write(PROGRAM_SYSTEM, prompt)
    meta = {"topic": topic, "script": script, "made_at": time.time()}
    (config.CACHE / "ai" / f"{key}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    return meta


async def program(topic: str) -> dict:
    key = hashlib.md5(topic.encode()).hexdigest()[:12]
    f = config.CACHE / "ai" / f"{key}.json"
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    jk = f"ai:{key}"
    if jk not in _jobs or _jobs[jk].done():
        _jobs[jk] = asyncio.create_task(_make_program(topic, key))
    return await asyncio.shield(_jobs[jk])
