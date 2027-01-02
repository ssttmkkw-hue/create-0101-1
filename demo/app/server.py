"""Demo 后端。启动：./run.sh  然后浏览器打开 http://localhost:8770"""
import asyncio
import logging
import re
import time
from collections import deque
from datetime import datetime
from typing import Optional
from urllib.parse import quote, urljoin, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import access, config, content, extras, intent, llm, resources, ui_api, voice, wake as wakeword

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)   # 它会把请求地址写进日志，网关地址不能露出去
log = logging.getLogger("server")
app = FastAPI(title="爸爸的收音机 Demo")
app.mount("/media/library", StaticFiles(directory=config.LIBRARY), name="library")
app.mount("/static", StaticFiles(directory=config.WEB), name="static")
access.install(app)   # 访问码
ui_api.install(app)   # 新界面（项目根目录 ui/）挂在 /app/，界面专用接口在 /api/ui/


@app.on_event("startup")
async def warmup():
    async def loop():  # 后台定时预生成新闻早报：真实 App 里放在每天早上 6 点
        while True:
            try:
                await content.news("综合")
            except Exception as e:  # noqa: BLE001
                log.warning("预生成新闻失败: %s", e)
            await asyncio.sleep(content.NEWS_TTL)
    if config.NEWS_PREWARM:
        asyncio.create_task(loop())


@app.get("/")
async def index():
    return RedirectResponse("/app/") if config.ON_RENDER else FileResponse(config.WEB / "index.html")


@app.get("/api/status")
async def status():
    works = resources.scan_library()
    return {
        "config": config.status(),
        "library": [{"id": w["id"], "label": resources.work_label(w), "category": w["category"], "episodes": len(w["episodes"])}
                    for w in works.values()],
        "stations": [{"id": s["id"], "name": s["name"], "category": s["category"]} for s in resources.stations()],
        "last": resources.load_state().get("last"),
    }


def tts_url(text: str) -> str:
    return "/api/tts?text=" + quote(text)


@app.get("/api/tts")
async def tts(text: str):
    try:
        path = await voice.tts_file(text[:2000])
    except voice.VoiceError as e:
        raise HTTPException(503, str(e)) from e
    return FileResponse(path)


class Command(BaseModel):
    text: str
    current: Optional[dict] = None
    history: list = []          # 刚才的几句对话 [{"q": 他说的, "a": 回答的}]，接着问时听得懂"它""那个"
    name: str = ""              # 收音机现在叫什么名字


async def resolve(name: str, args: dict, current: dict, works: dict) -> dict:
    """把意图变成客户端要执行的动作。返回 {say, action}。"""
    cur = current or {}
    if name == "play_library":
        ep, w = args.get("episode"), works.get(args.get("work_id")) or {}
        if ep and w.get("unit") == "集":  # 网上专辑常把一回拆成上下两集："第三回"按标题里的回数找
            hit = next((e for e in w["episodes"] if resources.episode_no(e.get("name", ""), -1) == int(ep)), None)
            ep = hit["no"] if hit else ep
        item, say = resources.library_item(works, args.get("work_id"), ep, bool(args.get("from_start")))
        return {"say": say, "action": {"type": "play", "item": item} if item else None}
    if name == "play_radio":
        item, say = resources.radio_item(args.get("station_id"))
        return {"say": say, "action": {"type": "play", "item": item} if item else None}
    if name == "play_news":
        topic = args.get("topic") or "综合"
        item = {"kind": "news", "topic": topic, "url": f"/api/news/audio?topic={quote(topic)}",
                "title": f"新闻早报 · {topic}", "start_at": 0, "live": False}
        return {"say": f"好的，为您播报{'今天的' if topic == '综合' else topic}新闻。", "action": {"type": "play", "item": item}}
    if name == "ai_program":
        topic = (args.get("topic") or "").strip()
        item = {"kind": "ai", "topic": topic, "url": f"/api/program/audio?topic={quote(topic)}",
                "title": f"AI 讲堂 · {topic}", "start_at": 0, "live": False}
        return {"say": f"好的，给您讲讲{topic}，稍等一下，我准备准备。", "action": {"type": "play", "item": item}}
    if name == "resume_last":
        st = resources.load_state()
        last = st.get("last")
        if args.get("kind") == "library":
            recent = sorted(((v.get("at", 0), wid) for wid, v in st["works"].items() if wid in works), reverse=True)
            last = {"kind": "library", "work_id": recent[0][1]} if recent else None
        if not last:
            return {"say": "您还没有听过东西呢。可以说：听新闻，或者听评书。", "action": None}
        if last["kind"] == "library":
            item, say = resources.library_item(works, last["work_id"])
        elif last["kind"] == "radio":
            item, say = resources.radio_item(last["station_id"])
        else:
            item, say = {**last, "start_at": last.get("position", 0)}, f"好的，接着听{last['title']}。"
        return {"say": say, "action": {"type": "play", "item": item} if item else None}
    if name == "weather":
        return {"say": await extras.weather(args.get("city") or "", args.get("day") or "今天"), "action": None}
    if name == "news_detail":
        kw = (args.get("keyword") or "").strip()
        item = {"kind": "ai", "topic": kw, "url": f"/api/news/detail/audio?q={quote(kw)}",
                "title": f"新闻细说 · {kw}", "start_at": 0, "live": False}
        return {"say": f"好的，我找找{kw}这条新闻的原文，给您细说说。", "action": {"type": "play", "item": item}}
    if name == "search_radio":
        kw = (args.get("keyword") or "").strip()
        st, n = await extras.search_radio(kw)
        if not st:
            return {"say": f"网上找了{n}个和{kw}有关的台，可惜现在都播不了。换个说法试试？" if n else
                    f"没搜到{kw}的电台。", "action": None}
        item, _ = resources.radio_item(st["id"])
        pre = "" if st.get("exact", True) else f"没有专门的{kw}台，"
        return {"say": f"{pre}给您找到了{st['name']}，这就打开。以后直接说{kw}就行。",
                "action": {"type": "play", "item": item}}
    if name == "reminder":
        say = extras.reminder(args.get("action") or "add", args.get("time") or "", args.get("text") or "",
                              bool(args.get("daily")), int(args.get("in_minutes") or 0))
        return {"say": say, "action": None}
    if name == "search_audio":
        kw = (args.get("keyword") or "").strip()
        wid, n = await extras.search_audio(kw, bool(args.get("latest")))
        if not wid:
            return {"say": f"网上找了{n}个{kw}相关的节目，可惜都播不了。要不听听评书广播？" if n else
                    f"网上也没找到{kw}。要不听听评书广播？", "action": None}
        works = resources.scan_library()
        w = works[wid]
        item, say = resources.library_item(works, wid)
        found = f"在网上找到了《{w['title']}》，一共{len(w['episodes'])}集。"
        who = kw.split()[0] if len(kw.split()) > 1 else ""  # "刘兰芳 杨家将" → 核对播讲人
        if who and who not in ("评书", "相声", "京剧") and who not in w.get("full_name", "") + w.get("publisher", ""):
            found = f"没找到{who}说的版本，找到一个别人讲的《{w['title']}》，一共{len(w['episodes'])}集，先听听看？"
        return {"say": found + say.replace("好的，", ""), "action": {"type": "play", "item": item}}
    if name == "market":
        return {"say": await extras.market(), "action": None}
    if name == "morning_brief":
        item = {"kind": "news", "topic": "综合", "url": "/api/news/audio?topic=%E7%BB%BC%E5%90%88",
                "title": "新闻早报 · 综合", "start_at": 0, "live": False}
        return {"say": await extras.morning_brief(), "action": {"type": "play", "item": item}}
    if name == "control":
        act = args.get("action")
        if act == "repeat":
            return {"say": _last_say.get("say") or "我刚才没说什么。", "action": None}
        if act in ("next", "previous"):
            step = 1 if act == "next" else -1
            if cur.get("kind") == "library":
                ep = resources.neighbor_episode(works, cur["work_id"], cur["episode"], step)
                if ep is None:
                    return {"say": "已经是最后一回了。" if step > 0 else "已经是第一回了。", "action": None}
                item, _ = resources.library_item(works, cur["work_id"], ep)
                return {"say": f"好的，{'下' if step > 0 else '上'}一回，第{ep}回。", "action": {"type": "play", "item": item}}
            if cur.get("kind") == "radio":
                sts = resources.stations()
                ids = [s["id"] for s in sts]
                i = (ids.index(cur["station_id"]) + step) % len(ids) if cur.get("station_id") in ids else 0
                item, say = resources.radio_item(ids[i])
                return {"say": f"换个台，{say.replace('好的，', '')}", "action": {"type": "play", "item": item}}
            return {"say": "现在没有在播放，没法切换。", "action": None}
        words = {"pause": "好的，先暂停。", "resume": "好的，继续。", "stop": "好的，关掉了。",
                 "volume_up": "好的，大声一点。", "volume_down": "好的，小声一点。", "cancel_timer": "好的，定时关闭取消了。"}
        if act == "sleep_timer":
            m = int(args.get("minutes") or 30)
            return {"say": f"好的，{m}分钟后自动关闭。", "action": {"type": "control", "action": act, "minutes": m}}
        return {"say": words.get(act, "好的。"), "action": {"type": "control", "action": act}}
    reply = (args.get("reply") or "").strip() or "这句话我没听明白，您再说一遍？"
    return {"say": reply, "action": None}


_last_say: dict = {}  # "再说一遍"用


@app.post("/api/command")
async def command(cmd: Command):
    t0 = time.time()
    works = resources.scan_library()
    stations = resources.stations()
    name, args, source = await intent.understand(cmd.text, works, stations, cmd.current or {}, cmd.history, cmd.name)
    t1 = time.time()
    out = await resolve(name, args, cmd.current, works)
    if not (name == "control" and args.get("action") == "repeat"):
        _last_say["say"] = out["say"]
    log.info("指令「%s」→ %s %s (%s, %.1fs)", cmd.text, name, args, source, t1 - t0)
    return {"heard": cmd.text, "intent": {"name": name, "args": args, "source": source, "sec": round(t1 - t0, 2)},
            "say": out["say"], "say_url": tts_url(out["say"]), "action": out["action"]}


_asr_log: deque = deque(maxlen=60)


@app.get("/api/ui/mic")
async def mic_log():
    """最近的录音情况：在浏览器里打开，看平板录得到声音没有"""
    return list(_asr_log)


_voice_log: deque = deque(maxlen=30)


@app.get("/api/ui/voice")
async def voice_log():
    """平板自带朗读好不好用：在浏览器里打开看"""
    return list(_voice_log)


@app.post("/api/ui/voice")
async def voice_report(info: dict):
    _voice_log.append({"at": datetime.now(content.CST).strftime("%m-%d %H:%M:%S"),
                       **{k: str(info.get(k, ""))[:40] for k in ("device", "ok", "ms", "chars")}})
    return {"ok": True}


@app.post("/api/asr")
async def asr(request: Request, mic: str = "", peak: float = -1, wake: str = "", called: bool = False):
    """wake=小白：连续对话里等人叫名字。没叫到就只回 wake=false，听到的内容不返回、不记录，也不会交给 AI。
    called=1：手机上已经认出名字了，这里只负责去掉名字，把后面的话还回去。"""
    pcm = await request.body()
    rec = {"at": datetime.now(content.CST).strftime("%m-%d %H:%M:%S"), "mic": mic[:30], "peak": peak, "sec": round(len(pcm) / 32000, 1), "chars": 0}
    _asr_log.append(rec)      # 不记内容，只记音量和字数，看 /api/ui/mic
    if len(pcm) < 3200:
        return {"text": ""}
    t0 = time.time()
    try:
        text = await voice.asr_pcm16k(pcm)
    except voice.VoiceError as e:
        rec["error"] = str(e)[:200]
        raise HTTPException(503, str(e)) from e
    rec["chars"] = len(text)
    if wake:
        rest = wakeword.match(text, wake)
        if called and rest is None:                # 名字被识别成了别的字：很短就当只叫了名字，长就整句交回去
            rest = text if len(text) > 5 else ""
        rec["wake"] = rest is not None
        rec["chars"] = len(rest or "")
        return {"wake": rest is not None, "text": rest or ""}
    log.info("语音识别 %.1f秒音频 → 「%s」(%.1fs)", len(pcm) / 32000, text, time.time() - t0)
    return {"text": text, "sec": round(time.time() - t0, 2)}


@app.get("/api/news/audio")
async def news_audio(topic: str = "综合"):
    try:
        meta = await content.news(topic)
        return FileResponse(await content.audio(meta["script"], "news"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"新闻生成失败: {e}") from e


# …/script 只给文字，由平板自带的朗读来念，不花合成的钱；地址和 …/audio 一一对应
@app.get("/api/news/script")
async def news_script(topic: str = "综合", force: bool = False):
    try:
        return JSONResponse(await content.news(topic, force=force))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"新闻生成失败: {e}") from e


@app.get("/api/program/script")
async def program_script(topic: str):
    try:
        return JSONResponse(await content.program(topic))
    except llm.LLMUnavailable as e:
        raise HTTPException(503, f"AI 讲堂需要配置 DeepSeek 或 Claude: {e}") from e


@app.get("/api/news/detail/script")
async def news_detail_script(q: str):
    return JSONResponse(await extras.news_detail(q))


@app.get("/api/program/audio")
async def program_audio(topic: str):
    try:
        meta = await content.program(topic)
    except llm.LLMUnavailable as e:
        raise HTTPException(503, f"AI 讲堂需要配置 DeepSeek 或 Claude: {e}") from e
    return FileResponse(await content.audio(meta["script"], "ai"))


@app.get("/api/news/detail/audio")
async def news_detail_audio(q: str):
    meta = await extras.news_detail(q)
    return FileResponse(await content.audio(meta["script"], "ai"))


@app.get("/api/reminders/due")
async def reminders_due():
    says = extras.due_reminders()
    return [{"say": s, "say_url": tts_url(s)} for s in says]


class Progress(BaseModel):
    item: dict
    position: float = 0


@app.post("/api/progress")
async def progress(p: Progress):
    if p.item.get("kind") in ("library", "radio", "news", "ai"):
        resources.record_progress(p.item, p.position)
    return {"ok": True}


_hls_client = None
_hls_learned: set = set()  # 合法播放列表里引用到的分片域名（比如喜马拉雅的分片在 xmcdn.com）


def _domain(host) -> str:  # 取主域名，如 ngcdn001.cnr.cn → cnr.cn
    return ".".join((host or "").split(".")[-2:])


@app.get("/api/hls")
async def hls_proxy(u: str):
    """网页 Demo 专用：电台服务器不允许跨域，经本机转发一次。安卓原生播放器不需要这个。
    只转发电台列表里的域名，以及这些电台播放列表引用到的域名。"""
    global _hls_client
    allowed = {_domain(urlparse(s["url"]).hostname) for s in resources.stations()} | _hls_learned
    if not u.startswith(("http://", "https://")) or _domain(urlparse(u).hostname) not in allowed:
        raise HTTPException(403, "只转发电台列表里的地址")
    if _hls_client is None:
        _hls_client = httpx.AsyncClient(timeout=15, follow_redirects=True, headers={"User-Agent": "BabaRadio/1.0 (podcast client)"})
    r = await _hls_client.get(u)
    ctype = r.headers.get("content-type", "")
    if ".m3u8" in u.split("?")[0] or "mpegurl" in ctype.lower() or r.content[:7] == b"#EXTM3U":
        base = str(r.url)

        def wrap(x):
            full = urljoin(base, x)
            _hls_learned.add(_domain(urlparse(full).hostname))
            return "/api/hls?u=" + quote(full, safe="")
        lines = []
        for line in r.text.splitlines():
            st = line.strip()
            if st and not st.startswith("#"):
                lines.append(wrap(st))
            elif 'URI="' in st:
                lines.append(re.sub(r'URI="([^"]+)"', lambda m: f'URI="{wrap(m.group(1))}"', st))
            else:
                lines.append(line)
        return Response("\n".join(lines), media_type="application/vnd.apple.mpegurl",
                        headers={"Cache-Control": "no-cache"})
    return Response(r.content, status_code=r.status_code, media_type=ctype or "video/mp2t")


@app.get("/api/next_episode")
async def next_episode(work_id: str, episode: int, voice: str = ""):
    """voice=system：平板说自己会念，就不给合成地址，外壳会用自带朗读念 say"""
    def url(t):
        return "" if voice == "system" else tts_url(t)
    works = resources.scan_library()
    ep = resources.neighbor_episode(works, work_id, episode, 1)
    if ep is None:
        say = "这部书已经听完了。"
        return {"say": say, "say_url": url(say), "action": None}
    item, _ = resources.library_item(works, work_id, ep)
    say = f"接下来，第{ep}回。"
    return {"say": say, "say_url": url(say), "action": {"type": "play", "item": item}}
