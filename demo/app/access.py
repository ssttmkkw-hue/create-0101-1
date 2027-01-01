"""访问码：整个网站只认知道访问码的人和设备。

平板外壳每个请求带 X-Access 请求头（和 cookie）；浏览器第一次打开时输入一次，之后靠 cookie。
"""
import hashlib
import hmac
from urllib.parse import quote, unquote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import config

MIN_LEN = 10

PAGE = """<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>爸爸的收音机</title><style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#D9ECFF;font-family:sans-serif}
form{width:86%%;max-width:380px}input,button{width:100%%;box-sizing:border-box;border:0;border-radius:20px;font-size:22px;padding:18px;margin:8px 0}
button{background:#1E7BF0;color:#fff;font-weight:700}p{color:#D8452E;text-align:center;font-size:18px}</style>
<form method="post" action="/login"><input name="code" type="password" placeholder="访问码" autofocus><button>进入</button><p>%s</p></form></html>"""


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(a.encode()).digest(), hashlib.sha256(b.encode()).digest())


def install(app: FastAPI):
    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.post("/login")
    async def login(request: Request):
        body = (await request.body())[:2000].decode("utf-8", "ignore")
        code = unquote(body.partition("code=")[2].replace("+", " ")).strip()
        if not config.ACCESS_CODE or not _same(code, config.ACCESS_CODE):
            return HTMLResponse(PAGE % "访问码不对", 401)
        r = RedirectResponse("/app/", 303)
        r.set_cookie("access", quote(code, safe=""), max_age=400 * 86400, httponly=True, samesite="lax", secure=config.ON_RENDER)
        return r

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)
        if config.ON_RENDER and len(config.ACCESS_CODE) < MIN_LEN:       # 忘了设就整个关着，不能裸奔
            return JSONResponse({"detail": f"请先在 Render 的环境变量里设置 ACCESS_CODE（至少 {MIN_LEN} 位）"}, 503)
        if not config.ACCESS_CODE or request.url.path == "/login":
            return await call_next(request)
        given = request.headers.get("x-access") or request.cookies.get("access") or ""
        if _same(unquote(given), config.ACCESS_CODE):
            return await call_next(request)
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return HTMLResponse(PAGE % "", 401)
        return JSONResponse({"detail": "需要访问码"}, 401)
