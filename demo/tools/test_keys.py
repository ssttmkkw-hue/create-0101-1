"""一键自检：填好 .env 后运行  .venv/bin/python -m tools.test_keys
逐项验证：DeepSeek 意图识别 / AI 写新闻稿 / 阿里云语音合成 / 阿里云语音识别。
"""
import asyncio
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config, content, intent, llm, resources, voice  # noqa: E402

# (说的话, 期望的工具名) —— 覆盖口语、错别字、模糊说法
CASES = [
    ("我想听单田芳的隋唐演义", "play_library"),
    ("隋唐演艺第二回", "play_library"),  # 识别错别字
    ("来段评书吧", "resume_last"),
    ("接着听昨天那个书", "resume_last"),
    ("把中央台打开", "play_radio"),
    ("我想听听广播里的新闻直播", "play_radio"),
    ("今天有啥新闻", "play_news"),
    ("国际上最近有什么大事", "play_news"),
    ("给我讲讲淝水之战", "ai_program"),
    ("岳飞是怎么死的", "ai_program"),
    ("声音太小了听不清", "control"),
    ("换一个", "control"),
    ("半小时以后自动关了吧", "control"),
    ("先停一下", "control"),
    ("有没有刘兰芳的岳飞传", "chat"),  # 库里没有，应如实说明而不是乱放
    ("今天几号了", "chat"),
]


def ok(b):
    return "✅" if b else "❌"


async def test_intent():
    print("\n━━ 1. AI 意图识别（DeepSeek 优先，没有则用 Claude）━━")
    if not (config.DEEPSEEK_API_KEY or config.CLAUDE_API_KEY):
        print("跳过：DeepSeek 和 Claude 都没配")
        return
    works, st = resources.scan_library(), resources.stations()
    hit, times = 0, []
    for text, want in CASES:
        t0 = time.time()
        name, args, src = await intent.understand(text, works, st, {"title": "中国之声（直播）", "kind": "radio", "station_id": "zgzs"})
        times.append(time.time() - t0)
        good = name == want or (want == "resume_last" and name == "play_library")
        hit += good
        print(f"{ok(good)} {text:<16} → {name} {args} [{src} {times[-1]:.1f}s]")
    print(f"命中 {hit}/{len(CASES)}，平均 {sum(times) / len(times):.1f} 秒")


async def test_writer():
    print("\n━━ 2. AI 写新闻稿 ━━")
    if not (config.DEEPSEEK_API_KEY or config.CLAUDE_API_KEY):
        print("跳过：DeepSeek 和 Claude 都没配")
        return
    items = await content.fetch_news()
    print(f"抓到新闻 {len(items)} 条")
    for who in ("deepseek", "claude"):
        if (who == "deepseek" and not config.DEEPSEEK_API_KEY) or (who == "claude" and not config.CLAUDE_API_KEY):
            continue
        t0 = time.time()
        try:
            if who == "claude":
                script = await llm.claude_write(content.NEWS_SYSTEM, content.news_prompt(items, "综合"))
            else:
                msg = await llm.deepseek_chat([{"role": "system", "content": content.NEWS_SYSTEM},
                                               {"role": "user", "content": content.news_prompt(items, "综合")}], max_tokens=4000)
                script = msg["content"]
            out = config.CACHE / "news" / f"sample_{who}.txt"
            out.write_text(script, "utf-8")
            print(f"✅ {who}: {len(script)} 字，{time.time() - t0:.0f} 秒 → {out}")
            print("   开头：" + script[:120].replace("\n", " "))
        except llm.LLMUnavailable as e:
            print(f"❌ {who}: {e}")


async def test_voice():
    print("\n━━ 3. 阿里云语音合成 / 识别 ━━")
    if not config.DASHSCOPE_API_KEY:
        print("跳过：没有 DASHSCOPE_API_KEY")
        return
    t0 = time.time()
    try:
        p = await voice.tts_file("爸，今天降温了，出门记得多穿点。下面为您播放单田芳的评书，隋唐演义第三回。")
        print(f"✅ 合成：{p.stat().st_size // 1024}KB，{time.time() - t0:.1f} 秒 → {p}（可以打开听听音色）")
    except voice.VoiceError as e:
        print(f"❌ 合成：{e}")
    # 识别：用 macOS 语音生成一段 16k PCM 当作"爸爸说话"
    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "q.wav"
        subprocess.run(["say", "-v", "Tingting", "-o", str(wav), "--data-format=LEI16@16000", "我想听单田芳的隋唐演义第二回"], check=True)
        with wave.open(str(wav)) as w:
            pcm = w.readframes(w.getnframes())
    t0 = time.time()
    try:
        text = await voice.asr_pcm16k(pcm)
        print(f"{ok('隋唐' in text)} 识别：「{text}」，{time.time() - t0:.1f} 秒")
    except voice.VoiceError as e:
        print(f"❌ 识别：{e}")


async def main():
    print("配置：", config.status())
    await test_intent()
    await test_writer()
    await test_voice()


if __name__ == "__main__":
    asyncio.run(main())
