"""扩展功能：天气、新闻追问、在线搜电台、定时提醒、早间节目。"""
import asyncio
import hashlib
import html
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta

import httpx

from . import config, content, llm, resources, voice

log = logging.getLogger("extras")
UA = {"User-Agent": "BabaRadio/1.0 (podcast client)"}


def cn_num(n: float) -> str:
    """温度念法：-7 → 零下7。"""
    n = round(n)
    return f"零下{-n}" if n < 0 else str(n)


# ───────────── 天气（Open-Meteo，免 key）─────────────
WMO = {0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "有雾", 48: "有雾", 51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
       56: "冻雨", 57: "冻雨", 61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨", 71: "小雪", 73: "中雪",
       75: "大雪", 77: "小雪", 80: "阵雨", 81: "阵雨", 82: "大阵雨", 85: "阵雪", 86: "大阵雪", 95: "雷阵雨",
       96: "雷阵雨加冰雹", 99: "雷阵雨加冰雹"}
DAYS = {"今天": 0, "明天": 1, "后天": 2}
_geo_cache: dict = {}


async def _geocode(c, city: str):
    if city in _geo_cache:
        return _geo_cache[city]
    r = await c.get("https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": city, "language": "zh", "count": 5})
    res = [x for x in (r.json().get("results") or []) if x.get("country_code") == "CN"] or r.json().get("results")
    if not res:
        return None
    g = res[0]
    _geo_cache[city] = g
    return g


async def weather(city: str = "", day: str = "今天") -> str:
    city = (city or config.HOME_CITY).strip()
    di = DAYS.get(day, 0)
    try:
        async with httpx.AsyncClient(timeout=10, headers=UA) as c:
            g = await _geocode(c, city)
            if not g:
                return f"没查到{city}这个地方的天气，您再说一下城市名？"
            r = await c.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": g["latitude"], "longitude": g["longitude"], "timezone": "Asia/Shanghai", "forecast_days": 3,
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
            })
            d = r.json()["daily"]
    except Exception as e:  # noqa: BLE001
        log.warning("天气查询失败: %r", e)
        return "天气暂时查不到，可能是网络不好，等会儿再试试。"
    code, hi, lo = d["weather_code"][di], d["temperature_2m_max"][di], d["temperature_2m_min"][di]
    rain, wind = d["precipitation_probability_max"][di] or 0, d["wind_speed_10m_max"][di] or 0
    name = g["name"].removesuffix("市") if hasattr(str, "removesuffix") else g["name"]
    s = f"{name}{day}{WMO.get(code, '天气多变')}，最低{cn_num(lo)}度，最高{cn_num(hi)}度"
    s += "，风比较大" if wind >= 30 else ("，有点风" if wind >= 20 else "，风不大")
    s += "。"
    tips = []
    if lo <= -5:
        tips.append("早晚特别冷，出门戴好帽子、围巾和手套")
    elif lo <= 5:
        tips.append("早晚凉，出门多穿一件")
    if hi >= 33:
        tips.append("中午别出门，多喝水")
    if rain >= 50 or code in (61, 63, 65, 80, 81, 82, 95, 96, 99):
        tips.append("可能下雨，出门带把伞")
    if code in (66, 67, 56, 57, 71, 73, 75, 85, 86):
        tips.append("路面可能湿滑，走路慢一点")
    if hi - lo >= 12:
        tips.append("早晚温差大，注意添减衣服")
    if tips:
        s += "；".join(tips) + "。"
    return s


# ───────────── 新闻追问：找到原文，细说一条 ─────────────
def _score(q: str, text: str) -> int:
    q = re.sub(r"[的了吗呢吧啊那个这个刚才再说说细点详细新闻一条]", "", q)
    return sum(1 for ch in set(q) if ch in text) + sum(3 for i in range(len(q) - 1) if q[i:i + 2] in text)


async def _article_text(url: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=12, headers=UA, follow_redirects=True) as c:
            t = (await c.get(url)).text
    except Exception as e:  # noqa: BLE001
        log.warning("原文抓取失败 %s: %r", url, e)
        return ""
    i = t.find('class="left_zw"')  # 中新网正文区；其他站点退化为全页 <p>
    body = t[i:i + 80000] if i >= 0 else t
    ps = [html.unescape(re.sub(r"<[^>]+>", "", p)).strip() for p in re.findall(r"<p[^>]*>(.*?)</p>", body, re.S)]
    return "\n".join(p for p in ps if len(p) >= 15)[:3500]


DETAIL_SYSTEM = content.NEWS_SYSTEM


async def _make_detail(query: str, key: str) -> dict:
    items = await content.fetch_news(hours=48, per_feed=30)
    best = max(items, key=lambda x: _score(query, x["title"] + x["summary"]), default=None)
    if not best or _score(query, best["title"] + best["summary"]) < 4:
        script = f"抱歉，最近的新闻里没找到和{query}有关的消息。"
    else:
        body = await _article_text(best.get("link", "")) or best["summary"]
        prompt = f"""老人刚听完新闻早报，想详细了解这一条：「{best['title']}」。
下面是这条新闻的原文：
{body}

请写一段约400字的口播，把这件事细细讲清楚：前因后果、关键数字、和老百姓有什么关系。
只能用原文里的信息，原文没说的不要补充。开头直接说"咱们细说一下……"。
只输出要念的正文，不要标题、编号或任何格式符号。"""
        try:
            script = await llm.write(DETAIL_SYSTEM, prompt)
        except llm.LLMUnavailable:
            script = f"{best['title']}。{body[:400]}"
    path = await voice.tts_file(script, config.CACHE / "ai")
    meta = {"query": query, "title": best["title"] if best else "", "script": script, "file": path.name,
            "made_at": time.time()}
    (config.CACHE / "ai" / f"{key}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    return meta


async def news_detail(query: str) -> dict:
    key = "d_" + hashlib.md5(f"{query}{datetime.now(content.CST):%Y%m%d}".encode()).hexdigest()[:12]
    f = config.CACHE / "ai" / f"{key}.json"
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    jk = f"detail:{key}"
    if jk not in content._jobs or content._jobs[jk].done():
        content._jobs[jk] = asyncio.create_task(_make_detail(query, key))
    return await asyncio.shield(content._jobs[jk])


# ───────────── 在线搜电台（radio-browser 开放目录）─────────────
FOUND = config.DATA / "found_stations.json"
# 电台目录里很少按剧种起名，多是"某省戏曲广播"：按剧种的老家依次退一步
GENRE_FALLBACK = {
    "豫剧": ["豫剧", "河南戏曲", "戏曲"], "曲剧": ["河南戏曲", "戏曲"], "黄梅戏": ["黄梅戏", "安徽戏曲", "戏曲"],
    "京剧": ["京剧", "戏曲"], "评剧": ["评剧", "廊坊戏曲", "戏曲"], "河北梆子": ["廊坊戏曲", "戏曲"],
    "越剧": ["越剧", "戏曲"], "沪剧": ["上海戏剧曲艺", "戏曲"], "秦腔": ["秦腔", "陕西戏曲", "戏曲"],
    "二人转": ["二人转", "戏曲"], "粤剧": ["粤剧", "戏曲"], "相声": ["相声", "曲艺"], "小品": ["曲艺", "相声"],
}


def found_stations() -> list:
    return json.loads(FOUND.read_text("utf-8")) if FOUND.exists() else []


async def _stream_ok(c, url: str) -> bool:
    """真拉一点数据，确认能播（目录里不少地址已经失效）。"""
    try:
        async with c.stream("GET", url) as r:
            if r.status_code != 200:
                return False
            buf = b""
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > 2048:
                    break
        if buf[:7] == b"#EXTM3U":
            text = buf.decode("utf-8", "ignore")
            seg = next((ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")), None)
            if not seg:
                return False
            from urllib.parse import urljoin
            return await _stream_ok(c, urljoin(str(r.url), seg)) if ".m3u8" in seg else True
        return len(buf) > 1024
    except Exception:  # noqa: BLE001
        return False


async def search_radio(keyword: str):
    """返回 (station, 候选数)。找到能播的就存进 found_stations.json，以后可以直接点名。"""
    kw = keyword.strip()
    for s in resources.stations():
        if kw and (kw in s["name"] or any(kw in a for a in s.get("aliases", []))):
            return s, 1
    variants = GENRE_FALLBACK.get(kw) or [kw, kw.removesuffix("广播"), kw.removesuffix("台"), kw.removesuffix("电台")]
    seen, n_total = set(), 0
    async with httpx.AsyncClient(timeout=8, headers=UA, follow_redirects=True) as c:
        for v in dict.fromkeys(x for x in variants if x):
            cands = []
            for field in ("name", "tag"):
                try:
                    r = await c.get("https://de1.api.radio-browser.info/json/stations/search", params={
                        field: v, "countrycode": "CN", "hidebroken": "true", "limit": 10,
                        "order": "clickcount", "reverse": "true"})
                    for s in r.json():
                        u = s.get("url_resolved") or s.get("url")
                        if u and u not in seen:
                            seen.add(u)
                            cands.append({"name": s["name"].strip(), "url": u})
                except Exception as e:  # noqa: BLE001
                    log.warning("电台搜索失败: %r", e)
            n_total += len(cands)
            oks = await asyncio.gather(*(_stream_ok(c, x["url"]) for x in cands[:8]))  # 并发验证，省时间
            cand = next((x for x, ok in zip(cands, oks) if ok), None)
            if cand:
                st = {"id": "f_" + hashlib.md5(cand["url"].encode()).hexdigest()[:6], "name": cand["name"],
                      "aliases": [kw], "category": "搜到的", "url": cand["url"], "exact": v == kw}
                found = [x for x in found_stations() if x["id"] != st["id"]]
                FOUND.write_text(json.dumps(found + [st], ensure_ascii=False, indent=2), "utf-8")
                return st, n_total
    return None, n_total


# ───────────── 定时提醒 ─────────────
REMIND = config.DATA / "reminders.json"


def reminders() -> list:
    return json.loads(REMIND.read_text("utf-8")) if REMIND.exists() else []


def _save_reminders(rs: list):
    REMIND.write_text(json.dumps(rs, ensure_ascii=False, indent=2), "utf-8")


def _hm(t: str):
    m = re.match(r"^\s*(\d{1,2})[:：](\d{2})\s*$", t or "")
    return (int(m.group(1)), int(m.group(2))) if m and int(m.group(1)) < 24 and int(m.group(2)) < 60 else None


def _speak_time(h: int, m: int) -> str:
    seg = "凌晨" if h < 6 else "早上" if h < 9 else "上午" if h < 12 else "中午" if h < 14 else "下午" if h < 18 else "晚上"
    hh = h if h <= 12 else h - 12
    return f"{seg}{hh}点" + ("" if m == 0 else "半" if m == 30 else f"{m}分")


def reminder(action: str, time_: str = "", text: str = "", daily: bool = False, in_minutes: int = 0) -> str:
    rs = reminders()
    now = datetime.now(content.CST)
    if action == "list":
        if not rs:
            return "现在没有设提醒。"
        return "您设了这些提醒：" + "；".join(
            f"{'每天' if r['daily'] else ''}{_speak_time(*_hm(r['time']))}，{r['text']}" for r in rs) + "。"
    if action == "clear":
        _save_reminders([])
        return "好的，提醒都取消了。"
    if in_minutes:
        at = now + timedelta(minutes=int(in_minutes))
        hm = (at.hour, at.minute)
    else:
        hm = _hm(time_)
    if not hm:
        return "几点提醒您？您说个时间，比如早上八点。"
    text = (text or "到时间了").strip()
    first = now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    if first <= now:
        first += timedelta(days=1)
    rs.append({"id": uuid.uuid4().hex[:8], "time": f"{hm[0]:02d}:{hm[1]:02d}", "text": text, "daily": bool(daily),
               "next": first.timestamp()})
    _save_reminders(rs)
    when = f"{int(in_minutes)}分钟后" if in_minutes else (
        ("每天" if daily else ("今天" if first.date() == now.date() else "明天")) + _speak_time(*hm))
    return f"好的，{when}提醒您{text}。"


def due_reminders(grace: int = 0) -> list:
    """到点的提醒（10 分钟内的才念，过期太久的直接顺延）。"""
    rs, now, out = reminders(), time.time(), []
    changed = False
    for r in rs:
        if r["next"] <= now - grace:   # grace：平板自己会响，服务器晚一点再翻篇，免得抢在平板前面删掉
            if now - r["next"] < 600 and r.get("enabled", True):   # 在提醒页关掉的不念
                out.append(f"提醒您：{r['text']}。")
            r["next"] = r["next"] + 86400 if r["daily"] else None
            changed = True
    if changed:
        _save_reminders([r for r in rs if r["next"]])
    return out


# ───────────── 早间节目 ─────────────
def greeting() -> str:
    h = datetime.now(content.CST).hour
    return "早上好" if h < 9 else "上午好" if h < 12 else "中午好" if h < 14 else "下午好" if h < 18 else "晚上好"


async def morning_brief() -> str:
    w = await weather()
    return f"{greeting()}！今天是{content.today_text()}。{w}下面为您播报今天的新闻。"


# ───────────── 网上点播：公开播客目录（Apple Podcasts 搜索 + 各平台公开 RSS）─────────────
# 找到能播的专辑后存进 data/podcasts.json，并入"音频库"：续播、下一回、点名播放都和本地作品一样。
PODCASTS = config.DATA / "podcasts.json"
APP_UA = {"User-Agent": "BabaRadio/0.1 (podcast client)"}  # 如实表明身份，不冒充浏览器
_KID = re.compile(r"儿童|少儿|萌趣|宝宝|童话|亲子")


def podcasts() -> list:
    return json.loads(PODCASTS.read_text("utf-8")) if PODCASTS.exists() else []


def _enclosure(e) -> str:
    return next((l.href for l in e.get("links", []) if l.get("rel") == "enclosure"), "")


def _order_episodes(entries: list) -> list:
    """连载类按"第几回"排：feed 顺序可能是新的在前，也可能相反。"""
    import calendar
    eps = [{"title": e.get("title", "").strip(), "url": _enclosure(e),
            "ts": calendar.timegm(e["published_parsed"]) if e.get("published_parsed") else None} for e in entries]
    eps = [x for x in eps if x["url"]]
    if len(eps) >= 2:
        nos = [resources.episode_no(x["title"], -1) for x in eps]
        numbered = sum(n > 0 for n in nos) >= 0.8 * len(eps)
        if numbered and nos[0] > nos[-1]:  # 标题里有集数，新的在前 → 倒过来
            eps.reverse()
        elif not numbered and all(x["ts"] for x in eps):  # 没有集数：按发布时间从早到晚
            eps.sort(key=lambda x: x["ts"])
        elif not numbered:
            eps.reverse()
    return [{"no": i + 1, "url": x["url"], "name": x["title"]} for i, x in enumerate(eps)]


async def search_audio(keyword: str, latest: bool = False):
    """返回 (work_id 或 None, 搜到的候选数)。"""
    import feedparser
    kw = keyword.strip()
    for p in sorted(podcasts(), key=lambda p: not p.get("curated")):  # 精选版优先，其次之前找到过的
        if kw in p["title"] or kw in p.get("keyword", "") or any(a in kw for a in p.get("aliases", [])):
            return p["id"], 1
    cands, seen = [], set()
    # 关键词太长搜不到时退一步：去掉"评书/相声"等字样、只留作品名
    plain = re.sub(r"评书|相声|有声书|小说|全集|节目", "", kw).strip()
    variants = list(dict.fromkeys(x for x in [kw, plain, plain.split()[-1] if plain.split() else ""] if x))
    async with httpx.AsyncClient(timeout=12, headers=APP_UA, follow_redirects=True) as c:
        async def itunes(term, cc):
            try:
                r = await c.get("https://itunes.apple.com/search",
                                params={"term": term, "media": "podcast", "country": cc, "limit": 15})
                return r.json().get("results", [])
            except Exception as e:  # noqa: BLE001
                log.warning("播客搜索失败(%s): %r", cc, e)
                return []
        groups = []
        for term in variants:
            groups = await asyncio.gather(*(itunes(term, cc) for cc in ("cn", "us", "hk")))
            if any(groups):
                kw_used = term
                break
        kw = locals().get("kw_used", kw)
        for group in groups:
            for r in group:
                fu = r.get("feedUrl")
                if fu and fu not in seen:
                    seen.add(fu)
                    name = r.get("collectionName", "")
                    score = (10 if kw in name else sum(ch in name for ch in kw)) + min(r.get("trackCount") or 0, 300) / 100
                    if _KID.search(name) and not _KID.search(kw):
                        score -= 8
                    cands.append((score, name, r.get("artistName", ""), fu))
        cands.sort(reverse=True)

        async def check(cand):
            _, name, artist, fu = cand
            try:
                f = feedparser.parse((await c.get(fu)).content)
            except Exception:  # noqa: BLE001
                return None
            eps = _order_episodes(f.entries)
            if not eps or not await _stream_ok(c, eps[-1 if latest else 0]["url"]):
                return None
            return name, artist, fu, eps
        results = await asyncio.gather(*(check(x) for x in cands[:6]))
    hit = next((x for x in results if x), None)
    if not hit:
        return None, len(cands)
    name, artist, fu, eps = hit
    wid = "p_" + hashlib.md5(fu.encode()).hexdigest()[:6]
    title = re.sub(r"【[^】]*】|\[[^\]]*\]", "", name)
    title = re.split(r"[|｜丨]", title)[0].strip(" 《》") or name
    album = {"id": wid, "title": title, "full_name": name, "author": "", "publisher": artist, "keyword": kw,
             "feed": fu, "latest": latest, "category": "网上", "unit": "集", "episodes": eps, "updated": time.time()}
    others = [p for p in podcasts() if p["id"] != wid]
    PODCASTS.write_text(json.dumps(others + [album], ensure_ascii=False, indent=1), "utf-8")
    return wid, len(cands)


# ───────────── 股市大盘（腾讯行情公开接口，只报数，不做建议）─────────────
async def market() -> str:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            raw = (await c.get("https://qt.gtimg.cn/q=sh000001,sz399001,sz399006")).content.decode("gbk", "ignore")
    except Exception as e:  # noqa: BLE001
        log.warning("行情失败: %r", e)
        return "行情暂时查不到，等会儿再试试。"
    parts, when = [], ""
    for line in raw.strip().split(";"):
        f = line.split("~")
        if len(f) < 33:
            continue
        name, price, chg, pct = f[1], float(f[3]), float(f[31]), float(f[32])
        when = when or f[30]
        verb = "涨" if chg > 0 else "跌" if chg < 0 else "平"
        parts.append(f"{name}{round(price)}点，{verb}了{abs(round(chg))}点" + (
            f"，幅度百分之{abs(pct):.2f}".replace(".", "点") if chg else ""))
    if not parts:
        return "行情暂时查不到。"
    day = datetime.strptime(when[:8], "%Y%m%d") if when else None
    today = datetime.now(content.CST).date()
    head = "今天" if day and day.date() == today else (f"{day.month}月{day.day}日收盘" if day else "")
    return f"{head}，" + "；".join(parts) + "。这些只是行情数字，买卖还得您自己拿主意。"
