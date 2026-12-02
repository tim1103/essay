"""通知推送（示例插件③）

演示一件事：**插件给用户推送提示消息**。

    ctx.notify.push(
        title="本周有 3 份新报告",
        body="点击查看你的最新作文批改",
        link="/plug/notify_demo/inbox",
        class_name="高一(1)班",     # 或 students=[...] / all_students=True
        level="info",
    )

推出去的消息会落在学生端的**消息中心**里，和「新文件 / 新成绩」归在一起计数，
侧栏的红点也会一起变。消息在学生端点「查看」时自动标记已读。

要点：

1. 需要在 manifest 里声明 ``notify.push`` 权限，否则调用会被权限门拦下；
2. ``link`` 只能是**站内相对路径**（以单个 / 开头），外链会被直接丢弃；
3. 消息本体存在宿主的消息表里（属于平台的投递记录），插件自己的业务数据
   仍然只落在插件的 SQLite —— 两者互不干扰。
"""
from __future__ import annotations

from flask import Flask, jsonify, render_template, request, url_for

# 插件自己的表：只记录「本插件推送过什么」的台账
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS push_log ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " title TEXT,"
    " body TEXT,"
    " target TEXT,"
    " level TEXT,"
    " recipients INTEGER DEFAULT 0,"
    " created_at TEXT"
    ")"
)

LEVELS = ("info", "warn", "urgent")


def create_app(ctx):
    """宿主调用这个入口拿到插件的 Flask 应用。"""
    app = Flask(__name__)

    boot = ctx.db()
    boot.execute(SCHEMA)

    def db():
        """每请求取当前线程的连接（ctx.db() 是线程局部的）。"""
        return ctx.db()

    def ctrl(key, fallback=None):
        spec = next((c for c in ctx.manifest.controls if c.key == key), None)
        default = spec.default if spec is not None else fallback
        value = ctx.settings.get(key, default)
        if spec is not None and spec.type == "text":
            value = str(value)
        return value

    def level_of(text=None):
        v = str(text or ctrl("default_level", "info") or "info").strip().lower()
        return v if v in LEVELS else "info"

    def log_push(title, body, target, level, n):
        db().execute(
            "INSERT INTO push_log (title, body, target, level, recipients, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (title, body, target, level, n, ctx.now()),
        )

    # ---------------- 对外暴露的 API（供其它插件调用） ----------------

    def api_push_digest(student_id=None, class_name=None):
        """给指定学生或某个班推送一条学情摘要。"""
        title = "有一份新的学情报告"
        body = "点击查看最新批改详情。"
        if student_id:
            targets = [student_id]
            label = student_id
        elif class_name:
            targets = [s["id"] for s in ctx.students.list(class_name=class_name)]
            label = class_name
        else:
            targets = [s["id"] for s in ctx.students.list()]
            label = "全体学生"
        n = ctx.notify.push(title, body, students=targets, link="/plug/notify_demo/inbox",
                            level=level_of())
        log_push(title, body, label, level_of(), n)
        return {"ok": True, "recipients": n, "target": label}

    def api_sent_summary():
        row = db().execute(
            "SELECT COUNT(*) AS c, COALESCE(SUM(recipients),0) AS n FROM push_log"
        ).fetchone()
        return {"batches": int(row["c"]), "recipients": int(row["n"])}

    ctx.expose_api("push_digest", api_push_digest)
    ctx.expose_api("sent_summary", api_sent_summary)

    # ---------------- 教师端：推送台 ----------------

    @app.get("/console")
    def console():
        if not ctx.is_teacher:
            return '<p class="muted">仅教师可查看通知推送台。</p>'
        students = ctx.students.list()
        classes = ctx.students.classes()
        logs = [dict(r) for r in db().execute(
            "SELECT * FROM push_log ORDER BY id DESC LIMIT 50").fetchall()]
        ctx.audit("notify_console", f"查看了通知推送台（{len(logs)} 条记录）")
        return render_template(
            "console.html",
            students=students,
            classes=classes,
            logs=logs,
            level=level_of(),
            csrf=ctx.csrf_token(),
            script_url=url_for("static", filename="notify_demo.js"),
        )

    @app.post("/api/push")
    def api_push():
        if not ctx.is_teacher:
            return jsonify({"error": "forbidden", "message": "仅教师可用"}), 403
        data = request.get_json(silent=True) or {}
        title = str(data.get("title") or "有一条新的学情提醒").strip()[:200]
        body = str(data.get("body") or "").strip()[:2000]
        level = level_of(data.get("level"))
        link = str(data.get("link") or "/plug/notify_demo/inbox").strip()
        scope = str(data.get("scope") or "all").strip()

        if scope == "student":
            sid = str(data.get("student_id") or "").strip()
            if not sid:
                return jsonify({"error": "invalid", "message": "请选择学生"}), 400
            targets = [sid]
            label = sid
        elif scope == "class":
            cls = str(data.get("class_name") or "").strip()
            if not cls:
                return jsonify({"error": "invalid", "message": "请选择班级"}), 400
            targets = [s["id"] for s in ctx.students.list(class_name=cls)]
            label = cls
        else:
            targets = [s["id"] for s in ctx.students.list()]
            label = "全体学生"

        if not targets:
            return jsonify({"error": "invalid", "message": "没有收件人"}), 400

        try:
            n = ctx.notify.push(title, body, students=targets, link=link, level=level)
        except PermissionError as exc:
            return jsonify({"error": "forbidden", "message": str(exc)}), 403
        except ValueError as exc:
            return jsonify({"error": "invalid", "message": str(exc)}), 400
        log_push(title, body, label, level, n)
        return jsonify({"ok": True, "recipients": n, "target": label, "level": level})

    @app.get("/api/logs")
    def api_logs():
        rows = [dict(r) for r in db().execute(
            "SELECT * FROM push_log ORDER BY id DESC LIMIT 50").fetchall()]
        return jsonify({"items": rows})

    # ---------------- 学生端：我的通知 ----------------

    @app.get("/inbox")
    def inbox():
        me = ctx.student
        if not me:
            return '<p class="muted">只有学生账号可以查看通知。</p>'
        # 学生端消息中心已经统一展示插件消息；这里给插件一个自己的视角，
        # 演示「插件能通过 SDK 读回自己投递的消息」（不直接查主库）。
        try:
            mine = ctx.notify.list_for(me["id"], limit=20)
        except Exception as exc:
            ctx.log(f"读取投递记录失败：{exc}", "warn")
            mine = []
        return render_template("inbox.html", me=me, items=mine)

    return app
