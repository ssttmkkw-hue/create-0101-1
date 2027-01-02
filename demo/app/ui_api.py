"""界面（ui/）专用接口：在线配置、节目单、点着听、提醒管理。

界面是放在服务器上的网页（项目根目录 ui/），由这里挂到 /app/ 下；
平板上的 APK 只是打开这个地址，所以改 ui/ 里的文件 = 在线更新界面。
"""
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, content, extras, keep, resources

log = logging.getLogger("ui_api")
router = APIRouter(prefix="/api/ui")

UI_DIR = config.ROOT.parent / "ui"
DEVICES = config.DATA / "devices.json"       # 每台平板最近一次上报的状态
UI_CONFIG = config.SEED / "ui_config.json"   # 远程设置：在 GitHub 上改这个文件，Render 重新部署后界面自动生效

DEFAULT_CONFIG = {
    "font_scale": "standard",          # standard | large | xlarge
    "default_mode": "hold",            # hold 按住说话 | continuous 连续对话
    "continuous_idle_sec": 180,        # 连续对话多久没人说话：要重新叫名字（不用叫名字时是自动退出）
    "silence_ms": 1000,                # 说完停顿多久算结束
    "voice": "system",                 # system 先用平板自带朗读（不花钱），念不了才用阿里云 | cloud 一直用阿里云
    "tiles": [                         # 首页快捷按钮（最多 4 个）
        {"label": "听新闻", "icon": "news", "cmd": "听今天的新闻"},
        {"label": "接着听", "icon": "play", "cmd": "接着听"},
        {"label": "评书", "icon": "book", "open": "评书"},
        {"label": "广播", "icon": "radio", "open": "广播"},
    ],
    "topics": ["赤壁之战", "楚汉相争", "安史之乱", "郑和下西洋"],   # 历史讲堂里的现成题目
    "health": ["老年人冬天怎么保暖", "怎么睡个好觉", "血压高平时吃饭要注意什么", "在家能做的简单活动", "常见的骗局怎么防", "家常炖菜怎么做好吃"],
    "stories": ["牛郎织女的故事", "白蛇传的故事", "哪吒闹海的故事", "孟姜女的故事", "八仙过海的故事", "包公断案的故事"],
    "asks": ["讲个笑话", "猜个谜语", "今天天气怎么样", "现在几点了", "最近是什么节气", "陪我聊聊天"],
    "wake_level": 0.2,                # 手机上认名字的门槛：越小越灵，也越容易误会
    "wake": True,                      # 连续对话时先叫名字才算数（平板上的设置页可以改）
    "genres": [{"label": "来段相声", "cmd": "来段相声"}, {"label": "听段豫剧", "cmd": "想听段豫剧"},
               {"label": "听段京剧", "cmd": "想听段京剧"}],
}


def ui_version() -> str:
    try:
        return json.loads((UI_DIR / "version.json").read_text("utf-8")).get("version", "0")
    except (OSError, json.JSONDecodeError):
        return "0"


@router.get("/config")
async def ui_config():
    cfg = dict(DEFAULT_CONFIG)
    if UI_CONFIG.exists():
        try:
            cfg.update(json.loads(UI_CONFIG.read_text("utf-8")))
        except json.JSONDecodeError as e:
            log.warning("ui_config.json 格式不对，先用默认设置: %s", e)
    st = config.status()
    return {**cfg, "ui_version": ui_version(), "city": config.HOME_CITY,
            "asr": bool(st["dashscope"]), "ai": bool(st["deepseek"] or st["claude"] or st["gateway"])}


# ───────────── 节目单 ─────────────
def _work_entry(w: dict, prog: Optional[dict]) -> dict:
    sub = f"听到第{prog['episode']}{w.get('unit', '回')}" if prog else ""   # 界面上文字尽量少：只在听过时显示听到哪了
    return {"type": "work", "id": w["id"], "title": resources.work_label(w), "sub": sub, "icon": "book"}


def _station_entry(s: dict) -> dict:
    return {"type": "station", "id": s["id"], "title": s["name"], "sub": "", "icon": "radio"}


def _last_entry(last: Optional[dict]) -> Optional[dict]:
    if not last:
        return None
    return {"type": "resume", "id": "", "title": last.get("title", ""), "sub": ""}


@router.get("/catalog")
async def ui_catalog():
    works, sts, state = resources.scan_library(), resources.stations(), resources.load_state()
    prog = state.get("works", {})
    cfg = await ui_config()

    def works_of(*cats):
        return [_work_entry(w, prog.get(w["id"])) for w in works.values() if w["category"] in cats]

    def stations_of(*cats):
        return [_station_entry(s) for s in sts if s["category"] in cats]

    stage = [_station_entry(s) for s in sts if s["category"] == "搜到的"]
    cats = [
        {"id": "评书", "icon": "book", "items": works_of("评书") + stations_of("评书")},
        {"id": "广播", "icon": "radio", "items": [_station_entry(s) for s in sts]},
        {"id": "历史讲堂", "icon": "hist", "items": works_of("历史") + stations_of("历史") + [
            {"type": "cmd", "id": f"讲讲{t}", "title": f"讲讲{t}", "sub": "", "icon": "hist"}
            for t in (cfg.get("topics") or []) if cfg["ai"]]},
        {"id": "相声戏曲", "icon": "note", "items": works_of("相声", "戏曲") + stage + [
            {"type": "cmd", "id": g["cmd"], "title": g["label"], "sub": "", "icon": "note"}
            for g in (cfg.get("genres") or [])]},
    ]
    if cfg["ai"]:
        def asks(cid, icon, key, pre):
            return {"id": cid, "icon": icon, "items": [{"type": "cmd", "id": pre + t, "title": t, "sub": "", "icon": icon}
                                                       for t in (cfg.get(key) or [])]}
        cats += [c for c in (asks("健康生活", "heart", "health", "讲讲"), asks("民间故事", "moon", "stories", "讲讲"),
                             asks("问一问", "chat", "asks", "")) if c["items"]]
    known = {"评书", "历史", "相声", "戏曲"}
    other = [_work_entry(w, prog.get(w["id"])) for w in works.values() if w["category"] not in known]
    if other:
        cats.append({"id": "其他", "icon": "grid", "items": other})

    recent = []
    for wid, p in sorted(prog.items(), key=lambda kv: kv[1].get("at", 0), reverse=True):
        if wid in works and len(recent) < 6:
            recent.append(_work_entry(works[wid], p))
    return {"continue": _last_entry(state.get("last")), "categories": cats, "recent": recent,
            "news": {"title": "今日新闻早报"}}


class PlayReq(BaseModel):
    type: str
    id: str = ""
    current: Optional[dict] = None


@router.post("/play")
async def ui_play(req: PlayReq):
    """点着听：和 /api/command 返回同样的结构，界面用同一套流程执行。"""
    from . import server  # 延迟导入，避免循环引用
    works = resources.scan_library()
    if req.type == "work":
        name, args = "play_library", {"work_id": req.id}
    elif req.type == "station":
        name, args = "play_radio", {"station_id": req.id}
    elif req.type == "news":
        name, args = "play_news", {"topic": req.id or "综合"}
    elif req.type == "resume":
        name, args = "resume_last", {"kind": "any"}
    else:
        raise HTTPException(400, "不认识的类型")
    out = await server.resolve(name, args, req.current, works)
    server._last_say["say"] = out["say"]
    return {"heard": "", "intent": {"name": name, "args": args, "source": "tap"},
            "say": out["say"], "say_url": server.tts_url(out["say"]), "action": out["action"]}


# ───────────── 提醒管理 ─────────────
def _when(r: dict) -> str:
    if r.get("daily"):
        return "每天"
    nxt = r.get("next") or 0
    at = datetime.fromtimestamp(nxt, content.CST)
    days = (at.date() - datetime.now(content.CST).date()).days
    return "今天" if days == 0 else "明天" if days == 1 else at.strftime("%m月%d日")


@router.get("/reminders")
async def ui_reminders():
    rs = sorted(extras.reminders(), key=lambda r: r["time"])
    return [{"id": r["id"], "time": r["time"], "text": r["text"], "daily": bool(r.get("daily")),
             "enabled": r.get("enabled", True), "when": _when(r)} for r in rs]


@router.post("/reminders/{rid}/toggle")
async def ui_reminder_toggle(rid: str):
    rs = extras.reminders()
    r = next((x for x in rs if x["id"] == rid), None)
    if not r:
        raise HTTPException(404, "没有这个提醒")
    r["enabled"] = not r.get("enabled", True)
    extras._save_reminders(rs)
    return {"ok": True, "enabled": r["enabled"]}


@router.delete("/reminders/{rid}")
async def ui_reminder_delete(rid: str):
    rs = extras.reminders()
    extras._save_reminders([x for x in rs if x["id"] != rid])
    return {"ok": True}


# ───────────── 平板外壳对表 ─────────────
@router.post("/device/sync")
def device_sync(info: dict):
    """外壳每半小时、以及提醒有变动时来一次：存下设备状态，返回提醒清单（平板用系统闹钟响）和服务器新地址。"""
    did = str(info.get("device_id") or "")
    if not re.fullmatch(r"[0-9a-f]{8}", did):
        raise HTTPException(400, "没有设备编号")
    try:
        devs = json.loads(DEVICES.read_text("utf-8")) if DEVICES.exists() else {}
    except json.JSONDecodeError:
        devs = {}
    if did in devs or len(devs) < 20:
        devs[did] = {k: str(v)[:300] for k, v in list(info.items())[:30] if k != "keep"}
        devs[did]["seen"] = datetime.now(content.CST).strftime("%Y-%m-%d %H:%M:%S")
        DEVICES.write_text(json.dumps(devs, ensure_ascii=False, indent=2), "utf-8")
    restored = keep.restore(info.get("keep"))
    extras.due_reminders(grace=120)
    cfg = {}
    if UI_CONFIG.exists():
        try:
            cfg = json.loads(UI_CONFIG.read_text("utf-8"))
        except json.JSONDecodeError:
            pass
    alarms = []
    for r in extras.reminders():
        if r.get("enabled", True):
            say = f"提醒您：{r['text']}。"
            alarms.append({"id": r["id"], "at": int(r["next"] * 1000), "daily": bool(r.get("daily")), "text": r["text"],
                           "say_url": "/api/tts?text=" + quote(say), "times": 2})
    # 外壳升级：ui_config.json 里写 "shell": {"code": 5, "url": "/app/shell.apk", "sha256": "…"}，版本低的设备会自己来装
    cmds, sh = [], cfg.get("shell") or {}
    if sh.get("url") and str(info.get("shell_code", "")).isdigit() and int(info["shell_code"]) < int(sh.get("code") or 0):
        cmds.append({"method": "update", "args": {"url": sh["url"], "sha256": sh.get("sha256", "")}})
    return {"alarms": alarms, "server_url": cfg.get("server_url", ""), "backup_url": cfg.get("backup_url", ""), "commands": cmds,
            "sync_min": config.SYNC_MIN, "keep": keep.snapshot(), "restored": restored}


@router.get("/devices")
def devices():
    """看平板的状态：在浏览器里打开 /api/ui/devices"""
    return json.loads(DEVICES.read_text("utf-8")) if DEVICES.exists() else {}


# ───────────── 挂载 ─────────────
class _NoCacheStatic(StaticFiles):
    """界面文件每次都向服务器核对是否有新版（没变就 304，很快），这样发布后平板马上能拿到。"""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


def install(app: FastAPI):
    app.include_router(router)
    if Path(UI_DIR).is_dir():
        app.mount("/app", _NoCacheStatic(directory=UI_DIR, html=True), name="ui")
    else:
        log.warning("没找到界面目录 %s", UI_DIR)
