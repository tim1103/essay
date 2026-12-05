"""学情速览（示例插件）

演示四件事：
1. 通过 ctx 读取学生信息        —— 需要在 manifest 里声明 students.read 权限
2. 数据写进插件自己的 SQLite    —— ctx.db()，与主库完全隔离
3. 对外暴露一个 API              —— ctx.expose_api()，别的插件可以调用
4. 渲染 HTML 片段               —— 服务端渲染后由主站内联到学生端页面（不使用 iframe）
"""
from __future__ import annotations

from flask import Flask, jsonify, render_template, request


def create_app(ctx):
    """宿主调用这个函数拿到插件的 Flask 应用。

    ctx 是宿主注入的上下文（不要 import 宿主内部模块，只用 ctx 上的能力）。
    """
    app = Flask(__name__)

    # ---- 插件自己的数据库（独立文件、独立 WAL，与主库零锁竞争）----
    # ctx.db() 是**线程局部**连接：建表可以在这里做，但处理请求时一定要重新取，
    # 不要把连接捕获进闭包（多线程下会串数据，宿主每个请求结束还会回收它）。
    ctx.db().execute(
        "CREATE TABLE IF NOT EXISTS visit ("
        "id INTEGER PRIMARY KEY, sid TEXT, name TEXT, at TEXT)"
    )

    # ---- 对外暴露的 API（别的插件可用 ctx.call_plugin 调）----
    def summarize(class_name=None):
        students = ctx.students.list(class_name=class_name)
        return {
            "count": len(students),
            "class_name": class_name,
            "classes": ctx.students.classes(),
        }

    ctx.expose_api("summarize", summarize)

    # ---- 教师端面板（独立整页）----
    @app.get("/panel")
    def panel():
        # 纵深防御：宿主的代理层已按 manifest 拦角色，这里插件自己再判一次
        if not ctx.is_teacher:
            return '<p class="muted">仅教师可查看学情速览。</p>'
        students = ctx.students.list()
        by_class = {}
        for s in students:
            name = s["class_name"] or "未分班"
            by_class[name] = by_class.get(name, 0) + 1
        ctx.audit("demo_panel", f"查看了 {len(students)} 名学生的学情速览")
        return render_template("panel.html", students=students, by_class=by_class,
                               classes=ctx.students.classes())

    # ---- 学生端视图（片段注入主页面）----
    @app.get("/student")
    def student_view():
        me = ctx.student
        if not me:
            return '<p class="muted">仅学生可查看本页面。</p>'
        db = ctx.db()   # 每请求现取（线程局部连接）
        db.execute(
            "INSERT INTO visit (sid, name, at) VALUES (?,?,?)",
            (me.get("id", ""), me.get("name", ""), ctx.now()),
        )
        visits = db.execute("SELECT COUNT(*) AS c FROM visit").fetchone()["c"]
        mine = db.execute(
            "SELECT COUNT(*) AS c FROM visit WHERE sid=?", (me.get("id", ""),)
        ).fetchone()["c"]
        classmates = ctx.students.list(class_name=me.get("class_name")) if me.get("class_name") else []
        return render_template("student.html", me=me, visits=visits, mine=mine,
                               classmates=classmates)

    # ---- 一个普通 JSON 接口（演示插件自有的接口）----
    @app.get("/api/summary")
    def api_summary():
        return jsonify(summarize(request.args.get("class_name")))

    return app
