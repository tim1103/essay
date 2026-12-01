"""插件代理：/plug/<plugin_id>/… → 插件自己的 Flask 应用。

要点：
1. 路由在 create_app() 里**静态注册一次**（Flask 3.x 禁止运行时改路由）；
   插件的增删只影响注册表，不影响路由表 —— 这是"无需重启"的关键。
2. 身份透传：主站会话 → environ["essay.identity"]，插件无法伪造。
3. CSRF：沿用主站守卫（插件的写操作要带主站 CSRF token，见 ctx.csrf_token()）。
4. 异常隔离：插件抛错只影响该次请求，不会拖垮主站。
"""
from __future__ import annotations

import io
import sys
import traceback

from flask import Blueprint, Response, current_app, jsonify, render_template, request, session

bp = Blueprint("plugins", __name__, url_prefix="/plug")


def _identity() -> dict:
    """当前访问者身份（来自主站会话）。"""
    role = session.get("role")
    if role == "student":
        return {"role": "student", "sub": session.get("sub")}
    if role == "teacher":
        return {"role": "teacher", "sub": session.get("sub")}
    return {"role": None, "sub": None}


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

    registry = get_registry()
    handle = registry.get(pid)
    if handle is None:
        msg = "该插件未安装或已停用"
        if request.path.startswith("/plug/") and request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"error": "plugin_unavailable", "message": msg}), 404
        return render_template("error.html", title="插件不可用", message=msg + "。"), 404

    identity = _identity()
    role_err = _role_error(handle, sub, identity)
    if role_err:
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"error": "forbidden", "message": role_err}), 403
        return render_template("error.html", title="无权访问", message=role_err + "。"), 403

    environ = _plugin_environ(pid, sub, identity)
    captured: dict = {}

    def start_response(status, headers, exc_info=None):
        captured["status"] = status
        captured["headers"] = headers

    try:
        body = b"".join(handle.app(environ, start_response))
    except Exception:
        traceback.print_exc()
        return render_template(
            "error.html", title="插件出错了",
            message=f"插件「{handle.name}」处理请求时发生异常，主站已隔离该错误。",
        ), 502

    status_line = captured.get("status", "500 Internal Server Error")
    try:
        status_code = int(str(status_line).split()[0])
    except (TypeError, ValueError):
        status_code = 500
    headers = captured.get("headers") or []
    resp = Response(body, status=status_code, headers=headers)
    resp.headers["X-Plugin-Id"] = pid
    return resp


class Headers:
    """保留占位：插件返回的 header 已是 WSGI 形式，直接透传即可。"""


def _norm_path(path: str) -> str:
    """规范化路径用于视图匹配：去掉尾部斜杠，空路径视为根。"""
    p = "/" + (path or "").strip("/")
    return p


def _role_error(handle, sub: str, identity: dict) -> str:
    """按 manifest 声明的视图做角色校验。

    宿主层面的强制保护：插件作者声明了 teacher_views / student_views，
    就意味着"这个入口只给对应角色看"。插件自己漏判时，这里兜住。
    """
    if not handle:
        return ""
    role = (identity or {}).get("role")
    if role not in ("teacher", "student"):
        return "请先登录"
    path = _norm_path(sub)
    for view in handle.manifest.teacher_views:
        if _norm_path(view.path) == path:
            if role != "teacher":
                return "该页面仅教师可访问"
            return ""
    for view in handle.manifest.student_views:
        if _norm_path(view.path) == path:
            if role != "student":
                return "该页面仅学生可访问"
            return ""
    return ""


@bp.route("/<pid>/", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@bp.route("/<pid>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@bp.route("/<pid>/<path:sub>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def proxy(pid: str, sub: str = ""):
    return dispatch(pid, sub)
