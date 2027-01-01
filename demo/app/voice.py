"""语音：阿里云百炼 DashScope（CosyVoice 合成 / Paraformer 识别），WebSocket 协议。
没有 key 时，合成降级为 macOS `say`（仅 Demo 用；安卓 App 里不会有这个降级）。
"""
import asyncio
import hashlib
import json
import logging
import shutil
import tempfile
import uuid
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from . import config

log = logging.getLogger("voice")
WS_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/inference/"
_locks: dict = {}


class VoiceError(Exception):
    pass


def _headers():
    return {"Authorization": f"bearer {config.DASHSCOPE_API_KEY}"}


def _chunks(text: str, size: int = 400):
    """按标点切块，每块不超过 size 字。"""
    buf = ""
    for ch in text:
        buf += ch
        if len(buf) >= size and ch in "。！？；\n，,":
            yield buf
            buf = ""
        elif len(buf) >= size * 1.5:
            yield buf
            buf = ""
    if buf.strip():
        yield buf


async def _dashscope_tts(text: str) -> bytes:
    task_id = uuid.uuid4().hex
    audio = bytearray()
    async with connect(WS_URL, additional_headers=_headers(), max_size=None, open_timeout=15) as ws:
        await ws.send(json.dumps({
            "header": {"action": "run-task", "task_id": task_id, "streaming": "duplex"},
            "payload": {
                "task_group": "audio", "task": "tts", "function": "SpeechSynthesizer",
                "model": config.TTS_MODEL,
                "parameters": {"text_type": "PlainText", "voice": config.TTS_VOICE, "format": "mp3",
                               "sample_rate": 22050, "volume": 60, "rate": config.TTS_RATE, "pitch": 1.0},
                "input": {},
            },
        }))
        started = False
        async for msg in ws:
            if isinstance(msg, bytes):
                audio.extend(msg)
                continue
            evt = json.loads(msg)["header"]
            name = evt.get("event")
            if name == "task-started" and not started:
                started = True
                for part in _chunks(text):
                    await ws.send(json.dumps({
                        "header": {"action": "continue-task", "task_id": task_id, "streaming": "duplex"},
                        "payload": {"input": {"text": part}},
                    }))
                await ws.send(json.dumps({
                    "header": {"action": "finish-task", "task_id": task_id, "streaming": "duplex"},
                    "payload": {"input": {}},
                }))
            elif name == "task-finished":
                break
            elif name == "task-failed":
                raise VoiceError(f"语音合成失败: {evt.get('error_code')} {evt.get('error_message')}")
    if not audio:
        raise VoiceError("语音合成没有返回音频")
    return bytes(audio)


async def _mac_say(text: str, out: Path):
    if not shutil.which("say"):
        raise VoiceError("没有配置阿里云语音，且本机没有 say 命令")
    with tempfile.TemporaryDirectory() as td:
        aiff = Path(td) / "a.aiff"
        txt = Path(td) / "t.txt"
        txt.write_text(text, "utf-8")
        p = await asyncio.create_subprocess_exec("say", "-v", "Tingting", "-r", "175", "-f", str(txt), "-o", str(aiff))
        await p.wait()
        p = await asyncio.create_subprocess_exec("afconvert", "-f", "m4af", "-d", "aac", str(aiff), str(out))
        await p.wait()
    if not out.exists():
        raise VoiceError("macOS 语音合成失败")


async def tts_file(text: str, folder: Path = None) -> Path:
    """合成语音并缓存，返回音频文件路径。相同文字只合成一次。"""
    folder = folder or config.CACHE / "tts"
    use_cloud = bool(config.DASHSCOPE_API_KEY)
    key = hashlib.md5(f"{use_cloud}|{config.TTS_MODEL}|{config.TTS_VOICE}|{config.TTS_RATE}|{text}".encode()).hexdigest()[:16]
    out = folder / f"{key}.{'mp3' if use_cloud else 'm4a'}"
    lock = _locks.setdefault(str(out), asyncio.Lock())
    async with lock:
        if out.exists() and out.stat().st_size > 0:
            return out
        if use_cloud:
            try:
                out.write_bytes(await _dashscope_tts(text))
                return out
            except (VoiceError, WebSocketException, OSError, asyncio.TimeoutError) as e:
                log.warning("阿里云语音合成失败，改用系统语音: %s", _explain(e))
                out = out.with_suffix(".m4a")
                if out.exists() and out.stat().st_size > 0:
                    return out
        await _mac_say(text, out)
    return out


def _explain(e: Exception) -> str:
    if isinstance(e, InvalidStatus):
        code = e.response.status_code
        return f"阿里云拒绝连接(HTTP {code})" + ("，DASHSCOPE_API_KEY 无效或没开通服务" if code in (401, 403) else "")
    return str(e) or type(e).__name__


async def asr_pcm16k(pcm: bytes) -> str:
    """16kHz 单声道 16bit PCM → 文字。"""
    if not config.DASHSCOPE_API_KEY:
        raise VoiceError("没有配置 DASHSCOPE_API_KEY，语音识别不可用，请先用打字测试")
    try:
        return await _asr(pcm)
    except (WebSocketException, OSError, asyncio.TimeoutError) as e:
        raise VoiceError(_explain(e)) from e


async def _asr(pcm: bytes) -> str:
    task_id = uuid.uuid4().hex
    sentences: dict = {}
    async with connect(WS_URL, additional_headers=_headers(), max_size=None, open_timeout=15) as ws:
        await ws.send(json.dumps({
            "header": {"action": "run-task", "task_id": task_id, "streaming": "duplex"},
            "payload": {
                "task_group": "audio", "task": "asr", "function": "recognition", "model": config.ASR_MODEL,
                "parameters": {"format": "pcm", "sample_rate": 16000, "language_hints": ["zh"]},
                "input": {},
            },
        }))
        async for msg in ws:
            if isinstance(msg, bytes):
                continue
            data = json.loads(msg)
            name = data["header"].get("event")
            if name == "task-started":
                for i in range(0, len(pcm), 3200):  # 每 100ms 一包
                    await ws.send(pcm[i:i + 3200])
                await ws.send(json.dumps({
                    "header": {"action": "finish-task", "task_id": task_id, "streaming": "duplex"},
                    "payload": {"input": {}},
                }))
            elif name == "result-generated":
                s = (data.get("payload", {}).get("output") or {}).get("sentence") or {}
                if s.get("text") is not None:
                    sentences[s.get("sentence_id", s.get("begin_time", 0))] = s["text"]
            elif name == "task-finished":
                break
            elif name == "task-failed":
                h = data["header"]
                raise VoiceError(f"语音识别失败: {h.get('error_code')} {h.get('error_message')}")
    return "".join(sentences[k] for k in sorted(sentences)).strip()
