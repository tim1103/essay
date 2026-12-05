"""宿主 SDK：插件通过 PluginContext 访问平台能力。

设计原则：
1. 插件**不 import 宿主内部模块**，只认这个 SDK —— 宿主升级不破坏插件；
2. manifest.permissions 是**声明式权限门**：未声明的能力调用直接抛
   ``PermissionDenied``（继承自 ``PermissionError``）并写审计；
3. 插件的业务数据一律落自己的 SQLite（ctx.db()），主库只留插件元数据。

⚠ 信任边界（务必读一遍）：权限门防的是"手滑调用"和"交代意图"，**不是沙箱**。
插件与宿主同进程运行，拿得到 `ctx.app`（含 SECRET_KEY）、拿得到主库文件路径，
也 import 得到宿主模块。真正的防线只有一条：**只安装可信来源的插件**。
详见 docs/插件开发手册.md §6.0。
"""
from __future__ import annotations

import html as _html
import json
import logging
import logging.handlers
import os
import posixpath
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..settings_resolver import DEFAULTS
from ..utils import as_bool, now_iso

# 支持的事件（emit_event 只会派发这几个）
EVENTS = {
    "file.uploaded": "教师确认上传后，每个新文件触发一次；payload: file_id/title/fmt_key/scope_type",
    "file.converted": "预览转换完成（含视频转码）时触发；payload: file_id/status",
    "grade.published": "成绩发布后触发；payload: grade_id/title/students",
    "plugin.enabled": "插件被启用后触发；payload: id/version",
    "plugin.disabled": "插件被停用后触发；payload: id",
}

# event -> {pid: [(handler, ctx)]}
_EVENTS: dict[str, dict[str, list]] = {}
_EVENT_LOCK = threading.Lock()
_EVENT_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="plug-event")


class PermissionDenied(PermissionError):
    """插件调用了 manifest 里没有声明的能力。

    继承 ``PermissionError``：老文档写的是 `except PermissionError`，
    作者按文档写也能捕获到（早期版本不继承，是文档与实现不一致的根源之一）。
    """


# ---------------- 事件总线 ----------------

def emit_event(event: str, payload: dict) -> None:
    """派发一个平台事件到所有订阅者（异步执行，永不阻塞主流程）。"""
    if event not in EVENTS:
        return
    with _EVENT_LOCK:
        subs = list((_EVENTS.get(event) or {}).items())
    for pid, handlers in subs:
        for fn, ctx in list(handlers):
            _EVENT_POOL.submit(_run_event, pid, fn, ctx, dict(payload))


def _run_event(pid: str, fn, ctx, payload: dict) -> None:
    try:
        fn(payload)
    except Exception as exc:  # 事件处理器出错只记日志，绝不影响主流程
        try:
            ctx.log(f"事件处理失败：{type(exc).__name__}: {exc}", level="error")
        except Exception:
            pass
    finally:
        # 事件线程是 _EVENT_POOL 里的常驻线程（4 个），跨事件复用。
        # 不关连接的话每个线程会一直挂着一条主库连接 + 一条插件库连接，
        # 长期运行后连接数只增不减。close_db 只关本线程自己的连接（thread-local）。
        try:
            ctx.close_db()
        except Exception:
            pass


def clear_events() -> None:
    """应用重建（测试 / 重启）时清空订阅，避免旧 ctx 被回调。"""
    with _EVENT_LOCK:
        _EVENTS.clear()


def _subscribe(pid: str, event: str, fn, ctx) -> None:
    with _EVENT_LOCK:
        _EVENTS.setdefault(event, {}).setdefault(pid, []).append((fn, ctx))


def _unsubscribe_all(pid: str) -> None:
    with _EVENT_LOCK:
        for handlers in _EVENTS.values():
            handlers.pop(pid, None)


class _Students:
    """学生信息读取。"""

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def list(self, class_name: str | None = None, keyword: str | None = None,
             active_only: bool = True) -> list[dict]:
        self._ctx.require("students.read")
        return self._ctx._students_list(class_name, keyword, active_only)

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
            return len(self._ctx._q(
                "SELECT id FROM students WHERE is_active=1 AND class_name=?", (class_name,)))
        return len(self._ctx._q("SELECT id FROM students WHERE is_active=1"))

    def classes(self) -> list[str]:
        self._ctx.require("students.read")
        return [r["class_name"] for r in self._ctx._q(
            "SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")]


class _Files:
    """平台文件读取（需要 ``files.read``）。

    有了它，插件就不必再 `ctx.main_query("SELECT * FROM files ...")` 直查主库；
    可见性判定也复用平台同一套规则（scope + 预览开关 + 时间窗口）。
    """

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def list(self, student_id: str | None = None, class_name: str | None = None,
             kind: str | None = None, limit: int = 50) -> list[dict]:
        """文件清单。

        - 传 ``student_id``：只返回**该生可见**的文件（与主站口径一致）；
        - 不传：返回教师视角的全部已发布文件，可按 ``class_name`` 过滤（该生可见集合的并集）。
        """
        self._ctx.require("files.read")
        limit = max(1, min(500, int(limit or 50)))
        if student_id:
            student = self._ctx._student_row(student_id)
            if student is None:
                return []
            from ..visibility import collect_student_items

            # 平台可见性函数内部用主站 get_db()，必须在主站应用上下文里跑
            # （插件请求的 current_app 是插件自己的 Flask 应用，没有 DB_PATH）
            with self._ctx.host_context():
                items = collect_student_items(student)[:limit]
            rows = [_file_dict(it["row"], extra=it) for it in items]
            if kind:
                rows = [r for r in rows if r["kind"] == kind]
            return rows
        # 过滤条件必须下推到 SQL 再 LIMIT：先 LIMIT 后过滤会静默丢数据
        # （1 班 1 份 + 2 班 10 份时，list(class_name='高一(1)班', limit=5) 返回 0 条）。
        # 班级可见性口径与 visibility.scope_matches 对齐：
        #   grade          → 全年级可见
        #   class/multi_class → 有 class 型 target 命中该班
        #   multi_student  → 有 student 型 target 是该班学生
        #   single         → bound_student_id 是该班学生，或有 student 型 target 是该班学生
        #   none/group/其他 → 不命中
        args: list = []
        where = ["f.status='published'"]
        if kind:
            where.append("f.kind=?")
            args.append(kind)
        if class_name:
            where.append(
                "("
                "  f.scope_type='grade'"
                "  OR (f.scope_type='single' AND f.bound_student_id IN ("
                "        SELECT id FROM students WHERE class_name=? AND is_active=1))"
                "  OR (f.scope_type IN ('class','multi_class') AND EXISTS ("
                "        SELECT 1 FROM file_scope_targets t WHERE t.file_id=f.id"
                "          AND t.target_type='class' AND t.target_id=?))"
                "  OR (f.scope_type IN ('multi_student','single') AND EXISTS ("
                "        SELECT 1 FROM file_scope_targets t WHERE t.file_id=f.id"
                "          AND t.target_type='student'"
                "          AND t.target_id IN ("
                "                SELECT id FROM students WHERE class_name=? AND is_active=1)))"
                ")"
            )
            args.extend([class_name, class_name, class_name])
        args.append(limit)
        sql = ("SELECT f.* FROM files f WHERE " + " AND ".join(where)
               + " ORDER BY f.sent_at DESC, f.created_at DESC LIMIT ?")
        return [_file_dict(r) for r in self._ctx._q(sql, args)]

    def get(self, file_id: str, *, as_student: str | None = None) -> dict | None:
        """单个文件元信息。``as_student`` 给出学号时会校验该生是否可见。"""
        self._ctx.require("files.read")
        row = self._ctx.main_query_one(
            "SELECT * FROM files WHERE id=? AND status<>'deleted'", (file_id,))
        if row is None:
            return None
        if as_student:
            if not self.can_view(file_id, as_student):
                return None
        return _file_dict(row)

    def text(self, file_id: str) -> str:
        """已解析的正文（纯文本类文件 / 纯文本条目）；其它格式返回空串。

        只给 ``status='published'``：与 ``list()`` 口径一致。已撤回 / 已删除的文件
        正文不该再被插件读到（否则教师撤回后插件仍能展示内容）。
        """
        self._ctx.require("files.read")
        row = self._ctx.main_query_one(
            "SELECT * FROM files WHERE id=? AND status='published'", (file_id,))
        if row is None:
            return ""
        if (row["kind"] == "note" or row["fmt_key"] == "note") and row["note_body"]:
            return str(row["note_body"])
        if row["fmt_key"] in ("txt", "md") and row["storage_path"] and os.path.exists(row["storage_path"]):
            try:
                raw = Path(row["storage_path"]).read_bytes()[:1024 * 512]
                for enc in ("utf-8-sig", "utf-8", "gb18030"):
                    try:
                        return raw.decode(enc)
                    except UnicodeDecodeError:
                        continue
            except OSError:
                return ""
        return ""

    def preview_url(self, file_id: str) -> str:
        """主站预览页地址（已带子路径前缀），插件直接拼 `<a href>` 即可。"""
        return self._ctx.host.url_for(f"/view/{file_id}")

    def can_view(self, file_id: str, student_id: str) -> bool:
        """该生是否可见这个文件（授权层 + 可打开层，与主站完全同一套判定）。"""
        self._ctx.require("files.read")
        from ..visibility import get_file_for_student

        student = self._ctx._student_row(student_id)
        if student is None:
            return False
        with self._ctx.host_context():
            row, item, reason = get_file_for_student(file_id, student)
        return bool(row and item and not reason)


class _Grades:
    """平台成绩读取（需要 ``grades.read``）。"""

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def list(self, student_id: str | None = None, class_name: str | None = None,
             limit: int = 20) -> list[dict]:
        self._ctx.require("grades.read")
        limit = max(1, min(200, int(limit or 20)))
        if student_id:
            student = self._ctx._student_row(student_id)
            if student is None:
                return []
            from ..visibility import collect_student_grades

            with self._ctx.host_context():
                grades = collect_student_grades(student)[:limit]
            return [{
                "id": g["id"], "title": g["title"], "sent_at": g["sent_at"],
                "unread": g["unread"], "openable": g["openable"],
            } for g in grades]
        # 同 files.list：过滤必须下推到 SQL 再 LIMIT，否则先取前 N 条再按班筛会静默丢数据。
        # 班级可见性口径与 visibility.scope_matches 对齐（成绩没有 bound_student_id，
        # single 也只能靠 student 型 target 判定）：
        #   grade            → 全年级可见
        #   class/multi_class → 有 class 型 target 命中该班（原来漏了这条）
        #   multi_student/single → 有 student 型 target 是该班学生
        #   none/group/其他   → 不命中
        args: list = []
        where = ["g.status='published'"]
        if class_name:
            where.append(
                "("
                "  g.scope_type='grade'"
                "  OR (g.scope_type IN ('class','multi_class') AND EXISTS ("
                "        SELECT 1 FROM grade_scope_targets t WHERE t.grade_id=g.id"
                "          AND t.target_type='class' AND t.target_id=?))"
                "  OR (g.scope_type IN ('multi_student','single') AND EXISTS ("
                "        SELECT 1 FROM grade_scope_targets t WHERE t.grade_id=g.id"
                "          AND t.target_type='student'"
                "          AND t.target_id IN ("
                "                SELECT id FROM students WHERE class_name=? AND is_active=1)))"
                ")"
            )
            args.extend([class_name, class_name])
        args.append(limit)
        sql = ("SELECT g.id, g.title, g.sent_at, g.scope_type FROM grades g WHERE "
               + " AND ".join(where) + " ORDER BY g.sent_at DESC LIMIT ?")
        return [dict(r) for r in self._ctx._q(sql, args)]

    def rows(self, grade_id: int) -> list[dict]:
        """某次成绩的数据行（表头 + 每行；只含已匹配学生的行）。

        只给 ``status='published'``：与 ``list()`` 口径一致。草稿 / 已撤回 / 已删除的
        成绩不该被插件读到（否则教师还没发布的数据就通过插件泄漏出去了）。
        """
        self._ctx.require("grades.read")
        head = self._ctx.main_query_one(
            "SELECT * FROM grades WHERE id=? AND status='published'", (grade_id,))
        if head is None:
            return []
        try:
            header = json.loads(head["header_json"] or "[]")
        except (TypeError, ValueError):
            header = []
        out = []
        for row in self._ctx._q(
                "SELECT student_id, row_json FROM grade_rows WHERE grade_id=? AND student_id IS NOT NULL",
                (grade_id,)):
            try:
                values = json.loads(row["row_json"] or "[]")
            except (TypeError, ValueError):
                values = []
            out.append({"student_id": row["student_id"], "header": header, "values": values})
        return out


class _PluginSettings:
    """插件自己的开关（存插件自己的库，主库零感知）。"""

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def get(self, key: str, default=None):
        """读插件自己的设置。

        键不存在时回落到 **manifest.controls 里声明的 default**（手册 §7 写的就是
        ``ctx.settings.get("enabled")`` 直接读）。以前返回 ``None``，会把默认开启的
        功能判成关闭。调用方显式传了 ``default`` 时以调用方为准。
        """
        row = self._ctx.db().execute(
            "SELECT value FROM plugin_settings WHERE key=?", (key,)).fetchone()
        if row is None:
            if default is None:
                ctrl = next((c for c in self._ctx.manifest.controls if c.key == key), None)
                if ctrl is not None:
                    return ctrl.default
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

    def delete(self, key: str) -> None:
        """删除键，让 ``get()`` 回落到 manifest 默认值。

        「清空」必须删键而不是写空串：写空串后 ``get(key, <manifest default>)``
        会一直返回空串，默认值永远回不来。
        """
        self._ctx.db().execute("DELETE FROM plugin_settings WHERE key=?", (key,))

    def has(self, key: str) -> bool:
        """键是否存在（教师是否显式设过值）。

        与「值是否非空」不同：清空（删键）后值会回落到 manifest 默认值，
        可能是 ``True`` / ``20`` 这种非空值，用「值非空」判 is_set 会让
        secret 的「清空」按钮在清空后仍然显示。
        """
        row = self._ctx.db().execute(
            "SELECT 1 FROM plugin_settings WHERE key=? LIMIT 1", (key,)).fetchone()
        return row is not None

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
        """返回全局管控的生效值。

        注意：当前平台只维护全局层级，``student_id`` 参数**被忽略**（保留形参是
        为了将来支持按班级/按人覆盖，避免届时改签名破坏插件）。
        """
        self._ctx.require("settings.read")
        values = dict(DEFAULTS)
        rows = self._ctx._q(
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
                val = as_bool(val, values[key])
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
            # 禁止 bool(value)：字符串 "false"/"0" 会被当成 True
            value = as_bool(value)
        elif isinstance(default, int):
            value = max(0, int(value))
        self._ctx.main_execute(
            "INSERT INTO settings (scope_type, scope_id, key, value) VALUES ('global','',?,?)"
            " ON CONFLICT(scope_type, scope_id, key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)))
        self._ctx._audit_raw("platform_settings_update", f"{key}={value}")


class _Platform:
    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx
        self.settings = _PlatformSettings(ctx)


class _Notifications:
    """向学生端「消息中心」推送提示消息。

    消息本体落在宿主主库（投递记录），插件的业务数据仍然只在插件自己的库里；
    这样消息中心才能把「插件消息 / 新文件 / 新成绩」聚成一页统一展示与计数。

    权限：只认 ``notify.push``。早期实现内部调用 ``ctx.students.list()``，
    导致"只声明了 notify.push 的插件推消息必炸"，现在改成私有查询，
    不再借用 ``students.read``。
    """

    ALLOWED_LINK_PREFIX = ("/view/",)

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
        - ``link``：点击消息跳转的**站内**地址，只允许本插件自己的页面
          （``/plug/<自己的 id>/…``）或平台预览页（``/view/…``）
        - ``level``：``info``（默认）/ ``warn`` / ``urgent``
        """
        self._ctx.require("notify.push")
        from ..messages import normalize_link, push_notice

        if not str(title or "").strip():
            raise ValueError("推送消息必须有标题")

        targets: list[str] = []
        if students:
            targets.extend(str(s).strip() for s in students if str(s).strip())
        if class_name:
            targets.extend(s["id"] for s in self._ctx._students_list(class_name, None, True))
        if all_students:
            targets.extend(s["id"] for s in self._ctx._students_list(None, None, True))
        if not targets:
            raise ValueError("没有指定收件人（students / class_name / all_students 至少给一个）")

        # 收件人必须在册（停用学生也允许收到，与平台消息一致），不在名单的丢弃
        known = {s["id"] for s in self._ctx._students_list(None, None, False)}
        targets = [t for t in dict.fromkeys(targets) if t in known]
        if not targets:
            raise ValueError("收件人都不在学生名单里")

        link = self._check_link(link)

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
        self._ctx._audit_raw("notify_push", f"推送给 {len(targets)} 名学生：{str(title)[:60]}")
        self._ctx.log(f"推送消息 {push_id} → {len(targets)} 名学生")
        return len(targets)

    def _check_link(self, link: str) -> str:
        """只允许「自己的页面」或「平台预览页」，防止把学生带去教师端页面。"""
        from ..messages import normalize_link

        link = normalize_link(link)
        if not link:
            return ""
        allowed = (f"/plug/{self._ctx.id}/",) + self.ALLOWED_LINK_PREFIX
        if not any(link.startswith(p) for p in allowed):
            self._ctx.log(f"推送 link 被丢弃（只允许本插件页面或 /view/ 预览页）：{link}", level="warn")
            return ""
        # 纵深防御：normalize_link 已拒绝路径段里的 ".."，这里再按浏览器口径
        # 规范化一次路径（解析 "." / ".." / 多余斜杠）后重新比对白名单。
        # 万一将来 normalize_link 被改弱，这一层仍能拦住前缀绕过。
        path = link.split("?", 1)[0].split("#", 1)[0]
        norm = posixpath.normpath(path)
        if not any(norm.startswith(p) or norm == p.rstrip("/") for p in allowed):
            self._ctx.log(f"推送 link 被丢弃（规范化后越出白名单）：{link} → {norm}", level="warn")
            return ""
        return link

    def unread_count(self, student_id: str) -> int:
        """某个学生**本插件**未读消息数（与 list_for 同一口径）。"""
        self._ctx.require("notify.push")
        from ..messages import plugin_unread_count

        return plugin_unread_count(student_id, conn=self._ctx.main_conn(),
                                   source_id=self._ctx.id)

    def list_for(self, student_id: str, limit: int = 20) -> list[dict]:
        """某个学生收到的本插件消息（插件自己的「已投递」视角）。

        插件**不要**直接查主库：这里走 SDK，主库结构以后变了插件不受影响。
        """
        self._ctx.require("notify.push")
        from ..messages import plugin_messages

        rows = plugin_messages(student_id, limit=max(1, min(200, int(limit or 20))),
                               conn=self._ctx.main_conn(), source_id=self._ctx.id)
        return [
            {
                "id": r["id"], "title": r["title"], "body": r["body"],
                "link": r["link"], "level": r["level"],
                "created_at": r["created_at"], "read": bool(r["read_at"]),
            }
            for r in rows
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
        self._ctx._audit_raw("ai_config_read", f"取用 AI 凭据：{cfg.get('api_base', '')}")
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


class _HostInfo:
    """宿主元信息（插件做兼容分支、拼绝对路径时用）。"""

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    @property
    def version(self) -> str:
        """宿主版本号，如 ``1.8.0``（插件可据此写"需要 v1.9+"的提示）。"""
        from .. import __version__

        return __version__

    @property
    def base_path(self) -> str:
        """子路径部署的前缀（如 ``/battle``），根路径部署为空串。"""
        return self._ctx.app.config.get("BASE_PATH") or ""

    def url_for(self, path: str) -> str:
        """把站内路径补成带部署前缀的绝对路径。

        ``ctx.host.url_for("/view/abc")`` → ``/battle/view/abc``；
        ``ctx.host.url_for("api/x")`` 是**插件自己的**接口 → ``/battle/plug/<pid>/api/x``。
        """
        p = str(path or "")
        if not p.startswith("/"):
            p = f"/plug/{self._ctx.id}/" + p.lstrip("/")
        return self.base_path + p


class _Job:
    __slots__ = ("id", "title", "state", "submitted_at", "started_at", "finished_at",
                 "result", "error", "progress", "future", "timeout")

    def __init__(self, job_id: str, title: str, timeout: float = 0):
        self.id = job_id
        self.title = title
        self.state = "queued"
        self.submitted_at = time.time()
        self.started_at = None
        self.finished_at = None
        self.result = None
        self.error = ""
        self.progress = 0.0
        self.future = None
        self.timeout = timeout

    def to_dict(self) -> dict:
        return {
            "id": self.id, "title": self.title, "state": self.state,
            "progress": round(float(self.progress or 0), 3),
            "result": self.result, "error": self.error,
            "submitted_at": self.submitted_at,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "timeout": self.timeout,
        }


class _Jobs:
    """后台任务：把耗时活儿挪出请求线程。

    为什么需要：一次 30 秒的 AI 调用会占死 1 个 waitress 线程；16 个学生同时点，
    整站就没线程可用了。把活丢到插件自己的小线程池，请求立刻返回，前端拿 job_id 轮询。

    限制（诚实说明）：同进程线程**无法被强制终止**，``timeout`` 只用于状态标记，
    不会 kill 正在跑的函数；插件自己要在循环里检查 ``ctx.jobs.progress()`` 的返回值
    或自行设超时。
    """

    MAX_WORKERS = 2
    MAX_PENDING = 50

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx
        self._lock = threading.Lock()
        self._jobs: dict[str, _Job] = {}
        self._seq = 0
        self._local = threading.local()
        self._pool: ThreadPoolExecutor | None = None

    def _executor(self) -> ThreadPoolExecutor:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=self.MAX_WORKERS,
                thread_name_prefix=f"plug-job-{self._ctx.id}")
        return self._pool

    def submit(self, fn, *args, title: str = "", timeout: int = 0, **kwargs) -> str:
        """提交一个后台任务，返回 job_id（前端拿它轮询 ctx.jobs.status）。

        ``timeout`` > 0 时，任务跑完后若实际耗时超过它，``state`` 标为 ``timeout``
        （而不是 ``done``）。同进程线程**无法被强制终止**，所以只标记状态、不 kill 函数；
        插件要真正中止，应在循环里检查 ``ctx.jobs.progress()`` 或自行设超时。
        """
        if not callable(fn):
            raise TypeError("ctx.jobs.submit 的第一个参数必须是可调用对象")
        try:
            timeout_s = float(timeout or 0)
        except (TypeError, ValueError):
            timeout_s = 0.0
        with self._lock:
            pending = sum(1 for j in self._jobs.values() if j.state in ("queued", "running"))
            if pending >= self.MAX_PENDING:
                raise RuntimeError(f"后台任务过多（{pending}），请稍后再试")
            self._seq += 1
            job_id = f"{self._ctx.id}-{int(time.time())}-{self._seq}"
            job = _Job(job_id, title or getattr(fn, "__name__", "job"), timeout_s)
            self._jobs[job_id] = job
            # 只保留最近 200 条，避免长跑进程内存无限增长
            if len(self._jobs) > 200:
                for old in sorted(self._jobs.values(), key=lambda j: j.submitted_at)[:50]:
                    if old.state in ("done", "error", "timeout"):
                        self._jobs.pop(old.id, None)
        job.future = self._executor().submit(self._run, job, fn, args, kwargs)
        return job_id

    def _run(self, job: _Job, fn, args, kwargs) -> None:
        job.state = "running"
        job.started_at = time.time()
        self._local.job_id = job.id
        try:
            job.result = fn(*args, **kwargs)
            job.state = "done"
            job.progress = 1.0
        except Exception as exc:
            job.error = f"{type(exc).__name__}: {exc}"
            job.state = "error"
        finally:
            job.finished_at = time.time()
            self._local.job_id = None
            # timeout 只标注状态（线程无法被强制终止）：正常跑完但超时的任务
            # 标成 timeout 而不是 done，前端与手册 §6.14 才对得上。
            if job.timeout > 0 and job.state == "done":
                elapsed = job.finished_at - (job.started_at or job.finished_at)
                if elapsed > job.timeout:
                    job.state = "timeout"
                    job.error = (job.error + "；" if job.error else "") + \
                        f"耗时 {elapsed:.2f}s 超过 timeout={job.timeout}s（函数已跑完，仅标记状态）"
            try:
                # 任务线程自己的连接由本线程持有，任务结束就关掉，避免线程复用时串库
                self._ctx.close_db()
            except Exception:
                pass

    def status(self, job_id: str) -> dict | None:
        job = self._jobs.get(str(job_id))
        return job.to_dict() if job else None

    def progress(self, value: float | None = None):
        """在任务函数里调用：不传值=读取当前进度，传值=设置进度（0~1）。"""
        job_id = getattr(self._local, "job_id", None)
        job = self._jobs.get(job_id) if job_id else None
        if value is not None and job is not None:
            try:
                job.progress = max(0.0, min(1.0, float(value)))
            except (TypeError, ValueError):
                pass
        return job.progress if job else 0.0

    def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(str(job_id))
        if job is None or job.future is None:
            return False
        ok = job.future.cancel()   # 只有还在排队时才能取消
        if ok:
            job.state = "error"
            job.error = "已取消"
            job.finished_at = time.time()
        return ok

    def shutdown(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None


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
        self.files = _Files(self)
        self.grades = _Grades(self)
        self.settings = _PluginSettings(self)
        self.platform = _Platform(self)
        self.notify = _Notifications(self)
        self.ai = _AI(self)
        self.host = _HostInfo(self)
        self.jobs = _Jobs(self)

        self._local = threading.local()
        self._logger = _make_logger(self.dir / "logs" / "plugin.log")
        # 加载期注册的 API（实例级，不是线程局部：create_app 与 loader 搬运
        # 可能不在同一个线程里跑）
        self._pending_apis: dict = {}
        self._extra_controls: list = []
        self._extra_student_views: list = []
        self._extra_teacher_views: list = []
        self._badge = 0
        self._warned_legacy = False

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
        """当前学生（教师身份为 None）。

        返回的是 students 表的一行，但**去掉**了 ``password_hash`` 与
        ``session_epoch``：插件没有理由拿到口令散列与会话世代，少一个泄露面。
        """
        ident = self.identity
        if ident.get("role") != "student":
            return None
        row = self._student_row(ident.get("sub"))
        if row is None:
            return None
        for key in ("password_hash", "session_epoch"):
            row.pop(key, None)
        return row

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
            # 拒绝时要留痕：文档以前承诺"并写审计"，实现里却没写
            self._audit_raw("permission_denied", f"尝试调用未声明的权限：{permission}")
            raise PermissionDenied(
                f"插件「{self.id}」未声明权限「{permission}」，无法调用该能力"
            )

    # ---------------- 主库访问（高级 / 不受权限门保护） ----------------

    # 注意：插件的 Flask 应用有自己的 current_app，拿不到主库的 DB_PATH，
    # 所以主库操作一律走这里显式管理的连接（只读为主，写入用 busy_timeout 重试）。
    #
    # ⚠ main_conn / main_query / main_execute 是「应急出口」：它们**不经过权限门**，
    # 能读到任何表。新插件请优先用 ctx.students / ctx.files / ctx.grades / ctx.notify。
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
        self._warn_legacy("main_query")
        return self.main_conn().execute(sql, args).fetchall()

    def main_query_one(self, sql: str, args=()):
        return self.main_conn().execute(sql, args).fetchone()

    def main_execute(self, sql: str, args=()):
        return self.main_conn().execute(sql, args)

    def _q(self, sql: str, args=()):
        """SDK 内部查询：与 main_query 同一条连接，但**不触发**「直查主库」告警。

        那条告警是写给插件作者的：SDK 自己按设计就要读主库（学生名单、文件可见性），
        如果它也被算作"插件直查主库"，作者会看到一条自己永远消不掉的 WARNING。
        """
        return self.main_conn().execute(sql, args).fetchall()

    def _warn_legacy(self, api: str) -> None:
        if self._warned_legacy:
            return
        self._warned_legacy = True
        self.log(
            f"插件使用了 {api}() 直查主库（不受权限门保护，主库结构变化可能破坏插件）；"
            "建议改用 ctx.students / ctx.files / ctx.grades / ctx.notify", level="warn")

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
        """写平台审计日志（动作码带 plugin:<id>: 前缀，便于筛选）。需 ``audit.write``。"""
        self.require("audit.write")
        self._audit_raw(action, detail)

    def _audit_raw(self, action: str, detail: str = "") -> None:
        """SDK 自己的留痕（权限拒绝、推送、取 KEY），不受权限门限制。"""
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

    # ---------------- 事件订阅 ----------------

    def on(self, event: str, handler) -> None:
        """订阅平台事件：``ctx.on("file.uploaded", fn)``。

        处理器在**后台线程**执行（不阻塞上传/转换等主流程），异常只写插件日志。
        ``payload`` 是一个 dict，字段见手册 §6.12。支持的事件列表见
        ``app.plugins.host_api.EVENTS``。
        """
        if event not in EVENTS:
            raise ValueError(f"未知事件：{event}；可用事件：{'、'.join(sorted(EVENTS))}")
        if not callable(handler):
            raise TypeError("事件处理器必须是可调用对象")
        _subscribe(self.id, event, handler, self)

    # ---------------- 对外暴露 API / 注册 UI 声明 ----------------

    def expose_api(self, name: str, fn) -> None:
        """把一个函数暴露为插件 API，供其它插件调用（必须在 manifest.apis 里声明）。"""
        if not callable(fn):
            raise TypeError("expose_api 的第二个参数必须是可调用对象")
        name = str(name or "").strip()
        if not name:
            raise ValueError("expose_api 的 API 名不能为空")
        # 请求期也要对账：加载期由 loader._check_api_declarations 拦，但插件可以在
        # 请求处理函数里再调 expose_api 绕过那道检查，把任意未声明的函数挂到
        # handle.apis 上给别的插件调用 —— manifest 声明就形同虚设了。
        declared = {a.name for a in self.manifest.apis}
        if name not in declared:
            raise ValueError(
                f"API「{name}」未在 manifest.apis 里声明"
                f"（已声明：{'、'.join(sorted(declared)) or '无'}）")
        if name in self._pending_apis:
            # 以前是静默后者覆盖前者，作者完全不知道自己的 API 被顶掉了
            raise ValueError(f"API「{name}」重复暴露（同一插件内 API 名必须唯一）")
        self._pending_apis[name] = fn
        handle = self.registry.get(self.id)
        if handle is not None:
            handle.apis[name] = fn

    def pending_apis(self) -> dict:
        """加载期注册的 API（loader 装载完成后搬运到新 handle）。"""
        return self._pending_apis

    def badge(self, count: int) -> None:
        """给自己在教师端左导航的入口挂一个数字角标（0 = 不显示）。"""
        try:
            self._badge = max(0, int(count))
        except (TypeError, ValueError):
            return
        handle = self.registry.get(self.id)
        if handle is not None:
            handle.badge = self._badge

    def pending_badge(self) -> int:
        return self._badge

    def debug(self) -> dict:
        """排障快照（仅当 config 里 ``[plugin] debug=1`` 时返回细节）。"""
        enabled = bool(self.app.config.get("PLUGIN_DEBUG"))
        info = {
            "enabled": enabled,
            "plugin": {"id": self.id, "name": self.name, "version": self.version},
            "host_version": self.host.version,
            "permissions": sorted(self.permissions),
        }
        if not enabled:
            info["hint"] = "在 config.ini 的 [plugin] 段加上 debug = 1 并重启，可看到请求快照"
            return info
        env = self._environ
        info.update({
            "request": {
                "method": env.get("REQUEST_METHOD"),
                "path": env.get("PATH_INFO"),
                "script_name": env.get("SCRIPT_NAME"),
                "remote_addr": env.get("REMOTE_ADDR"),
            },
            "identity": self.identity,
            "events": [e for e in EVENTS if e in _EVENTS and self.id in (_EVENTS[e] or {})],
            "jobs": [j.to_dict() for j in self.jobs._jobs.values()][-10:],
        })
        return info

    def register_control(self, key: str, label: str, desc: str = "",
                         type: str = "bool", default=True) -> None:
        """运行时追加一个管控项。

        注意：``create_app()`` 每次加载都会执行，所以这里注册的项在重启后依然存在；
        但**写在请求处理里的** register_control 只对该进程有效，重启即丢（值会成孤儿）。
        能写进 manifest 的就写 manifest。
        """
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

    # ---------------- 内部助手（SDK 自用，不写进文档） ----------------

    def host_context(self):
        """进入**主站**应用上下文。

        平台的部分函数（visibility / settings_resolver）走主站的 `get_db()`，
        依赖 `current_app.config["DB_PATH"]`。插件请求里 current_app 是插件自己的
        Flask 应用，直接调用会 KeyError: 'DB_PATH'，所以 SDK 内部统一包一层。
        """
        return self.app.app_context()

    def _students_list(self, class_name=None, keyword=None, active_only=True) -> list[dict]:
        sql = "SELECT id, name, class_name, exam_no, is_active FROM students WHERE 1=1"
        args: list = []
        if active_only:
            sql += " AND is_active=1"
        if class_name:
            sql += " AND class_name=?"
            args.append(class_name)
        rows = self._q(sql, args)
        out = []
        for r in rows:
            item = dict(r)
            if keyword:
                kw = keyword.strip()
                if kw not in (item["name"] or "") and kw not in (item["id"] or ""):
                    continue
            out.append(item)
        return out

    def _student_row(self, student_id: str | None) -> dict | None:
        if not student_id:
            return None
        row = self.main_query_one("SELECT * FROM students WHERE id=?", (student_id,))
        return dict(row) if row else None


def _file_dict(row, extra: dict | None = None) -> dict:
    """把 files 表行转成插件可用的字典（不含 storage_path 这类绝对路径）。"""
    data = {
        "id": row["id"],
        "kind": row["kind"],
        "title": row["title"],
        "fmt_key": row["fmt_key"],
        "ext": row["ext"],
        "size": row["size"],
        "sent_at": row["sent_at"],
        "preview_status": row["preview_status"],
        "bound_student_id": row["bound_student_id"],
        "scope_type": row["scope_type"],
        "folder_id": row["folder_id"],
    }
    if extra is not None:
        data.update({
            "openable": bool(extra.get("openable")),
            "reason": extra.get("reason") or "",
            "unread": bool(extra.get("unread")),
        })
    return data


def _make_logger(path: Path) -> logging.Logger:
    """给每个插件一个独立的日志文件（5MB × 3 轮转，避免无限增长）。

    每次调用都**重建** handler：以前用 ``if not logger.handlers`` 复用旧 handler，
    卸载重装 / 清空日志（文件被 unlink）后 handler 仍指向**已删除的 inode**，
    新日志全部写进黑洞，教师端「日志」页永远是空的。
    """
    logger = logging.getLogger(f"essay.plugin.{path.parent.parent.name}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for old in list(logger.handlers):
        logger.removeHandler(old)
        try:
            old.close()
        except Exception:
            pass
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
        logger.addHandler(handler)
    except OSError:
        logger.addHandler(logging.NullHandler())
    return logger


def reset_plugin_logger(pid: str, path: Path) -> None:
    """日志文件被外部删除（教师点「清空日志」）后调用：重建 handler。

    不重建的话 RotatingFileHandler 还握着已删除文件的句柄，新日志写不进磁盘。
    """
    _make_logger(path)
