#!/bin/bash
# 启动 Demo：浏览器打开 http://localhost:8770
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q fastapi uvicorn httpx feedparser python-dotenv websockets anthropic; }
[ -f .env ] || cp .env.example .env
[ -d library ] && [ -n "$(ls library 2>/dev/null)" ] || bash tools/make_sample_library.sh
unset ANTHROPIC_BASE_URL   # 不继承外部环境，Claude 地址以 .env 为准
exec .venv/bin/uvicorn app.server:app --host 0.0.0.0 --port "${PORT:-8770}"
