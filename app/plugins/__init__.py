"""插件运行层。

对外只暴露三个入口：
    init_app(app)   —— 在 create_app() 里调用一次：注册代理蓝图 + 装请求钩子
    get_registry()  —— 取插件注册表
    restore(app)    —— 服务启动时把已安装插件加载回来

设计要点：Flask 3.x 不允许运行时改路由，所以"插件热插拔"不靠动态注册蓝图，
而是「静态 catch-all 路由 + 运行时注册表」—— 路由表永远不变，插件表随时变。
"""
from __future__ import annotations

import io

from flask import jsonify, request

from .registry import PluginApiError, PluginHandle, PluginRegistry

__all__ = [
    "init_app", "get_registry", "restore", "PluginApiError", "PluginHandle",
    "PluginRegistry",
]

_registry: PluginRegistry | None = None

# 插件请求的 body 上限（防止插件 POST 把大文件塞进内存）。
# 默认 8MB，可在 config.ini 的 [plugin] max_body_mb 调整。
MAX_PLUGIN_BODY = 8 * 1024 * 1024


def get_registry() -> PluginRegistry:
    global _registry
    if _registry is None:
        _registry = PluginRegistry()
    return _registry


def init_app(app) -> None:
    """注册插件代理蓝图与请求钩子。必须在主站 CSRF 守卫之前调用。"""
    global _registry, MAX_PLUGIN_BODY
    _registry = PluginRegistry()
    MAX_PLUGIN_BODY = int(app.config.get("PLUGIN_MAX_BODY_BYTES") or MAX_PLUGIN_BODY)

    # 应用重建（测试 / 重启）时清掉上一轮的事件订阅，避免旧 ctx 被回调
    try:
        from .host_api import clear_events

        clear_events()
    except Exception:
        pass

    from .proxy import bp as proxy_bp
    app.register_blueprint(proxy_bp)

    @app.before_request
    def _cache_plugin_body():
        """插件的写操作：先把请求体缓存下来并替换成可重复读取的流。

        原因：主站的 CSRF 守卫会解析 form / json，主站解析后插件应用就读不到 body 了。
        这里提前把 body 缓存到 environ，并塞回一个新的 BytesIO，两边都能正常读。

        超过上限时明确返回 413（以前是"body 被吞掉、插件拿到空请求体 → 400"，
        作者完全不知道为什么失败）。
        """
        if not request.path.startswith("/plug/"):
            return None
        if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return None
        try:
            declared = int(request.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            declared = 0
        if declared > MAX_PLUGIN_BODY:
            return _too_large()
        try:
            body = request.get_data(cache=True, as_text=False)
        except Exception:
            return None
        if len(body) > MAX_PLUGIN_BODY:
            return _too_large()
        request.environ["essay.body"] = body
        request.environ["wsgi.input"] = io.BytesIO(body)
        return None

    def _too_large():
        message = (f"插件请求体超过上限（{MAX_PLUGIN_BODY // 1024 // 1024}MB），"
                   "可在 config.ini 的 [plugin] max_body_mb 调整")
        return jsonify({"error": "too_large", "message": message}), 413


def restore(app) -> list[str]:
    """服务启动时重新加载已安装且启用的插件。"""
    from .loader import restore_from_db
    return restore_from_db(app, get_registry())
