"""意图识别：一句话 → 结构化动作。
主路：DeepSeek 函数调用（function calling）；没 key 或出错时：关键词规则兜底。
"""
import logging
import re
from datetime import datetime

from . import config, content, llm, resources

log = logging.getLogger("intent")

CONTROL_ACTIONS = ["pause", "resume", "next", "previous", "volume_up", "volume_down", "sleep_timer", "cancel_timer", "stop", "repeat"]


def build_tools(works: dict, stations: list) -> list:
    work_ids = list(works.keys()) or ["none"]
    return [
        {"type": "function", "function": {
            "name": "play_library",
            "description": "播放本地音频库里的作品（评书、历史讲座等）。用户提到的作品/作者在音频库清单里时用它。",
            "parameters": {"type": "object", "properties": {
                "work_id": {"type": "string", "enum": work_ids, "description": "音频库清单里的作品 id"},
                "episode": {"type": "integer", "description": "用户明确说了第几回才填；不填表示从上次进度接着听"},
                "from_start": {"type": "boolean", "description": "用户明确要求从头听时为 true"},
            }, "required": ["work_id"]}}},
        {"type": "function", "function": {
            "name": "play_radio",
            "description": "打开广播电台直播。用户说想听广播、电台、直播，或点名某个台时用它。",
            "parameters": {"type": "object", "properties": {
                "station_id": {"type": "string", "enum": [s["id"] for s in stations]},
            }, "required": ["station_id"]}}},
        {"type": "function", "function": {
            "name": "play_news",
            "description": "播放 AI 整理的新闻早报（由最新新闻生成的口播）。用户说'今天有什么新闻''听新闻''新闻早报'时用它。如果用户点名要听某个电台的新闻直播，用 play_radio。",
            "parameters": {"type": "object", "properties": {
                "topic": {"type": "string", "enum": ["综合", "国内", "国际", "财经", "社会", "体育", "健康"]},
            }}}},
        {"type": "function", "function": {
            "name": "ai_program",
            "description": "音频库里没有、但用户想听某个历史事件/人物/知识的讲解时，让 AI 现场讲一期节目。",
            "parameters": {"type": "object", "properties": {
                "topic": {"type": "string", "description": "节目主题，尽量具体，如'赤壁之战的来龙去脉'"},
            }, "required": ["topic"]}}},
        {"type": "function", "function": {
            "name": "control",
            "description": "控制播放：暂停、继续、下一集/下一个台、上一集、音量、定时关闭、停止；repeat=把刚才那句话再说一遍（没听清时）。",
            "parameters": {"type": "object", "properties": {
                "action": {"type": "string", "enum": CONTROL_ACTIONS},
                "minutes": {"type": "integer", "description": "sleep_timer 的分钟数"},
            }, "required": ["action"]}}},
        {"type": "function", "function": {
            "name": "resume_last",
            "description": "用户说'接着听''接着昨天的'但没说具体作品时，继续上一次听的东西。说'接着听评书/接着听书'时 kind=library。",
            "parameters": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": ["any", "library"], "description": "library=只找上次听的评书/音频库作品"},
            }}}},
        {"type": "function", "function": {
            "name": "weather",
            "description": "查天气，附带穿衣出行提醒。没说城市就不填 city（默认用老人住的城市）。",
            "parameters": {"type": "object", "properties": {
                "city": {"type": "string", "description": "城市名，如'石家庄'"},
                "day": {"type": "string", "enum": ["今天", "明天", "后天"]},
            }}}},
        {"type": "function", "function": {
            "name": "news_detail",
            "description": "老人想详细了解某一条新闻（常是刚听到的），找到这条新闻原文细细讲一遍。",
            "parameters": {"type": "object", "properties": {
                "keyword": {"type": "string", "description": "这条新闻的关键词，如'C919载客'、'南非兰特汇率'"},
            }, "required": ["keyword"]}}},
        {"type": "function", "function": {
            "name": "search_radio",
            "description": "想听的电台/节目类型不在广播电台列表里时（如京剧、豫剧、黄梅戏、相声、某个地方台），去网上的电台目录搜一个能播的。",
            "parameters": {"type": "object", "properties": {
                "keyword": {"type": "string", "description": "搜索词，越短越好，如'戏曲'、'豫剧'、'相声'、'河北'"},
            }, "required": ["keyword"]}}},
        {"type": "function", "function": {
            "name": "reminder",
            "description": "定时提醒（吃药、喝水、看病、接孙子等）。add=新建；list=问设了哪些提醒；clear=全部取消。",
            "parameters": {"type": "object", "properties": {
                "action": {"type": "string", "enum": ["add", "list", "clear"]},
                "time": {"type": "string", "description": "24小时制 HH:MM，如晚上八点='20:00'"},
                "in_minutes": {"type": "integer", "description": "'半小时后提醒我'这类相对时间，填分钟数，此时不填 time"},
                "text": {"type": "string", "description": "提醒内容，如'吃降压药'"},
                "daily": {"type": "boolean", "description": "说了'每天'时为 true"},
            }, "required": ["action"]}}},
        {"type": "function", "function": {
            "name": "search_audio",
            "description": "用户点名要听的评书、小说、相声、历史节目、讲座等，音频库里没有时，去网上公开的播客/有声节目目录找一部能播的，找到后会加进音频库。",
            "parameters": {"type": "object", "properties": {
                "keyword": {"type": "string", "description": "作品名或节目名，越准越好，如'岳飞传'、'三国演义 评书'、'于谦 相声'"},
                "latest": {"type": "boolean", "description": "新闻、资讯这类要从最新一期听起时为 true；评书、小说等连载从第一回听起为 false"},
            }, "required": ["keyword"]}}},
        {"type": "function", "function": {
            "name": "market",
            "description": "问股市、大盘、上证指数、今天股票涨跌时用。只报行情，不给买卖建议。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "morning_brief",
            "description": "早间节目：问好 + 日期 + 天气 + 新闻早报连着播。老人说'早上好''开始今天的节目'时用它。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "chat",
            "description": "以上都不合适时（闲聊、简单问答、找不到资源需要说明），直接用语音回答。",
            "parameters": {"type": "object", "properties": {
                "reply": {"type": "string", "description": "要念给老人听的回答：口语化，简单的事一两句，需要讲清楚的可以到150字，不用任何格式符号"},
            }, "required": ["reply"]}}},
    ]


def build_system(works: dict, stations: list, current: dict, history: list = None, name: str = "") -> str:
    said = "\n".join(f"他：{str(h.get('q', ''))[:200]}\n你：{str(h.get('a', ''))[:300]}"
                     for h in (history or [])[-6:] if isinstance(h, dict)) or "（没有）"
    lib = "\n".join(
        f"- id={w['id']} 分类={w['category']} 作者={w['author'] or '无'} 作品={w['title']} 共{len(w['episodes'])}{w.get('unit', '回')}"
        + (f" 别名：{'、'.join(w['aliases'])}" if w.get("aliases") else "")
        + ("（网上精选版）" if w.get("curated") else "（网上找到的）" if w.get("feed") else "")
        for w in works.values()
    ) or "（空）"
    sts = "\n".join(f"- id={s['id']} {s['name']}（{s['category']}；别名：{'、'.join(s['aliases'])}）" for s in stations)
    cur = current.get("title") if current else None
    return f"""你是一位老人专属收音机 App 的语音助手。老人眼睛不好，只用嘴说话、用耳朵听。你叫{name[:6] or '小白'}。
你的任务是听懂他的一句话，然后调用且只调用一个工具。今天是{content.today_text()}，现在{datetime.now(content.CST):%H点%M分}。
现在正在播放：{cur or '没有在播放'}

【刚才的对话】
{said}

【本地音频库】
{lib}

【广播电台】
{sts}

规则：
1. 用户要的作品/作者在音频库里 → play_library（作者名、作品名可以模糊匹配，比如"隋唐"就是"隋唐演义"）。
2. 要听评书但没指定作品 → 接着听音频库里上次的评书（resume_last, kind=library）；从没听过的话随便挑一部库里的评书从第1回开始。
3. 用户点名的评书/小说/相声/节目在音频库里找不到 → search_audio 去网上找（不要编造说有）。音频库里标"网上精选版/网上找到的"的已经验证过能播，直接 play_library；用户说的是别名也算。
4. 想了解某段历史/某个人物，库里又没有 → ai_program。
5. "下一个/换一个/上一集" 这类 → control。
6. 想听戏曲、相声或电台列表里没有的地方台 → search_radio。
7. 问天气、冷不冷、要不要带伞 → weather；对某条新闻想多了解 → news_detail；让你到点提醒他 → reminder；早上问好 → morning_brief。
8. 没听清、"你说啥""再说一遍" → control(repeat)。
9. 语音识别可能有错别字（比如"隋唐演艺"其实是"隋唐演义"），按最可能的意思理解。
10. 知识、生活常识、做菜、算数、时间日期、讲笑话、猜谜语、聊天 → chat，直接认真回答，不要推说不会。接着刚才的话问的，要联系上文。
11. 身体不舒服、吃药的问题 → chat，只说公认的常识，不替医生下诊断、不说用药剂量；像胸痛、喘不上气、突然口齿不清或半边没劲这种，先让他马上打120并告诉家人。
12. 不确定的事就说不确定，不要编；最新的消息你不一定知道，可以建议他听新闻。"""


# ───────────── 规则兜底 ─────────────


def rule_intent(text: str, works: dict, stations: list):
    t = text.strip()
    m = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*分钟.*(关|停)", t)
    if m:
        return "control", {"action": "sleep_timer", "minutes": resources.cn2int(m.group(1))}
    if re.search(r"暂停|停一下|别放了|先停", t):
        return "control", {"action": "pause"}
    if re.search(r"关掉|关了|停止", t):
        return "control", {"action": "stop"}
    # 电台：取命中最长的名字/别名（避免"北京新闻广播"命中"新闻广播"）
    best, best_len = None, 0
    for s in stations:
        for n in [s["name"], *s["aliases"]]:
            if n and n in t and len(n) > best_len:
                best, best_len = s, len(n)
    if best and (best_len >= 3 or re.search(r"台|广播|频道|打开|直播|放|来点|来段|听", t)):
        return "play_radio", {"station_id": best["id"]}
    if "新闻" in t and not re.search(r"台|广播|频道|直播", t):
        for topic in ["国际", "国内", "财经", "体育", "健康", "社会"]:
            if topic in t:
                return "play_news", {"topic": topic}
        return "play_news", {"topic": "综合"}
    if re.search(r"再说一遍|没听清|你说啥|说的啥", t):
        return "control", {"action": "repeat"}
    if re.search(r"股市|大盘|股票|指数", t):
        return "market", {}
    if re.search(r"早上好|早安|开始今天", t):
        return "morning_brief", {}
    if re.search(r"天气|冷不冷|热不热|带伞|下雨|下雪", t):
        day = next((d for d in ("明天", "后天") if d in t), "今天")
        return "weather", {"day": day}
    if "提醒" in t:
        m = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*分钟", t)
        return "reminder", {"action": "add", "in_minutes": resources.cn2int(m.group(1)) if m else 0,
                            "text": re.sub(r".*提醒我?", "", t) or "到时间了"}
    for kw in ("京剧", "豫剧", "评剧", "越剧", "黄梅戏", "戏曲", "相声"):
        if kw in t:
            return "search_radio", {"keyword": kw}
    if re.search(r"下一[集回个首]|换一个|换个台", t):
        return "control", {"action": "next"}
    if re.search(r"上一[集回个首]", t):
        return "control", {"action": "previous"}
    if re.search(r"大声|声音大|音量大", t):
        return "control", {"action": "volume_up"}
    if re.search(r"小声|声音小|音量小", t):
        return "control", {"action": "volume_down"}
    if re.search(r"^(继续|接着听|接着放|接着)", t):
        return "resume_last", {"kind": "library" if re.search(r"书|评书", t) else "any"}
    ep = None
    m = re.search(r"第\s*([0-9零一二两三四五六七八九十百]+)\s*[回集]", t)
    if m:
        ep = resources.cn2int(m.group(1))
    for w in sorted(works.values(), key=lambda w: not w.get("curated")):  # 精选版优先
        if w["title"] in t or w["title"][:2] in t or any(a in t for a in w.get("aliases", [])):
            return "play_library", {"work_id": w["id"], "episode": ep}
    for w in works.values():
        if w["author"] and w["author"] in t:
            return "play_library", {"work_id": w["id"], "episode": ep}
    m = re.search(r"(?:听|来段|放)(?:一?段|一?部)?(.{2,8}?)(?:评书|的评书)?$", t)
    if "评书" in t and m and m.group(1) not in ("评书", "点", "段"):
        return "search_audio", {"keyword": m.group(1)}
    if "评书" in t:
        return "play_radio", {"station_id": "ahps"}
    if re.search(r"广播|电台|收音机", t):
        return "play_radio", {"station_id": "zgzs"}
    m = re.search(r"(讲讲|讲一讲|说说|介绍一下)(.+)", t)
    if m:
        return "ai_program", {"topic": m.group(2)}
    return "chat", {"reply": "这句话我还没听明白。您可以说：听新闻、听评书、打开中国之声，或者接着听。"}


async def understand(text: str, works: dict, stations: list, current: dict, history: list = None, name: str = ""):
    """返回 (工具名, 参数, 来源)。"""
    system = build_system(works, stations, current, history, name)
    try:
        msg = await llm.deepseek_chat(
            [{"role": "system", "content": system}, {"role": "user", "content": text}],
            tools=build_tools(works, stations), max_tokens=400, temperature=0.2,
        )
        call = llm.parse_tool_call(msg)
        if call:
            return call[0], call[1], "deepseek"
        if msg.get("content"):
            return "chat", {"reply": msg["content"].strip()[:200]}, "deepseek"
    except llm.LLMUnavailable as e:
        log.info("DeepSeek 不可用，改用规则: %s", e)
    except Exception as e:  # noqa: BLE001
        log.warning("DeepSeek 调用异常，改用规则: %r", e)
    if config.CLAUDE_API_KEY:
        try:
            name, args = await llm.claude_tool_call(
                system, text, build_tools(works, stations))
            return name, args, "claude"
        except Exception as e:  # noqa: BLE001
            log.warning("Claude 意图识别失败: %r", e)
    if config.API_URL:
        try:
            name, args = await llm.gateway_tool_call(
                system, text, build_tools(works, stations))
            return name, args, "gateway"
        except Exception as e:  # noqa: BLE001
            log.warning("云函数网关意图识别失败，改用规则: %s", e)
    name, args = rule_intent(text, works, stations)
    return name, args, "rules"
