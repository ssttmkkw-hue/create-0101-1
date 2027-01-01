"""大模型调用：DeepSeek（OpenAI 兼容接口，含函数调用）、Claude（官方 SDK）、自建的阿里云函数网关。"""
import json
import logging
import re
from datetime import date

import anthropic
import httpx

from . import config

log = logging.getLogger("llm")


class LLMUnavailable(Exception):
    pass


_used = {"day": None, "n": 0}


def _count():
    """每天的总次数上限（重启后重新数）。"""
    if _used["day"] != date.today():
        _used.update(day=date.today(), n=0)
    if _used["n"] >= config.AI_DAILY_CALLS:
        raise LLMUnavailable(f"今天的大模型次数用完了（{config.AI_DAILY_CALLS} 次）")
    _used["n"] += 1


async def deepseek_chat(messages: list, tools: list = None, max_tokens: int = 2000, temperature: float = 0.7) -> dict:
    """返回 DeepSeek 的 message 对象（可能含 tool_calls）。"""
    if not config.DEEPSEEK_API_KEY:
        raise LLMUnavailable("未配置 DEEPSEEK_API_KEY")
    _count()
    body = {"model": config.DEEPSEEK_MODEL, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    async with httpx.AsyncClient(timeout=90) as c:
        r = await c.post(
            f"{config.DEEPSEEK_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}"},
            json=body,
        )
    if r.status_code != 200:
        raise LLMUnavailable(f"DeepSeek 返回 {r.status_code}: {r.text[:200]}")
    return r.json()["choices"][0]["message"]


_claude = None


def _claude_client() -> anthropic.AsyncAnthropic:
    global _claude
    if _claude is None:
        _claude = anthropic.AsyncAnthropic(api_key=config.CLAUDE_API_KEY, base_url=config.CLAUDE_BASE_URL)
    return _claude


async def claude_write(system: str, prompt: str) -> str:
    if not config.CLAUDE_API_KEY:
        raise LLMUnavailable("未配置 CLAUDE_API_KEY")
    _count()
    try:
        resp = await _claude_client().with_options(timeout=150, max_retries=1).beta.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": "low"},  # 写口播稿不需要深度推理，省钱省时
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # 万一被安全策略拒绝，服务端自动换模型重试
        )
    except anthropic.AuthenticationError as e:
        raise LLMUnavailable(f"Claude key 无效: {e}") from e
    except anthropic.RateLimitError as e:
        raise LLMUnavailable(f"Claude 限流: {e}") from e
    except anthropic.APIStatusError as e:
        raise LLMUnavailable(f"Claude 返回 {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise LLMUnavailable(f"连不上 Claude（国内可能需要代理，设置 CLAUDE_BASE_URL）: {e}") from e
    if resp.stop_reason == "refusal":
        raise LLMUnavailable("Claude 拒绝了这次请求")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


async def claude_tool_call(system: str, text: str, tools: list):
    """用 Claude 做意图识别。tools 用 DeepSeek/OpenAI 格式传入，这里转换成 Claude 格式。
    返回 (name, args)；Claude 只回了文字时返回 ("chat", {"reply": ...})。"""
    if not config.CLAUDE_API_KEY:
        raise LLMUnavailable("未配置 CLAUDE_API_KEY")
    _count()
    ctools = [
        {"name": t["function"]["name"], "description": t["function"].get("description", ""),
         "input_schema": t["function"]["parameters"]}
        for t in tools
    ]
    try:
        resp = await _claude_client().with_options(timeout=25, max_retries=1).beta.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=2000,
            system=system + "\n必须调用且只调用一个工具。",
            messages=[{"role": "user", "content": text}],
            tools=ctools,
            tool_choice={"type": "auto"},
            output_config={"effort": "low"},  # 语音指令要快，不需要深想
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.APIStatusError as e:
        raise LLMUnavailable(f"Claude 返回 {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise LLMUnavailable(f"连不上 Claude: {e}") from e
    if resp.stop_reason == "refusal":
        raise LLMUnavailable("Claude 拒绝了这次请求")
    for b in resp.content:
        if b.type == "tool_use":
            return b.name, dict(b.input or {})
    reply = "".join(b.text for b in resp.content if b.type == "text").strip()
    return "chat", {"reply": reply[:200] or "我没太听明白，您再说一遍？"}


# ───────────── 自建云函数网关 ─────────────
async def gateway_chat(messages: list, model: str, max_tokens: int = 4000, temperature: float = 0.7, timeout: float = 90) -> str:
    if not config.API_URL:
        raise LLMUnavailable("未配置 API_URL")
    _count()
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.post(config.API_URL + "/", json={
                "model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens})
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:      # 不打印异常原文，里面会带网关地址
        raise LLMUnavailable(f"云函数网关没有正常回应（{type(e).__name__}）") from None
    reply = data.get("reply") if isinstance(data, dict) else None
    if r.status_code != 200 or not isinstance(reply, str) or not reply.strip():
        raise LLMUnavailable(f"云函数网关返回 {r.status_code}，没有内容")
    return reply.strip()


async def gateway_tool_call(system: str, text: str, tools: list):
    """网关只会回文字，所以把工具写进提示词，让它回一段 JSON。返回 (name, args)。"""
    fns = [t["function"] for t in tools]
    reply = await gateway_chat([
        {"role": "system", "content": system + "\n\n可用的工具（JSON）：\n" + json.dumps(fns, ensure_ascii=False)
         + '\n\n必须选且只选一个工具，只输出一行 JSON，不要解释：{"name": "工具名", "args": {参数}}'},
        {"role": "user", "content": text}], config.GATEWAY_FAST_MODEL, max_tokens=500, temperature=0.1, timeout=30)
    m = re.search(r"\{.*\}", reply, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        d = {}
    fn = next((f for f in fns if f["name"] == d.get("name")), None)
    args = d.get("args")
    if not fn or not isinstance(args, dict):
        raise LLMUnavailable("云函数网关的回答不是有效的指令")
    need = fn["parameters"].get("required") or []
    if any(k not in args for k in need):
        raise LLMUnavailable("云函数网关的回答缺参数")
    return fn["name"], args


async def write(system: str, prompt: str) -> str:
    """写长文（新闻稿、讲堂稿）。按 WRITER 选择，失败自动换另一家。"""
    order = (["claude", "deepseek"] if config.WRITER == "claude" else ["deepseek", "claude"]) + ["gateway"]
    errors = []
    for who in order:
        try:
            if who == "claude":
                return await claude_write(system, prompt)
            if who == "gateway":
                return await gateway_chat([{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                                          config.GATEWAY_MODEL)
            msg = await deepseek_chat(
                [{"role": "system", "content": system}, {"role": "user", "content": prompt}], max_tokens=4000
            )
            return (msg.get("content") or "").strip()
        except LLMUnavailable as e:
            errors.append(str(e))
            log.warning("写稿失败(%s): %s", who, e)
    raise LLMUnavailable("；".join(errors))


def parse_tool_call(msg: dict):
    """从 DeepSeek 回复中取出第一个函数调用 → (name, args)；没有则返回 None。"""
    calls = msg.get("tool_calls") or []
    if not calls:
        return None
    fn = calls[0]["function"]
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except json.JSONDecodeError:
        args = {}
    return fn["name"], args
