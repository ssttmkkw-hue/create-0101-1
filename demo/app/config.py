import os
import shutil
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=True)

ON_RENDER = bool(os.getenv("RENDER"))      # Render 会自动设这个变量
if ON_RENDER:
    os.environ.setdefault("TZ", "Asia/Shanghai")   # Render 的机器是 UTC 时间
    time.tzset()

SEED = ROOT / "data"                       # 随代码发布的资料：电台、新闻源、专辑目录、远程设置
DATA = Path(os.getenv("DATA_DIR") or SEED)  # 运行中产生的数据；挂了持久磁盘就把 DATA_DIR 指过去
LIBRARY = ROOT / "library"
CACHE = DATA / "cache"
WEB = ROOT / "web"
for d in (DATA, LIBRARY, CACHE / "tts", CACHE / "news", CACHE / "ai"):
    d.mkdir(parents=True, exist_ok=True)
if DATA != SEED:
    for _n in ("podcasts.json", "found_stations.json"):      # 会边用边长大的目录，第一次从随代码的那份开始
        if (SEED / _n).exists() and not (DATA / _n).exists():
            shutil.copy(SEED / _n, DATA / _n)


def env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


DEEPSEEK_API_KEY = env("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = env("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
DEEPSEEK_MODEL = env("DEEPSEEK_MODEL", "deepseek-chat")

CLAUDE_API_KEY = env("CLAUDE_API_KEY") or env("ANTHROPIC_API_KEY")
if not CLAUDE_API_KEY and not ON_RENDER:
    # 不把 key 复制进项目：从本机的 key 文件里读（一行 ANTHROPIC_API_KEY=...）
    _kf = Path(env("CLAUDE_KEY_FILE", str(Path.home() / "claude-api-key.env"))).expanduser()
    if _kf.is_file():
        for _line in _kf.read_text().splitlines():
            _k, _, _v = _line.partition("=")
            if _k.strip() in ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY") and _v.strip():
                CLAUDE_API_KEY = _v.strip().strip('"').strip("'")
                break
# 显式给默认值，避免继承到外部环境里的 ANTHROPIC_BASE_URL
CLAUDE_BASE_URL = env("CLAUDE_BASE_URL", "https://api.anthropic.com").rstrip("/")
CLAUDE_MODEL = env("CLAUDE_MODEL", "claude-opus-5-5")

# 自建的阿里云函数网关：POST {model, messages, …} → {reply}，不需要 key。地址等于钥匙，只放环境变量，不进仓库
API_URL = env("API_URL").strip("\"'").rstrip("/")
if API_URL and not API_URL.startswith("http"):
    API_URL = "https://" + API_URL
GATEWAY_MODEL = env("AI_MODEL", "qwen4-max")
GATEWAY_FAST_MODEL = env("AI_MODEL_FAST", "qwen-plus")    # 听懂指令用快的

AI_DAILY_CALLS = int(env("AI_DAILY_CALLS", "500"))        # 每天最多调用几次大模型，防止意外花钱
ACCESS_CODE = env("ACCESS_CODE")                          # 访问码；本机调试可以不设，Render 上必须设
NEWS_PREWARM = env("NEWS_PREWARM", "1") == "1"            # 提前生成新闻。免费档会反复休眠醒来，要关掉免得重复花钱
SYNC_MIN = int(env("SYNC_MIN", "30"))                     # 平板多久来对一次表（分钟）

WRITER = env("WRITER", "deepseek").lower()
HOME_CITY = env("HOME_CITY", "北京")  # 爸爸住的城市，问天气不说城市时用它

DASHSCOPE_API_KEY = env("DASHSCOPE_API_KEY")
TTS_MODEL = env("TTS_MODEL", "cosyvoice-v2")
TTS_VOICE = env("TTS_VOICE", "longxiaochun_v2")
TTS_RATE = float(env("TTS_RATE", "0.9") or 0.9)
ASR_MODEL = env("ASR_MODEL", "paraformer-realtime-v2")


def status() -> dict:
    return {
        "deepseek": bool(DEEPSEEK_API_KEY),
        "claude": bool(CLAUDE_API_KEY),
        "gateway": bool(API_URL),
        "dashscope": bool(DASHSCOPE_API_KEY),
        "writer": (WRITER if (WRITER == "claude" and CLAUDE_API_KEY) else
                   "deepseek" if DEEPSEEK_API_KEY else "claude" if CLAUDE_API_KEY else "云函数网关" if API_URL else "无（模板）"),
        "tts": f"阿里云 {TTS_MODEL}/{TTS_VOICE}" if DASHSCOPE_API_KEY else "未配置" if ON_RENDER else "macOS 系统语音（降级）",
        "asr": f"阿里云 {ASR_MODEL}" if DASHSCOPE_API_KEY else "未配置（只能打字）",
    }
