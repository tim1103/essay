"""应用工厂：配置、数据库、蓝图、CSRF、安全响应头、后台维护线程。"""
from __future__ import annotations

import os
import threading
from datetime import timedelta

from flask import Flask, jsonify, render_template, request

from . import convert, db as dbmod
from .config import load_config
from .security import csrf_token, csrf_valid, current_student, current_teacher, hash_password
from .utils import FORMAT_LABEL, ensure_dir, human_size, parse_ts

__version__ = "1.9.0"

_maintenance_started = False


class BasePathMiddleware:
    """让应用可以挂在子路径下（如 http://host:8792/battle/）。

    原理：把 URL 前缀搬进 WSGI 的 SCRIPT_NAME，再从 PATH_INFO 里剥掉。
    Flask/Werkzeug 生成 URL（url_for、redirect）时会自动带上 SCRIPT_NAME，
    所以模板、静态资源、表单 action 都不用改。

    base_path 为空时本中间件不参与（等价于根路径部署）。
    """

    def __init__(self, wsgi_app, base_path: str):
        self.wsgi_app = wsgi_app
        self.base = (base_path or "").rstrip("/")

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO") or "/"
        method = (environ.get("REQUEST_METHOD") or "GET").upper()

        if path == self.base:
            # /battle → /battle/，避免相对路径解析错位
            location = self.base + "/"
            qs = environ.get("QUERY_STRING")
            if qs:
                location += "?" + qs
            start_response("308 Permanent Redirect", [("Location", location), ("Content-Length", "0")])
            return [b""]

        if path.startswith(self.base + "/"):
            script = (environ.get("SCRIPT_NAME") or "").rstrip("/")
            # 幂等：上游（反向代理、测试客户端按 APPLICATION_ROOT 预设的 SCRIPT_NAME）
            # 可能已经设过这个前缀，再叠一次就会变成 /battle/battle。
            if not (script == self.base or script.endswith(self.base)):
                environ["SCRIPT_NAME"] = script + self.base
            environ["PATH_INFO"] = path[len(self.base):] or "/"
            return self.wsgi_app(environ, start_response)

        # 剩余情况：访问的是「没带前缀」的地址，重定向到带前缀的同一路径。
        # 只对 GET/HEAD 做，POST 之类直接交给下游（避免丢失请求体）。
        if method in ("GET", "HEAD"):
            if "bp_redirected=1" in (environ.get("HTTP_COOKIE") or ""):
                # 已经重定向过一次还是没带前缀：说明上游代理把前缀剥掉了，
                # 而 config.ini 又配了 base_path（二者不能同时用）。
                # 再跳一次就会无限循环，这里直接交给下游，让它返回 404。
                return self.wsgi_app(environ, start_response)
            location = self.base + path
            qs = environ.get("QUERY_STRING")
            if qs:
                location += "?" + qs
            start_response(
                "302 Found",
                [
                    ("Location", location),
                    ("Content-Length", "0"),
                    ("Set-Cookie", "bp_redirected=1; Path=/; Max-Age=30; SameSite=Lax"),
                ],
            )
            return [b""]
        return self.wsgi_app(environ, start_response)


def create_app(config_path: str | None = None) -> Flask:
    cfg = load_config(config_path)
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config.update(cfg)
    base_path = cfg.get("BASE_PATH") or ""
    app.config.update(
        SESSION_COOKIE_NAME="essay_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=False,  # HTTP 内网部署，不加 Secure（§11.1）
        SESSION_COOKIE_PATH=(base_path or "/"),  # 子路径部署时避免与同域其它应用串 cookie
        APPLICATION_ROOT=(base_path or "/"),
        PERMANENT_SESSION_LIFETIME=timedelta(days=cfg["SESSION_DAYS"]),
        MAX_CONTENT_LENGTH=cfg["MAX_CONTENT_LENGTH"],
        TEMPLATES_AUTO_RELOAD=True,
        JSON_AS_ASCII=False,
        TRAP_HTTP_EXCEPTIONS=False,
    )
    app.json.ensure_ascii = False

    # 子路径部署：必须在注册蓝图之前包好 wsgi_app（蓝图本身与前缀无关）
    if base_path:
        app.wsgi_app = BasePathMiddleware(app.wsgi_app, base_path)

    for key in ("DATA_DIR", "FILES_DIR", "PREVIEW_DIR", "TMP_DIR", "DB_DIR", "LOG_DIR"):
        ensure_dir(app.config[key])

    dbmod.init_schema(app.config["DB_PATH"], hash_password("123456"))
    dbmod.ensure_columns(app.config["DB_PATH"])
    for action in dbmod.migrate_legacy_data(app.config["DB_PATH"]):
        print(f"[migrate] {action}", flush=True)
    dbmod.init_app(app)
    convert.init_app(app)

    # ---------------- 蓝图 ----------------
    from .api.auth import bp as auth_bp
    from .api.student import bp as student_bp
    from .api.files_api import bp as files_bp
    from .api.teacher import bp as teacher_bp
    from .api.teacher_api import bp as teacher_api_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(files_bp)
    app.register_blueprint(teacher_bp)
    app.register_blueprint(teacher_api_bp)

    # ---------------- 插件运行层 ----------------
    # 必须在 CSRF 守卫之前初始化：插件请求要先缓存 body，
    # 否则主站解析过 form/json 之后插件就读不到请求体了。
    if app.config.get("PLUGIN_ENABLED", True):
        from . import plugins as plugins_mod

        plugins_mod.init_app(app)

    # ---------------- 请求钩子 ----------------
    @app.before_request
    def _guard():
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not csrf_valid():
            # 插件的写请求一律给 JSON：/plug/* 是给插件的 fetch 用的，
            # 返回 "页面已过期" 的 HTML 会让 `r.json()` 直接抛解析错误。
            if request.path.startswith("/api/") or request.path.startswith("/plug/"):
                return jsonify({"error": "csrf", "message": "页面已过期，请刷新后重试"}), 400
            return render_template("error.html", title="请求已过期", message="页面已过期，请刷新后重试。"), 400
        return None

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "font-src 'self'; frame-src 'self'; worker-src 'self' blob:; "
            "object-src 'none'; base-uri 'none'; form-action 'self'",
        )
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if request.path.startswith(("/view/", "/grades", "/api/")):
            resp.headers.setdefault("X-Frame-Options", "DENY")
        else:
            resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        if resp.mimetype == "text/html":
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    # ---------------- 模板工具 ----------------
    @app.context_processor
    def _inject():
        return {
            "csrf_token": csrf_token(),
            "student": current_student(),
            "teacher": current_teacher(),
            "app_version": __version__,
            "app_base": request.script_root or "",
            "fmt_label": FORMAT_LABEL,
        }

    @app.template_filter("dt")
    def _dt(value, fmt="%Y-%m-%d %H:%M"):
        d = parse_ts(value) if isinstance(value, str) else value
        return d.strftime(fmt) if d else ""

    @app.template_filter("d")
    def _d(value):
        d = parse_ts(value) if isinstance(value, str) else value
        return d.strftime("%Y-%m-%d") if d else ""

    @app.template_filter("fsize")
    def _fsize(value):
        return human_size(value)

    @app.template_filter("nl2br")
    def _nl2br(value):
        from markupsafe import escape

        return escape(value or "").replace("\n", "<br>")

    @app.template_filter("action")
    def _action(value):
        """审计动作码 → 中文文案（模板里不再直接暴露 teacher_login 这类内部标识）。"""
        from .utils import ACTION_LABEL

        return ACTION_LABEL.get(value, value or "")

    @app.template_filter("audit_detail")
    def _audit_detail(value):
        """审计 detail → 中文（把 plugin:<pid>:<key>=<value> 这类内部标识写清楚）。"""
        from .utils import audit_detail

        return audit_detail(value)

    # ---------------- 错误页 ----------------
    @app.errorhandler(404)
    def _404(e):
        if request.path.startswith("/api/"):
            return jsonify({"error": "not_found", "message": "资源不存在"}), 404
        return render_template("error.html", title="页面不存在", message="你访问的页面不存在或已被移除。"), 404

    @app.errorhandler(413)
    def _413(e):
        if request.path.startswith("/api/"):
            return jsonify({"error": "too_large", "message": "上传内容超出上限"}), 413
        return render_template("error.html", title="文件过大", message="上传内容超出平台上限。"), 413

    @app.errorhandler(500)
    def _500(e):
        if request.path.startswith("/api/"):
            return jsonify({"error": "server_error", "message": "服务器内部错误"}), 500
        return render_template("error.html", title="服务器错误", message="服务器处理出错，请稍后重试。"), 500

    _start_maintenance(app)

    # ---------------- 恢复已安装插件 ----------------
    # 放在 create_app 末尾：此时路由表已固定，插件只进注册表，不需要重启。
    if app.config.get("PLUGIN_ENABLED", True):
        try:
            from . import plugins as plugins_mod

            restored = plugins_mod.restore(app)
            if restored:
                print(f"[plugins] 已加载插件：{'、'.join(restored)}", flush=True)
        except Exception as exc:  # pragma: no cover - 插件起不来不影响主站
            print(f"[plugins] 插件加载失败：{exc}", flush=True)

    return app


def _start_maintenance(app):
    global _maintenance_started
    if _maintenance_started or app.config.get("TESTING"):
        return
    _maintenance_started = True

    def loop():
        import time

        from .stats import sweep_stale_sessions
        from .uploads import sweep_expired, sweep_nonces

        while True:
            time.sleep(600)  # 每 10 分钟
            try:
                with app.app_context():
                    n = sweep_expired(app)
                    sweep_nonces(app)
                    sweep_stale_sessions(10)
                    dbmod.sweep_item_reads()
                    if n:
                        print(f"[maintenance] 清理过期上传暂存 {n} 个", flush=True)
            except Exception as exc:  # pragma: no cover
                print(f"[maintenance] 清理失败: {exc}", flush=True)

    threading.Thread(target=loop, name="maintenance", daemon=True).start()
