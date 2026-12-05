"""最小可运行插件骨架（教师端片段 + 学生端片段 + 一个写接口 + 一个对外 API）。

改 manifest.json 里的 id / name 之后就能直接打包上传。
这里演示的四件事覆盖了绝大多数插件：读平台数据、写自己的库、渲染片段、
用 fetch 局部刷新（带 CSRF）。
"""
from __future__ import annotations

from flask import Flask, jsonify, render_template, request

# 插件自己的表：建在自己的库里（data/plugins/<id>/data/plugin.db），主库零感知
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS note ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " sid TEXT NOT NULL,"
    " body TEXT NOT NULL,"
    " created_at TEXT NOT NULL)"
)


def create_app(ctx):
    """宿主调用这个入口拿到插件的 Flask 应用。

    只用 ctx 上的能力，不要 `from app.xxx import ...`（宿主升级会打断你）。
    """
    app = Flask(__name__)

    # 建表放在加载期做一次就够了：表是持久化的，任何连接都看得到。
    ctx.db().execute(SCHEMA)

    # ---------------- 内部工具 ----------------

    def ctl(key):
        """读插件自己的管控项，按 manifest 声明的类型做一次安全转换。"""
        spec = next((c for c in ctx.manifest.controls if c.key == key), None)
        default = spec.default if spec is not None else None
        value = ctx.settings.get(key, default)
        if spec is not None and spec.type == "bool":
            return bool(value)
        if spec is not None and spec.type == "int":
            try:
                return int(value)
            except (TypeError, ValueError):
                return spec.default
        return value

    def stats():
        """统计口径集中在这里，模板与 API 共用一份。"""
        db = ctx.db()          # 每请求现取：ctx.db() 是线程局部连接
        total = db.execute("SELECT COUNT(*) AS c FROM note").fetchone()["c"]
        return {"total": total, "students": ctx.students.count()}

    # ---------------- 对外暴露的 API ----------------
    # 名字必须与 manifest.apis 一一对应，否则安装会被拒绝（防"偷偷全暴露"）。

    def summary(class_name=None):
        data = stats()
        data["class_name"] = class_name or ""
        return data

    ctx.expose_api("summary", summary)

    # ---------------- 教师端（inline 片段） ----------------

    @app.get("/panel")
    def panel():
        return render_template("panel.html", data=stats(),
                               enabled=ctl("student_entry"),
                               csrf=ctx.csrf_token())

    # ---------------- 学生端（inline 片段） ----------------

    @app.get("/mine")
    def mine():
        me = ctx.student or {}
        rows = ctx.db().execute(
            "SELECT body, created_at FROM note WHERE sid=? ORDER BY id DESC LIMIT 20",
            (me.get("id", ""),)).fetchall()
        return render_template("student.html", me=me,
                               rows=[dict(r) for r in rows],
                               csrf=ctx.csrf_token())

    # ---------------- 写接口 ----------------
    # 主站守卫已经校验过 CSRF（/plug/* 的写请求同样受管），这里只写业务。

    @app.post("/api/note")
    def add_note():
        data = request.get_json(silent=True) or {}
        body = str(data.get("body") or "").strip()
        if not body:
            return jsonify({"error": "内容不能为空"}), 400
        me = ctx.student or {}
        if not me:
            return jsonify({"error": "仅学生可提交"}), 403
        ctx.db().execute(
            "INSERT INTO note (sid, body, created_at) VALUES (?,?,?)",
            (me["id"], body[:500], ctx.now()))
        return jsonify({"ok": True, "total": stats()["total"]})

    return app
