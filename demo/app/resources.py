"""资源层：本地音频库、广播电台、播放进度。"""
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import quote

from . import config

AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".wma"}
CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn2int(s: str) -> int:
    """'十二'→12, '一百零五'→105, '35'→35"""
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in CN_NUM:
            cur = CN_NUM[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
    return total + cur


def episode_no(filename: str, fallback: int) -> int:
    m = re.search(r"第\s*([0-9零一二两三四五六七八九十百]+)\s*[回集章讲期]", filename)
    if m:
        return cn2int(m.group(1)) or fallback
    m = re.search(r"(\d+)", filename)
    return int(m.group(1)) if m else fallback


# ───────────── 本地音频库 ─────────────
# 目录约定：library/<分类>/<作者>/<作品>/<每一回的音频>
#          或 library/<分类>/<作品>/<每一回的音频>


def scan_library() -> dict:
    works = {}
    f = config.LIBRARY / "samples.txt"      # 只有十几秒的样例，换成真节目后从这里删掉那一行
    samples = set(f.read_text("utf-8").split()) if f.exists() else set()
    if not config.LIBRARY.exists():
        return works
    for d in sorted(p for p in config.LIBRARY.rglob("*") if p.is_dir()):
        files = [f for f in d.iterdir() if f.is_file() and f.suffix.lower() in AUDIO_EXT]
        if not files:
            continue
        rel = d.relative_to(config.LIBRARY).parts
        category = rel[0] if len(rel) >= 2 else "其他"
        author = rel[1] if len(rel) >= 3 else ""
        title = rel[-1]
        eps = sorted(((episode_no(f.stem, i + 1), f) for i, f in enumerate(sorted(files))), key=lambda x: x[0])
        wid = hashlib.md5("/".join(rel).encode()).hexdigest()[:8]
        works[wid] = {
            "id": wid, "sample": "/".join(rel) in samples, "category": category, "author": author, "title": title,
            "episodes": [{"no": n, "file": str(f.relative_to(config.LIBRARY))} for n, f in eps],
        }
    works.update(online_works())
    return works


def online_works() -> dict:
    """网上找到的播客专辑（extras.search_audio 存的），和本地作品同样对待。"""
    f = config.DATA / "podcasts.json"
    if not f.exists():
        return {}
    # 蜻蜓的地址写的是 http，网页里会被浏览器拦下；它也支持 https
    return {p["id"]: p for p in json.loads(f.read_text("utf-8").replace("http://vohwod-client-sign.qtfm.cn", "https://vohwod-client-sign.qtfm.cn"))}


def episode_url(rel_file: str) -> str:
    return "/media/library/" + quote(rel_file)


def work_label(w: dict) -> str:
    name = f"{w['author']}《{w['title']}》" if w["author"] else f"《{w['title']}》"
    return name + "（样例）" if w.get("sample") else name


# ───────────── 广播电台 ─────────────


def stations() -> list:
    base = json.loads((config.SEED / "stations.json").read_text("utf-8"))
    found = config.DATA / "found_stations.json"  # 语音搜到并验证过能播的电台
    return base + (json.loads(found.read_text("utf-8")) if found.exists() else [])


def feeds() -> list:
    return json.loads((config.SEED / "feeds.json").read_text("utf-8"))


# ───────────── 播放进度 ─────────────
STATE_FILE = config.DATA / "state.json"


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text("utf-8"))
        except json.JSONDecodeError:
            pass
    return {"works": {}, "last": None}


def save_state(st: dict):
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), "utf-8")


def record_progress(item: dict, position: float):
    st = load_state()
    if item.get("kind") == "library":
        st["works"][item["work_id"]] = {"episode": item["episode"], "position": round(position, 1), "at": time.time()}
    st["last"] = {**item, "position": round(position, 1), "at": time.time()}
    save_state(st)


# ───────────── 组装可播放条目 ─────────────


def library_item(works: dict, wid: str, episode: int = None, from_start: bool = False):
    """返回 (item, 播报语)。episode 为空 → 从上次进度续播。"""
    w = works.get(wid)
    if not w:
        return None, "没找到这部作品"
    st = load_state()["works"].get(wid)
    position = 0.0
    if episode is None and not from_start and st:
        episode, position = st["episode"], st.get("position", 0)
        resumed = True
    else:
        resumed = False
    episode = episode or w["episodes"][-1 if w.get("latest") else 0]["no"]
    ep = next((e for e in w["episodes"] if e["no"] == episode), None)
    if not ep:
        last = w["episodes"][-1]["no"]
        return None, f"{work_label(w)}一共只有{last}回，没有第{episode}回"
    item = {
        "kind": "library", "work_id": wid, "episode": episode, "url": ep.get("url") or episode_url(ep["file"]),
        "title": (f"{work_label(w)} 第{episode}{w.get('unit', '回')}"
                  + (f"：{ep['name'][:30]}" if ep.get("name") else "")), "start_at": position, "live": False,
    }
    if resumed and position > 5:
        say = f"好的，接着上次的{work_label(w)}第{episode}{w.get('unit', '回')}，从{int(position // 60)}分{int(position % 60)}秒继续。"
    else:
        unit = w.get("unit", "回")
        if w.get("latest") and episode == w["episodes"][-1]["no"]:
            say = f"好的，给您播放{work_label(w)}最新一期：{ep.get('name', '')[:30]}。"
        else:
            # 网上专辑的集号和书里的"第几回"常对不上（一回拆上下两集），有回目就直接念回目
            m = re.search(r"第\s*[0-9零一二两三四五六七八九十百]+\s*回[上中下]?", ep.get("name", "")) if w.get("feed") else None
            say = f"好的，给您播放{work_label(w)}{m.group(0) if m else f'第{episode}{unit}'}。"
    return item, say


def neighbor_episode(works: dict, wid: str, episode: int, step: int):
    w = works.get(wid)
    if not w:
        return None
    nos = [e["no"] for e in w["episodes"]]
    if episode not in nos:
        return None
    i = nos.index(episode) + step
    return nos[i] if 0 <= i < len(nos) else None


def radio_item(station_id: str):
    s = next((x for x in stations() if x["id"] == station_id), None)
    if not s:
        return None, "没找到这个电台"
    item = {"kind": "radio", "station_id": s["id"], "url": s["url"], "title": f"{s['name']}（直播）", "start_at": 0, "live": True}
    return item, f"好的，为您打开{s['name']}。"
