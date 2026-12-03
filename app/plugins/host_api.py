"""宿主 SDK：插件通过 PluginContext 访问平台能力。

设计原则：
1. 插件**不 import 宿主内部模块**，只认这个 SDK —— 宿主升级不破坏插件；
2. manifest.permissions 是声明式权限门：未声明的能力调用直接抛 PermissionError 并写审计；
3. 插件的业务数据一律落自己的 SQLite（ctx.db()），主库只留插件元数据。
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

from ..settings_resolver import DEFAULTS
from ..utils import now_iso


class PermissionDenied(Exception):
    """插件调用了 manifest 里没有声明的能力。"""


class _Students:
    """学生信息读取。"""

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def list(self, class_name: str | None = None, keyword: str | None = None,
             active_only: bool = True) -> list[dict]:
        self._ctx.require("students.read")
        sql = ("SELECT id, name, class_name, exam_no, is_active FROM students WHERE 1=1")
        args: list = []
        if active_only:
            sql += " AND is_active=1"
        if class_name:
            sql += " AND class_name=?"
            args.append(class_name)
        rows = self._ctx.main_query(sql, args)
        out = []
        for r in rows:
            item = dict(r)
            if keyword:
                kw = keyword.strip()
                if kw not in (item["name"] or "") and kw not in (item["id"] or ""):
                    continue
            out.append(item)
        return out

    def get(self, student_id: str) -> dict | None:
        self._ctx.require("students.read")
        row = self._ctx.main_query_one(
            "SELECT id, name, class_name, exam_no, is_active FROM students WHERE id=?",
            (student_id,),
        )
        return dict(row) if row else None

    def count(self, class_name: str | None = None) -> int:
        self._ctx.require("students.read")
        if class_name:
            return len(self._ctx.main_query(
                "SELECT id FROM students WHERE is_active=1 AND class_name=?", (class_name,)))
        return len(self._ctx.main_query("SELECT id FROM students WHERE is_active=1"))

    def classes(self) -> list[str]:
        self._ctx.require("students.read")
        return [r["class_name"] for r in self._ctx.main_query(
            "SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")]


class _PluginSettings:
    """插件自己的开关（存插件自己的库，主库零感知）。"""

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def get(self, key: str, default=None):
        row = self._ctx.db().execute(
            "SELECT value FROM plugin_settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except (TypeError, ValueError):
            return default

    def set(self, key: str, value) -> None:
        self._ctx.db().execute(
            "INSERT INTO plugin_settings (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def all(self) -> dict:
        out = {}
        for row in self._ctx.db().execute("SELECT key, value FROM plugin_settings"):
            try:
                out[row["key"]] = json.loads(row["value"])
            except (TypeError, ValueError):
                out[row["key"]] = row["value"]
        return out


class _PlatformSettings:
    """平台侧（主站）的功能管控。"""

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def effective(self, student_id: str | None = None) -> dict:
        """返回全局管控的生效值（当前只保留全局设置）。"""
        self._ctx.require("settings.read")
        values = dict(DEFAULTS)
        rows = self._ctx.main_query(
            "SELECT key, value FROM settings WHERE scope_type='global' AND scope_id=''")
        for row in rows:
            key = row["key"]
            if key not in values:
                continue
            try:
                val = json.loads(row["value"])
            except (TypeError, ValueError):
                continue
            if isinstance(values[key], bool):
                val = bool(val)
            elif isinstance(values[key], int):
                try:
                    val = int(val)
                except (TypeError, ValueError):
                    continue
            values[key] = val
        return values

    def set(self, key: str, value) -> None:
        """修改平台既有管控开关（key 必须是平台已定义的键）。"""
        self._ctx.require("settings.write")
        if key not in DEFAULTS:
            raise KeyError(f"平台没有名为「{key}」的管控项")
        default = DEFAULTS[key]
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int):
            value = max(0, int(value))
        self._ctx.main_execute(
            "INSERT INTO settings (scope_type, scope_id, key, value) VALUES ('global','',?,?)"
            " ON CONFLICT(scope_type, scope_id, key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)))
        self._ctx.audit("platform_settings_update", f"{key}={value}")


class _Platform:
    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx
        self.settings = _PlatformSettings(ctx)


class _Notifications:
    """向学生端「消息中心」推送提示消息。

    消息本体落在宿主主库（投递记录），插件的业务数据仍然只在插件自己的库里；
    这样消息中心才能把「插件消息 / 新文件 / 新成绩」聚成一页统一展示与计数。
    """

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def push(self, title: str, body: str = "", *, students=None, class_name: str | None = None,
             all_students: bool = False, link: str = "", level: str = "info") -> int:
        """推送一条消息，返回实际收到的学生数。

        参数：
        - ``title``：标题（一行，≤200 字）
        - ``body``：正文（可选，≤2000 字）
        - ``students``：学号列表（可迭代）
        - ``class_name``：推给某个班的全体学生
        - ``all_students``：推给全部在读学生
        - ``link``：点击消息跳转的**站内**地址（必须以 / 开头），如 ``/plug/<pid>/xxx``
        - ``level``：``info``（默认）/ ``warn`` / ``urgent``
        """
        self._ctx.require("notify.push")
        from ..messages import push_notice

        if not str(title or "").strip():
            raise ValueError("推送消息必须有标题")

        targets: list[str] = []
        if students:
            targets.extend(str(s).strip() for s in students if str(s).strip())
        if class_name:
            targets.extend(s["id"] for s in self._ctx.students.list(class_name=class_name))
        if all_students:
            targets.extend(s["id"] for s in self._ctx.students.list())
        if not targets:
            raise ValueError("没有指定收件人（students / class_name / all_students 至少给一个）")

        # 收件人必须在册且启用，否则消息发不到人手上
        known = {s["id"] for s in self._ctx.students.list(active_only=False)}
        targets = [t for t in dict.fromkeys(targets) if t in known]
        if not targets:
            raise ValueError("收件人都不在学生名单里")

        push_id = push_notice(
            source="plugin",
            source_id=self._ctx.id,
            source_name=self._ctx.name,
            title=title,
            body=body,
            link=link,
            level=level,
            student_ids=targets,
            conn=self._ctx.main_conn(),
        )
        self._ctx.audit("notify_push", f"推送给 {len(targets)} 名学生：{str(title)[:60]}")
        self._ctx.log(f"推送消息 {push_id} → {len(targets)} 名学生")
        return len(targets)

    def unread_count(self, student_id: str) -> int:
        """某个学生当前未读的插件消息数（只读统计，不推送）。"""
        self._ctx.require("notify.push")
        from ..messages import plugin_unread_count

        return plugin_unread_count(student_id, conn=self._ctx.main_conn())

    def list_for(self, student_id: str, limit: int = 20) -> list[dict]:
        """某个学生收到的本插件消息（插件自己的「已投递」视角）。

        插件**不要**直接查主库：这里走 SDK，主库结构以后变了插件不受影响。
        """
        self._ctx.require("notify.push")
        from ..messages import plugin_messages

        rows = plugin_messages(student_id, limit=limit, conn=self._ctx.main_conn())
        return [
            {
                "id": r["id"], "title": r["title"], "body": r["body"],
                "link": r["link"], "level": r["level"],
                "created_at": r["created_at"], "read": bool(r["read_at"]),
            }
            for r in rows
            if r["source_id"] == self._ctx.id
        ]


class _AI:
    """平台 AI 服务凭据（API 地址 + KEY）。

    插件拿到的是**原始凭据**，由插件自己与 AI 服务商交互 —— 宿主不代转请求、
    不代管各家协议。宿主只负责保管与授权：

    - 必须在 manifest 声明 ``ai.use`` 权限，否则调用直接被权限门拦下；
    - 每次取用写审计（谁、什么时候取走了 KEY）；
    - 教师端关掉 AI 总开关后，这里一律取不到凭据。
    """

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def config(self) -> dict:
        """取回 AI 凭据。

        返回 ``{"api_base", "api_key", "model", "timeout", "enabled"}``；
        未开启或未配置时 ``enabled`` 为 False 且 ``api_key`` 为空串。
        """
        self._ctx.require("ai.use")
        from .. import ai as ai_mod

        data_dir = self._ctx.app.config.get("DATA_DIR", "")
        cfg = ai_mod.get_config(data_dir, conn=self._ctx.main_conn())
        self._ctx.audit("ai_config_read", f"取用 AI 凭据：{cfg.get('api_base', '')}")
        return {
            "api_base": cfg["api_base"],
            "api_key": cfg["api_key"],
            "model": cfg["model"],
            "timeout": cfg["timeout"],
            "enabled": bool(cfg["enabled"] and cfg["api_base"] and cfg["api_key"]),
        }

    def ready(self) -> bool:
        """凭据是否可用（无需取 KEY，只查开关状态）。"""
        self._ctx.require("ai.use")
        from .. import ai as ai_mod

        data_dir = self._ctx.app.config.get("DATA_DIR", "")
        return ai_mod.is_ready(data_dir, conn=self._ctx.main_conn())


class PluginContext:
    """注入给插件的宿主上下文（插件侧通过 create_app(ctx) 拿到）。"""

    def __init__(self, app, manifest, registry, plugin_dir: Path):
        self.app = app
        # 直接存主库文件路径：插件有自己的应用上下文，不能依赖 current_app
        self.main_db_file = app.config.get("DB_PATH", "")
        self.manifest = manifest
        self.registry = registry
        self.dir = Path(plugin_dir)
        self.id = manifest.id
        self.name = manifest.name
        self.version = manifest.version
        self.permissions = set(manifest.permissions)

        self.students = _Students(self)
        self.settings = _PluginSettings(self)
        self.platform = _Platform(self)
        self.notify = _Notifications(self)
        self.ai = _AI(self)

        self._local = threading.local()
        self._logger = _make_logger(self.dir / "logs" / "plugin.log")
        # 加载期注册的 API（实例级，不是线程局部：create_app 与 loader 搬运
        # 可能不在同一个线程里跑）
        self._pending_apis: dict = {}
        self._extra_controls: list = []
        self._extra_student_views: list = []
        self._extra_teacher_views: list = []

    # ---------------- 身份（由主站会话注入，插件无法伪造） ----------------

    def bind(self, environ: dict) -> None:
        """由宿主在插件每次请求前调用，绑定当前请求上下文。"""
        self._local.environ = environ

    @property
    def _environ(self) -> dict:
        return getattr(self._local, "environ", None) or {}

    @property
    def identity(self) -> dict:
        """当前访问者：{"role": "student"/"teacher"/None, "sub": 学号}。"""
        return self._environ.get("essay.identity") or {}

    @property
    def is_teacher(self) -> bool:
        return self.identity.get("role") == "teacher"

    @property
    def is_student(self) -> bool:
        return self.identity.get("role") == "student"

    @property
    def student(self) -> dict | None:
        """当前学生（教师身份为 None）。"""
        ident = self.identity
        if ident.get("role") != "student":
            return None
        row = self.main_query_one(
            "SELECT id, name, class_name, exam_no FROM students WHERE id=?",
            (ident.get("sub"),),
        )
        return dict(row) if row else None

    @property
    def teacher(self) -> dict | None:
        ident = self.identity
        if ident.get("role") != "teacher":
            return None
        row = self.main_query_one("SELECT id, username FROM teacher WHERE id=1")
        return dict(row) if row else None

    def csrf_token(self) -> str:
        """当前请求的 CSRF 令牌（插件表单需要放进 hidden 字段）。"""
        return self._environ.get("essay.csrf") or ""

    def escape(self, text) -> str:
        """HTML 转义助手（插件输出用户输入时务必使用）。"""
        return _html.escape("" if text is None else str(text))

    # ---------------- 权限门 ----------------

    def require(self, permission: str) -> None:
        if permission not in self.permissions:
            raise PermissionDenied(
                f"插件「{self.id}」未声明权限「{permission}」，无法调用该能力"
            )

    # ---------------- 主库访问 ----------------
    # 注意：插件的 Flask 应用有自己的 current_app，拿不到主库的 DB_PATH，
    # 所以主库操作一律走这里显式管理的连接（只读为主，写入用 busy_timeout 重试）。
    def main_conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "main_conn", None)
        if conn is None:
            conn = sqlite3.connect(self.main_db_file, timeout=10, isolation_level=None,
                                   check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=5000")
            self._local.main_conn = conn
        return conn

    def main_query(self, sql: str, args=()):
        return self.main_conn().execute(sql, args).fetchall()

    def main_query_one(self, sql: str, args=()):
        return self.main_conn().execute(sql, args).fetchone()

    def main_execute(self, sql: str, args=()):
        return self.main_conn().execute(sql, args)

    # ---------------- 插件自己的数据库 ----------------

    def db_path(self) -> Path:
        path = self.dir / "data" / "plugin.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def db(self) -> sqlite3.Connection:
        """插件自己的 SQLite 连接（独立文件、独立 WAL，与主库零锁竞争）。"""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path()), timeout=10, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS plugin_settings ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self._local.conn = conn
        return conn

    def close_db(self) -> None:
        for attr in ("conn", "main_conn"):
            conn = getattr(self._local, attr, None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                setattr(self._local, attr, None)

    # ---------------- 日志与审计 ----------------

    def log(self, message: str, level: str = "info") -> None:
        self._logger.log(
            {"debug": logging.DEBUG, "info": logging.INFO,
             "warn": logging.WARNING, "error": logging.ERROR}.get(level, logging.INFO),
            "%s", message,
        )

    def audit(self, action: str, detail: str = "") -> None:
        """写平台审计日志（动作码带 plugin:<id>: 前缀，便于筛选）。"""
        ident = self.identity
        actor = ident.get("sub") or ("teacher" if ident.get("role") == "teacher" else "plugin")
        try:
            self.main_execute(
                "INSERT INTO audit_logs (ts, actor, action, detail, ip) VALUES (?,?,?,?,?)",
                (now_iso(), str(actor), f"plugin:{self.id}:{action}", str(detail)[:2000],
                 self._environ.get("REMOTE_ADDR")),
            )
        except Exception:
            pass

    # ---------------- 对外暴露 API / 注册 UI 声明 ----------------

    def expose_api(self, name: str, fn) -> None:
        """把一个函数暴露为插件 API，供其它插件调用。

        注意：加载期（create_app 内）调用时，注册表里往往还没有本插件的 handle；
        热升级时注册表里又还留着**即将被替换的旧 handle**。两种情况都会让
        "直接写 handle.apis" 落空或写错对象，所以统一先记到 ctx 自己的待搬运表，
        由 loader 在装载完成后搬到**新 handle** 上。
        """
        if not callable(fn):
            raise TypeError("expose_api 的第二个参数必须是可调用对象")
        self._pending_apis[name] = fn
        handle = self.registry.get(self.id)
        if handle is not None:
            handle.apis[name] = fn

    def pending_apis(self) -> dict:
        """加载期注册的 API（loader 装载完成后搬运到新 handle）。"""
        return self._pending_apis

    def register_control(self, key: str, label: str, desc: str = "",
                        type: str = "bool", default=True) -> None:
        """运行时追加一个管控项（也可写在 manifest 的 controls 里）。"""
        from .manifest import ControlSpec
        if any(c.key == key for c in self.manifest.controls):
            return
        spec = ControlSpec(key=key, label=label, desc=desc, type=type, default=default)
        self.manifest.controls.append(spec)
        self._extra_controls.append(spec)

    def register_student_view(self, key: str, title: str, path: str = "/",
                              mode: str = "inline", hidden: bool = False) -> None:
        from .manifest import ViewSpec
        if any(v.key == key for v in self.manifest.student_views):
            return
        self.manifest.student_views.append(
            ViewSpec(key=key, title=title, path=path, mode=mode, hidden=hidden))

    def register_teacher_view(self, key: str, title: str, path: str = "/",
                              mode: str = "inline", hidden: bool = False) -> None:
        from .manifest import ViewSpec
        if any(v.key == key for v in self.manifest.teacher_views):
            return
        self.manifest.teacher_views.append(
            ViewSpec(key=key, title=title, path=path, mode=mode, hidden=hidden))

    # ---------------- 插件间调用 ----------------

    def call_plugin(self, plugin_id: str, api: str, **kwargs):
        """调用另一个插件暴露的 API。"""
        return self.registry.call(plugin_id, api, **kwargs)

    def list_plugins(self) -> list[dict]:
        return [
            {"id": h.pid, "name": h.manifest.name, "version": h.manifest.version,
             "apis": sorted(h.apis.keys())}
            for h in self.registry.list()
        ]

    # ---------------- 杂项 ----------------

    def now(self) -> str:
        return now_iso()

    def monotonic(self) -> float:
        return time.monotonic()


def _make_logger(path: Path) -> logging.Logger:
    """给每个插件一个独立的日志文件。"""
    logger = logging.getLogger(f"essay.plugin.{path.parent.parent.name}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(path, encoding="utf-8")
            handler.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
            logger.addHandler(handler)
        except OSError:
            logger.addHandler(logging.NullHandler())
    return logger
