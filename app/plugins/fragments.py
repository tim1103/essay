"""插件视图片段注入：把插件的 HTML 片段内联到主页面（替代 iframe）。

为什么不用 iframe：平板浏览器的 iframe 存在阉割，而"跨文档边界"会带来高度自适应失效、
软键盘遮挡、滚动穿透、样式要跨文档注入等一系列兼容问题。片段注入让插件 UI 与主页面
完全同构——同一套 Jinja、同一套 CSS 变量、同一个滚动容器、同一个 visualViewport 处理。

实现：同一次请求内，以 WSGI 方式直接调用插件的 Flask 应用取回 HTML 片段
（不开网络、不建浏览器请求、不切换 URL）。
"""
from __future__ import annotations

import io
import sys
import time

from flask import request, session


def _identity() -> dict:
    role = session.get("role")
    if role in ("student", "teacher"):
        return {"role": role, "sub": session.get("sub")}
    return {"role": None, "sub": None}


def call_fragment(pid: str, path: str, method: str = "GET", query: str = "",
                  body: bytes | None = None, content_type: str | None = None,
                  identity: dict | None = None):
    """调用插件的某个路由取回响应体。返回 (状态码, 文本)。"""
    from . import get_registry

    handle = get_registry().get(pid)
    if handle is None:
        return 404, ""

    ident = identity if identity is not None else _identity()
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path or "/",
        "QUERY_STRING": query or "",
        "SERVER_NAME": "localhost",
        "SERVER_PORT": "80",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "HTTP_HOST": request.host,
        "wsgi.url_scheme": "http",
        "SCRIPT_NAME": f"/plug/{pid}",
        "HTTP_COOKIE": request.headers.get("Cookie", ""),
        "HTTP_X_REQUESTED_WITH": "XMLHttpRequest",
        "HTTP_USER_AGENT": request.headers.get("User-Agent", ""),
        "HTTP_REFERER": request.referrer or "",
        "REMOTE_ADDR": request.remote_addr,
        "essay.identity": ident,
        "essay.csrf": session.get("csrf") or "",
        "essay.internal": "1",
        "wsgi.input": io.BytesIO(body or b""),
        "wsgi.errors": sys.stderr,
        "wsgi.version": (1, 0),
        "wsgi.multithread": True,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
    }
    if content_type:
        environ["CONTENT_TYPE"] = content_type
    if body:
        environ["CONTENT_LENGTH"] = str(len(body))

    captured: dict = {}

    def start_response(status, headers, exc_info=None):
        captured["status"] = status
        captured["headers"] = headers

    started = time.perf_counter()
    ok = False
    try:
        raw = b"".join(handle.app(environ, start_response))
        ok = True
    except Exception:
        import traceback
        traceback.print_exc()
        handle.record(False, (time.perf_counter() - started) * 1000)
        return 500, ""
    finally:
        try:
            # 请求结束就回收本线程的插件连接，避免长跑进程里连接越积越多
            handle.ctx.close_db()
        except Exception:
            pass
    try:
        status = int(str(captured.get("status", "200 OK")).split()[0])
    except (TypeError, ValueError):
        status = 200
    # 失败也要计数：以前这里写死 True，「插件运行」看板的错误率永远是 0
    handle.record(ok and status < 500, (time.perf_counter() - started) * 1000)
    return status, raw.decode("utf-8", "replace")


def render_view(pid: str, path: str, identity: dict | None = None) -> dict:
    """取回插件视图片段。返回 {"ok", "html", "status"}。"""
    status, html = call_fragment(pid, path, identity=identity)
    return {"ok": status < 400, "status": status, "html": html}
