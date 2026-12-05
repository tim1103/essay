"""插件注册表：运行时增删插件的线程安全容器 + 插件间 API 调用。

核心设计：Flask 的路由表在第一次请求后就不能再改（Flask 3.x 硬限制），
所以插件的"热插拔"不靠动态注册蓝图，而靠这个注册表——
catch-all 路由 `/plug/<pid>/…` 始终存在，每次请求查一次表。
"""
from __future__ import annotations

import threading
import time


class PluginApiError(Exception):
    """插件间调用失败（插件不存在、API 未暴露、调用层级过深等）。"""


class PluginHandle:
    """一个已加载插件的运行时句柄。"""

    def __init__(self, pid: str, manifest, app, ctx, owned_modules=None, code_dir=None):
        self.pid = pid
        self.manifest = manifest
        self.app = app              # 插件自己的 Flask 应用
        self.ctx = ctx              # 宿主 SDK（PluginContext）
        self.owned_modules = set(owned_modules or ())
        self.code_dir = code_dir
        self.apis: dict = {}        # 插件通过 ctx.expose_api() 暴露的 API
        self.loaded_at = time.time()
        # 左导航角标（插件通过 ctx.badge(n) 设置；0 表示不显示）
        self.badge = 0
        # 运行统计（教师端「插件运行看板」用）
        self.calls = 0
        self.errors = 0
        self.total_ms = 0.0

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def version(self) -> str:
        return self.manifest.version

    def record(self, ok: bool, ms: float) -> None:
        self.calls += 1
        if not ok:
            self.errors += 1
        self.total_ms += ms

    def to_dict(self) -> dict:
        return {
            "id": self.pid,
            "name": self.manifest.name,
            "version": self.manifest.version,
            "author": self.manifest.author,
            "description": self.manifest.description,
            "permissions": list(self.manifest.permissions),
            "apis": [a.to_dict() for a in self.manifest.apis],
            "controls": [c.to_dict() for c in self.manifest.controls],
            "teacher_views": [v.to_dict() for v in self.manifest.teacher_views],
            "student_views": [v.to_dict() for v in self.manifest.student_views],
            "exposed_apis": sorted(self.apis.keys()),
            "calls": self.calls,
            "errors": self.errors,
            "avg_ms": round(self.total_ms / self.calls, 1) if self.calls else 0.0,
        }


class PluginRegistry:
    """pid → PluginHandle 的线程安全注册表。"""

    # 插件间互相调用的最大嵌套层数，防止 A→B→A 死循环
    MAX_CALL_DEPTH = 5

    def __init__(self) -> None:
        self._items: dict[str, PluginHandle] = {}
        self._lock = threading.RLock()
        self._depth = threading.local()

    # ---------------- 增删查 ----------------

    def put(self, handle: PluginHandle) -> None:
        with self._lock:
            self._items[handle.pid] = handle

    def get(self, pid: str) -> PluginHandle | None:
        with self._lock:
            return self._items.get(pid)

    def remove(self, pid: str) -> PluginHandle | None:
        with self._lock:
            return self._items.pop(pid, None)

    def list(self) -> list[PluginHandle]:
        with self._lock:
            return list(self._items.values())

    def ids(self) -> list[str]:
        with self._lock:
            return sorted(self._items.keys())

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    # ---------------- 插件间调用 ----------------

    def call(self, pid: str, api: str, **kwargs):
        """调用目标插件暴露的 API（同进程直接调用，零网络开销）。"""
        handle = self.get(pid)
        if handle is None:
            raise PluginApiError(f"插件「{pid}」未安装或已停用")
        fn = handle.apis.get(api)
        if fn is None:
            known = "、".join(sorted(handle.apis.keys())) or "（无）"
            raise PluginApiError(f"插件「{pid}」未暴露 API「{api}」，已暴露：{known}")
        depth = getattr(self._depth, "n", 0)
        if depth >= self.MAX_CALL_DEPTH:
            raise PluginApiError(
                f"插件调用层级超过上限（{self.MAX_CALL_DEPTH}），可能存在循环调用：{pid}.{api}"
            )
        self._depth.n = depth + 1
        started = time.perf_counter()
        ok = False
        try:
            result = fn(**kwargs)
            ok = True
            return result
        finally:
            self._depth.n = depth
            # 失败要记 errors：以前这里写死 True，看板的错误率永远是 0
            handle.record(ok, (time.perf_counter() - started) * 1000)

    # ---------------- 声明汇总（供主站渲染导航 / 管控页） ----------------

    def student_views(self) -> list[tuple[PluginHandle, object]]:
        """已启用插件声明的学生端视图，按 order 排序。"""
        out = []
        for handle in self.list():
            for view in handle.manifest.student_views:
                if not view.hidden:
                    out.append((handle, view))
        out.sort(key=lambda pair: (pair[1].order, pair[1].key, pair[0].pid))
        return out

    def teacher_views(self) -> list[tuple[PluginHandle, object]]:
        out = []
        for handle in self.list():
            for view in handle.manifest.teacher_views:
                if not view.hidden:
                    out.append((handle, view))
        out.sort(key=lambda pair: (pair[1].order, pair[1].key, pair[0].pid))
        return out

    def controls(self) -> list[tuple[PluginHandle, object]]:
        """全部插件声明的管控项（教师端管控页用）。"""
        out = []
        for handle in self.list():
            for ctrl in handle.manifest.controls:
                out.append((handle, ctrl))
        out.sort(key=lambda pair: (pair[0].manifest.name, pair[1].key))
        return out
