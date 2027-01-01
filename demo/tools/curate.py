"""整理"精选清单"：把爸爸常听的评书、相声、历史、新闻，挨个去播客目录里搜，
每部作品挑出几个能播的版本，按"是不是点名的那位艺人 + 集数是否完整 + 首尾集都能播"排序。

    python -m tools.curate scan     # 搜索并验证 → data/curate_scan.json（候选，含备选版本）
    python -m tools.curate apply    # 按 scan 结果（可手工改 pick）写进 podcasts.json，并生成 精选清单.md

改 pick：打开 data/curate_scan.json，把某部作品的 "pick" 改成候选里的序号（0 起），或改成 -1 表示不要。
"""
import asyncio
import hashlib
import json
import re
import sys
import time

import feedparser
import httpx

from app import config
from app.extras import APP_UA, _KID, _order_episodes, _stream_ok, podcasts, PODCASTS

SCAN = config.DATA / "curate_scan.json"

# 书目：(分类, 作品名, 艺人/主讲, 叫法(爸爸可能怎么说), 是否从最新一期播, 额外搜索词)
SEEDS = [
    ("评书", "隋唐演义", "单田芳", ["隋唐", "隋唐演义"], False, []),
    ("评书", "白眉大侠", "单田芳", ["白眉大侠"], False, []),
    ("评书", "三侠五义", "单田芳", ["三侠五义"], False, []),
    ("评书", "童林传", "单田芳", ["童林传"], False, []),
    ("评书", "乱世枭雄", "单田芳", ["乱世枭雄", "张作霖"], False, []),
    ("评书", "水浒传", "单田芳", ["水浒", "水浒传"], False, []),
    ("评书", "岳飞传", "刘兰芳", ["岳飞传", "说岳", "说岳全传"], False, ["说岳全传"]),
    ("评书", "杨家将", "刘兰芳", ["杨家将"], False, []),
    ("评书", "三国演义", "袁阔成", ["三国", "三国演义"], False, []),
    ("评书", "东汉演义", "连丽如", ["东汉演义", "东汉"], False, []),
    ("评书", "小八义", "田连元", ["小八义"], False, []),
    ("评书", "明英烈", "单田芳", ["明英烈"], False, []),
    ("评书", "单田芳评书", "单田芳", ["单田芳"], False, ["单田芳评书"]),
    ("评书", "刘兰芳评书", "刘兰芳", ["刘兰芳"], False, ["刘兰芳评书"]),
    ("评书", "评书连播", "", ["评书"], False, ["评书", "长篇评书", "评书联播"]),
    ("相声", "侯宝林相声", "侯宝林", ["侯宝林"], False, []),
    ("相声", "马三立相声", "马三立", ["马三立"], False, []),
    ("相声", "刘宝瑞单口相声", "刘宝瑞", ["刘宝瑞", "单口相声"], False, []),
    ("相声", "郭德纲于谦相声", "郭德纲", ["郭德纲", "于谦", "德云社"], False, []),
    ("相声", "马季相声", "马季", ["马季"], False, []),
    ("历史", "易中天品三国", "易中天", ["品三国", "易中天"], False, ["百家讲坛 品三国"]),
    ("历史", "明朝那些事儿", "", ["明朝那些事", "明朝那些事儿"], False, []),
    ("历史", "史记故事", "", ["史记"], False, ["史记"]),
    ("历史", "中国通史", "", ["中国通史", "通史"], False, []),
    ("历史", "野史下酒", "", ["野史下酒", "野史"], False, []),
    ("新闻", "联合国新闻", "", ["联合国新闻"], True, []),
    ("新闻", "新闻联播", "", ["新闻联播"], True, []),
    ("新闻", "央广新闻", "", ["中国之声", "央广新闻"], True, ["中国之声", "新闻纵横"]),
    ("养生", "黄帝内经", "", ["黄帝内经", "养生"], False, ["黄帝内经"]),
    ("戏曲", "京剧名段", "", ["京剧"], False, ["京剧 名段", "京剧唱段"]),
]


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _score(seed, name: str, artist: str, n_eps: int) -> float:
    cat, title, who, aliases, latest, _ = seed
    text = _norm(name + artist)
    s = 0.0
    core = re.sub(r"相声|单口", "", title) or title
    if not (core in text or any(a in text for a in aliases)):
        return 0.0  # 标题都对不上，不考虑
    s += 10
    if who and who in text:
        s += 8  # 点名的那位艺人
    if _KID.search(name):
        s -= 10
    if cat == "评书":
        if "评书" in name:
            s += 4
        if re.search(r"朗读|原文|原著|细读|解码|解密|拆解|细节|AI|解读|赏析|讲解", name):
            s -= 6  # 是读原著/讲解，不是说书
    s += min(n_eps, 300) / 60  # 集数越全越好（封顶）
    return s


ITC = config.DATA / "cache" / "itunes"
_rate = asyncio.Lock()


def _kind(name: str) -> str:
    if re.search(r"朗读|原文|原著", name):
        return "原著朗读"
    if re.search(r"解读|解码|解密|细读|拆解|讲解|赏析", name):
        return "讲解"
    if re.search(r"AI", name):
        return "AI配音"
    return ""


_blocked = False


async def _itunes(c, term, cc):
    """目录接口有频率限制：排队、每次间隔 3 秒；被限流(429/403)就停止本轮搜索，不硬刷。
    成功的结果缓存到本地，下次运行只补没搜过的。"""
    global _blocked
    ITC.mkdir(parents=True, exist_ok=True)
    f = ITC / (hashlib.md5(f"{cc}|{term}".encode()).hexdigest() + ".json")
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    async with _rate:
        if _blocked:
            return []
        await asyncio.sleep(3)
        try:
            r = await c.get("https://itunes.apple.com/search",
                            params={"term": term, "media": "podcast", "country": cc, "limit": 20})
        except Exception:  # noqa: BLE001
            return []
        if r.status_code in (403, 429):
            _blocked = True
            print("  目录接口限流了，本轮剩下的先跳过，过几个小时再运行 scan 补齐。", flush=True)
            return []
        res = r.json().get("results", []) if r.status_code == 200 else []
        if r.status_code == 200:
            f.write_text(json.dumps(res, ensure_ascii=False), "utf-8")
        return res


async def scan_one(c, sem, seed):
    cat, title, who, aliases, latest, extra = seed
    terms = list(dict.fromkeys([f"{who} {title}".strip(), title, *extra]))
    seen, raw = set(), []
    for t in terms:
        for group in [await _itunes(c, t, cc) for cc in ("cn", "hk")]:
            for r in group:
                fu = r.get("feedUrl")
                if fu and fu not in seen:
                    seen.add(fu)
                    raw.append((r.get("collectionName", ""), r.get("artistName", ""), fu, r.get("trackCount") or 0))
    # 先用目录里的集数粗排，再只验证前 8 个
    raw = [x for x in raw if _score(seed, x[0], x[1], x[3]) >= 10]  # 标题对得上的才验证
    raw.sort(key=lambda x: _score(seed, x[0], x[1], x[3]), reverse=True)

    async def check(item):
        name, artist, fu, _ = item
        async with sem:
            try:
                f = feedparser.parse((await c.get(fu)).content)
            except Exception:  # noqa: BLE001
                return None
            eps = _order_episodes(f.entries)
            if not eps:
                return None
            first, last = await asyncio.gather(_stream_ok(c, eps[0]["url"]), _stream_ok(c, eps[-1]["url"]))
        if not (first or last):
            return None
        s = _score(seed, name, artist, len(eps)) + (3 if first and last else 0)
        return {"name": name, "artist": artist, "feed": fu, "episodes": len(eps),
                "first_ok": first, "last_ok": last, "who_match": bool(who and who in _norm(name + artist)), "kind": _kind(name),
                "first_title": eps[0]["name"][:40], "last_title": eps[-1]["name"][:40], "score": round(s, 1)}
    found = [x for x in await asyncio.gather(*(check(x) for x in raw[:8])) if x]
    found.sort(key=lambda x: x["score"], reverse=True)
    # 至少要标题对得上（得分 ≥10）才默认选
    pick = 0 if found else -1
    print(f"[{cat}] {who}{title}: 搜到 {len(raw)} 个，能播 {len(found)} 个"
          + (f" → {found[0]['name']} / {found[0]['artist']} ({found[0]['episodes']}集)" if pick == 0 else " → 无合适"))
    return {"category": cat, "title": title, "author": who, "aliases": aliases, "latest": latest,
            "pick": pick, "candidates": found[:4]}


async def scan():
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(timeout=15, headers=APP_UA, follow_redirects=True) as c:
        res = []
        for seed in SEEDS:  # 一部一部来，别把人家目录接口刷太猛
            res.append(await scan_one(c, sem, seed))
    old = {x["title"]: x for x in json.loads(SCAN.read_text("utf-8"))} if SCAN.exists() else {}
    for i, x in enumerate(res):  # 这轮没搜到、上轮有结果 → 保留上轮（包括手工改过的 pick）
        o = old.get(x["title"])
        if o and (not x["candidates"] or o.get("manual")):
            res[i] = o
    SCAN.write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
    print("写入", SCAN)


def apply():
    import feedparser as fp
    scan_res = json.loads(SCAN.read_text("utf-8"))
    keep = [p for p in podcasts() if not p.get("curated")]
    curated, lines = [], []
    for s in scan_res:
        cands = s["candidates"]
        if s["pick"] < 0 or s["pick"] >= len(cands):
            # 之前语音搜索时找到并验证过的专辑，也可以顶上
            prev = next((p for p in podcasts() if any(a in p["full_name"] + p["title"] for a in s["aliases"])
                         and not _KID.search(p["full_name"])), None) if not s.get("manual") else None
            if not prev:
                lines.append((s, None))
                continue
            cands = [{"name": prev["full_name"], "artist": prev["publisher"], "feed": prev["feed"],
                      "episodes": len(prev["episodes"]), "who_match": bool(s["author"] and s["author"] in prev["full_name"] + prev["publisher"]),
                      "kind": _kind(prev["full_name"])}] + cands
            s = {**s, "candidates": cands}
        c = cands[max(s["pick"], 0)] if s["pick"] >= 0 and s["pick"] < len(s["candidates"]) else s["candidates"][0]
        f = fp.parse(httpx.get(c["feed"], headers=APP_UA, follow_redirects=True, timeout=20).content)
        eps = _order_episodes(f.entries)
        wid = "p_" + hashlib.md5(c["feed"].encode()).hexdigest()[:6]
        if any(x["id"] == wid for x in curated):  # 同一张专辑已经算在别的作品名下
            lines.append(({**s, "note": "就是上面的《" + next(x["title"] for x in curated if x["id"] == wid) + "》"}, None))
            continue
        keep = [p for p in keep if p["id"] != wid]  # 同一个 feed 之前搜到过：用精选版替换
        curated.append({"id": wid, "title": s["title"], "full_name": c["name"], "author": s["author"] if c["who_match"] else "",
                        "publisher": c["artist"], "keyword": " ".join(s["aliases"]), "aliases": s["aliases"],
                        "feed": c["feed"], "latest": s["latest"], "category": s["category"], "unit": "集",
                        "curated": True, "episodes": eps, "updated": time.time()})
        lines.append((s, c))
    PODCASTS.write_text(json.dumps(curated + keep, ensure_ascii=False, indent=1), "utf-8")
    write_report(lines)
    print(f"精选 {len(curated)} 部写入 {PODCASTS}")


def _searched(s) -> bool:
    """这部作品的搜索词是不是都真的搜过了（被限流跳过的不算）。"""
    seed = next((x for x in SEEDS if x[1] == s["title"]), None)
    if not seed:
        return True
    terms = list(dict.fromkeys([f"{seed[2]} {seed[1]}".strip(), seed[1], *seed[5]]))
    if s.get("note"):
        return True
    return any((ITC / (hashlib.md5(f"{cc}|{t}".encode()).hexdigest() + ".json")).exists() for t in terms for cc in ("cn", "hk"))


def _cell(x: str) -> str:
    return x.replace("|", "｜").strip()


def write_report(lines):
    out = ["# 爸爸听书 · 精选清单", "",
           f"生成时间：{time.strftime('%Y-%m-%d %H:%M')}。全部来自播客公开订阅源，入选前都实际下载过首集和最新一集确认能播。", "",
           "- **艺人对上**：✅ 表示确实是点名的那位艺人；⚠️ 表示是别人讲的版本，建议你先听两分钟再决定。",
           "- **待补搜**：苹果播客目录接口这次被我们搜到限流了，没搜完的标“待补搜”，过几个小时运行 `python -m tools.curate scan` 会只补没搜过的。",
           "- 想换版本：改 `demo/data/curate_scan.json` 里那部作品的 `pick`（候选序号，从 0 数；-1 表示不要），再运行 `python -m tools.curate apply`。", ""]
    for cat in dict.fromkeys(s["category"] for s, _ in lines):
        out += [f"## {cat}", "", "| 作品 | 入选版本 | 集数 | 艺人对上 | 爸爸可以说 | 备选 |", "|---|---|---|---|---|---|"]
        for s, c in (x for x in lines if x[0]["category"] == cat):
            name = f"{s['author']}《{s['title']}》" if s["author"] else f"《{s['title']}》"
            say = "、".join(f"“听{a}”" for a in s["aliases"][:2])
            alts = "；".join(f"{i}. {x['name'][:18]}（{x['episodes']}集）" for i, x in enumerate(s["candidates"]) if x is not c)[:80] or "—"
            if not c:
                why = s.get("note") or ("" if _searched(s) else "目录接口限流，还没搜到这一部")
                out.append(f"| {name} | **{'没找到合适的' if _searched(s) else '待补搜'}**{('：' + why) if why else ''} | — | — | — | {_cell(alts)} |")
                continue
            ok = "✅" if c["who_match"] or not s["author"] else "⚠️ " + c["artist"][:10]
            kind = f"（{c['kind']}）" if c.get("kind") else ""
            out.append(f"| {name} | {_cell(c['name'][:24])} / {_cell(c['artist'][:12])}{kind} | {c['episodes']} | {ok} | {say} | {_cell(alts)} |")
        out.append("")
    (config.DATA.parent.parent / "精选清单.md").write_text("\n".join(out), "utf-8")


if __name__ == "__main__":
    {"scan": lambda: asyncio.run(scan()), "apply": apply}[sys.argv[1] if len(sys.argv) > 1 else "scan"]()
