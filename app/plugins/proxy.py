"""插件代理：/plug/<plugin_id>/… → 插件自己的 Flask 应用。

要点：
1. 路由在 create_app() 里**静态注册一次**（Flask 3.x 禁止运行时改路由）；
   插件的增删只影响注册表，不影响路由表 —— 这是"无需重启"的关键。
2. 身份透传：主站会话 → environ["essay.identity"]，插件无法伪造。
3. CSRF：沿用主站守卫（插件的写操作要带主站 CSRF token，见 ctx.csrf_token()）。
4. 异常隔离：插件抛错只影响该次请求，不会拖垮主站。
5. 宿主不透传插件的 `Set-Cookie: essay_session` —— 否则插件能借宿主 SECRET_KEY
   伪造教师会话，等于绕过整套登录。
"""
from __future__ import annotations

import time
import traceback

from flask import Blueprint, Response, jsonify, render_template, request, session

bp = Blueprint("plugins", __name__, url_prefix="/plug")

# 主站会话 cookie 名（插件响应里出现它就丢弃）
_HOST_COOKIE = "essay_session"


def _identity() -> dict:
    """当前访问者身份（来自主站会话）。"""
    role = session.get("role")
    if role == "student":
        return {"role": "student", "sub": session.get("sub")}
    if role == "teacher":
        return {"role": "teacher", "sub": session.get("sub")}
    return {"role": None, "sub": None}


def _wants_json() -> bool:
    """这个请求期望 JSON 错误体吗？

    以前的实现只看非标准的 ``X-Requested-With: fetch``，而浏览器 ``fetch()``
    **不会**自动带这个头 —— 插件写 `r.json()` 遇到 403 拿到 HTML，报
    "Unexpected token '<'"，非常难查。现在同时看 `Accept` 与标准的
    ``Sec-Fetch-Mode``（fetch 请求会是 cors / same-origin）。
    """
    from ..security import wants_json

    if wants_json():
        return True
    return (request.headers.get("Sec-Fetch-Mode") or "").lower() in ("cors", "same-origin")


def _plugin_environ(pid: str, sub: str, identity: dict) -> dict:
    """构造转发给插件的 WSGI environ。"""
    environ = request.environ.copy()
    environ["PATH_INFO"] = "/" + (sub or "")
    environ["SCRIPT_NAME"] = (environ.get("SCRIPT_NAME") or "") + f"/plug/{pid}"
    environ["essay.identity"] = identity
    environ["essay.csrf"] = session.get("csrf") or ""
    return environ


def dispatch(pid: str, sub: str):
    """把一次请求转交给插件，返回 Flask Response。"""
    from . import get_registry
    from .manifest import PLUGIN_ID_RE

    if not PLUGIN_ID_RE.match(pid or ""):
        return _error("插件不存在", "插件 id 不合法。", 404)

    registry = get_registry()
    handle = registry.get(pid)
    if handle is None:
        return _error("插件不可用", "该插件未安装或已停用。", 404)

    identity = _identity()
    role_err = _role_error(handle, sub, identity)
    if role_err:
        return _error("无权访问", role_err + "。", 403)

    environ = _plugin_environ(pid, sub, identity)
    captured: dict = {}

    def start_response(status, headers, exc_info=None):
        captured["status"] = status
        captured["headers"] = headers

    started = time.perf_counter()
    ok = False
    try:
        body = b"".join(handle.app(environ, start_response))
        ok = True
    except Exception:
        traceback.print_exc()
        handle.record(False, (time.perf_counter() - started) * 1000)
        return _error(
            "插件出错了",
            f"插件「{handle.name}」处理请求时发生异常，主站已隔离该错误。",
            502,
        )
    finally:
        try:
            # 请求结束回收本线程的插件连接（长跑进程里 16 个线程各留 2 条连接是常态）
            handle.ctx.close_db()
        except Exception:
            pass

    status_line = captured.get("status", "500 Internal Server Error")
    try:
        status_code = int(str(status_line).split()[0])
    except (TypeError, ValueError):
        status_code = 500
    # 失败也要计数：插件抛异常会被 Flask 转成 500 响应（不是异常冒泡到这里），
    # 所以按状态码判定；否则看板的错误率永远是 0。
    handle.record(not _is_failure(ok, status_code), (time.perf_counter() - started) * 1000)
    headers = _safe_headers(captured.get("headers") or [])
    resp = Response(body, status=status_code, headers=headers)
    resp.headers["X-Plugin-Id"] = pid
    return resp


def _is_failure(ok: bool, status_code: int) -> bool:
    """这次请求算不算失败（抛了异常 or 返回 5xx）。"""
    return (not ok) or status_code >= 500


def _safe_headers(headers) -> list:
    """过滤插件响应头：不允许多个宿主会话 cookie、不允许多个 CSP。

    插件既然拿到同一个 SECRET_KEY，就能自己造一个 ``essay_session`` ——
    如果这个 Set-Cookie 被透传给浏览器，等于插件可以把自己升级成教师身份。
    """
    out = []
    for key, value in headers:
        lowered = (key or "").lower()
        if lowered == "set-cookie" and _HOST_COOKIE in str(value):
            continue
        # 插件不能覆盖主站的 CSP（否则等于自己给自己开闸）
        if lowered == "content-security-policy":
            continue
        out.append((key, value))
    return out


def _error(title: str, message: str, status: int):
    if _wants_json():
        return jsonify({"error": title, "message": message}), status
    return render_template("error.html", title=title, message=message), status


def _norm_path(path: str) -> str:
    """规范化路径用于视图匹配：去掉尾部斜杠，空路径视为根。"""
    return "/" + (path or "").strip("/")


def _role_error(handle, sub: str, identity: dict) -> str:
    """按 manifest 声明的视图做角色校验。

    宿主层面的强制保护：插件作者声明了 teacher_views / student_views，
    就意味着"这个入口只给对应角色看"。插件自己漏判时，这里兜住。

    匹配规则：**前缀匹配**（根路径 ``/`` 除外，只精确匹配），并且取最长的那条视图。
    早期实现是精确匹配，学生访问教师视图的子路径（``/plug/x/dash/detail``）
    会绕过检查直接 200 —— 这是实打实的越权。

    根路径特殊处理：``vp.rstrip("/") + "/"`` 在 ``vp == "/"`` 时会退化成 ``"/"``，
    于是 ``path.startswith("/")`` 对**任何**路径都成立 —— 声明一个
    ``path: "/"`` 的教师视图会让插件自己的全部 API（含学生端 API）都变成教师专属，
    与手册 §5.1「未声明的路径不限制」相悖。所以根路径只匹配它自己。
    """
    if not handle:
        return ""
    role = (identity or {}).get("role")
    if role not in ("teacher", "student"):
        return "请先登录"
    path = _norm_path(sub)

    candidates: list[tuple[str, str]] = []
    for view in handle.manifest.teacher_views:
        candidates.append((_norm_path(view.path), "teacher"))
    for view in handle.manifest.student_views:
        candidates.append((_norm_path(view.path), "student"))

    matched = [
        (vp, vrole) for vp, vrole in candidates
        if path == vp or (vp != "/" and path.startswith(vp.rstrip("/") + "/"))
    ]
    if not matched:
        return ""
    longest = max(len(vp) for vp, _ in matched)
    roles = {vrole for vp, vrole in matched if len(vp) == longest}
    if role in roles:
        return ""
    if "teacher" in roles:
        return "该页面仅教师可访问"
    return "该页面仅学生可访问"


@bp.route("/<pid>/", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@bp.route("/<pid>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@bp.route("/<pid>/<path:sub>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def proxy(pid: str, sub: str = ""):
    return dispatch(pid, sub)
