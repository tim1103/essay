"""错题本（示例插件②）

与示例①「学情速览」相比，本插件额外演示六件事：

1. **双向数据流** —— 学生端写入 → 教师端聚合查看（示例①只有单向读取）
2. **插件间 API 调用** —— ctx.list_plugins() / ctx.call_plugin()，并演示
   目标插件未安装时的优雅降级（不报错、不影响本插件）
3. **三种管控项类型齐全** —— bool / int / text（示例①只有 bool）
4. **学生端 fetch 交互** —— 新增、筛选、标记已掌握，全程局部刷新，不整页跳
5. **平台管控叠加** —— 用 settings.read 权限读主站生效值，插件 UI 尊重平台开关
6. **插件自有导出** —— 教师端一键导出 CSV

数据一律落在插件自己的 SQLite（data/plugins/wrongbook/data/plugin.db），主库零感知。

⚠ 线程安全提醒：ctx.db() 返回的是**线程局部连接**，所以每次请求都要重新取，
不要在 create_app 里把连接捕获进闭包（那样多个请求线程会共用一条连接）。
"""
from __future__ import annotations

import csv
import io

from flask import Flask, Response, jsonify, render_template, request, url_for

# 插件自己的表（建在插件自己的库里，主库完全没有这张表）
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS item ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " sid TEXT NOT NULL,"
    " sname TEXT,"
    " subject TEXT,"
    " knowledge TEXT,"
    " reason TEXT,"
    " level INTEGER DEFAULT 1,"
    " mastered INTEGER DEFAULT 0,"
    " created_at TEXT"
    ")"
)
INDEX_SQL = "CREATE INDEX IF NOT EXISTS idx_item_sid ON item(sid)"

LEVELS = {1: "没思路", 2: "粗心", 3: "完全不会"}


def create_app(ctx):
    """宿主调用这个入口拿到插件的 Flask 应用。

    ctx 是宿主注入的上下文：只用 ctx 上的能力，不要 import 宿主内部模块。
    """
    app = Flask(__name__)

    # 建表只在加载时做一次；表是持久化的，任何连接都能看到。
    boot = ctx.db()
    boot.execute(SCHEMA)
    boot.execute(INDEX_SQL)

    # ---------------- 内部工具 ----------------

    def db():
        """每请求取当前线程的连接（ctx.db() 是线程局部的）。"""
        return ctx.db()

    def ctrl(key, fallback=None):
        """读取插件自己的管控项取值；类型按 manifest 声明安全转换。"""
        spec = next((c for c in ctx.manifest.controls if c.key == key), None)
        default = spec.default if spec is not None else fallback
        value = ctx.settings.get(key, default)
        if spec is not None and spec.type == "int":
            try:
                value = int(value)
            except (TypeError, ValueError):
                value = spec.default
        elif spec is not None and spec.type == "bool":
            value = bool(value)
        elif spec is not None and spec.type == "text":
            value = str(value)
        return value

    def platform():
        """平台侧（主站）管控生效值 —— 两层管控叠加的第一层。"""
        try:
            return ctx.platform.settings.effective()
        except Exception as exc:
            ctx.log(f"读取平台管控生效值失败：{exc}", "warn")
            return {}

    def my_items(sid, keyword="", mastered=None):
        sql = "SELECT * FROM item WHERE sid=?"
        args = [sid]
        if keyword:
            sql += " AND (subject LIKE ? OR knowledge LIKE ? OR reason LIKE ?)"
            args += ["%" + keyword + "%"] * 3
        if mastered in (0, 1):
            sql += " AND mastered=?"
            args.append(mastered)
        sql += " ORDER BY mastered ASC, id DESC"
        return [dict(r) for r in db().execute(sql, args).fetchall()]

    def today_count(sid):
        today = ctx.now()[:10]
        row = db().execute(
            "SELECT COUNT(*) AS c FROM item WHERE sid=? AND created_at LIKE ?",
            (sid, today + "%"),
        ).fetchone()
        return int(row["c"]) if row else 0

    # ---------------- 对外暴露的 API（供其它插件调用） ----------------

    def api_list_items(student_id, include_mastered=True, limit=200):
        """按学号查该学生的错题。"""
        sql = "SELECT * FROM item WHERE sid=?"
        args = [str(student_id)]
        if not include_mastered:
            sql += " AND mastered=0"
        sql += " ORDER BY id DESC LIMIT ?"
        try:
            args.append(max(1, min(1000, int(limit))))
        except (TypeError, ValueError):
            args.append(200)
        return [dict(r) for r in db().execute(sql, args).fetchall()]

    def api_knowledge_stats(class_name=None):
        """按知识点统计：错题数、涉及人数、已掌握数。"""
        sql = ("SELECT knowledge, COUNT(*) AS n, COUNT(DISTINCT sid) AS students,"
               " SUM(mastered) AS mastered FROM item WHERE knowledge <> ''")
        args = []
        if class_name:
            ids = [s["id"] for s in ctx.students.list(class_name=class_name)]
            if not ids:
                return []
            sql += " AND sid IN (%s)" % ",".join("?" * len(ids))
            args += ids
        sql += " GROUP BY knowledge ORDER BY n DESC, knowledge"
        return [dict(r) for r in db().execute(sql, args).fetchall()]

    ctx.expose_api("list_items", api_list_items)
    ctx.expose_api("knowledge_stats", api_knowledge_stats)

    # ---------------- 学生端视图（片段注入，不用 iframe） ----------------

    @app.get("/mine")
    def mine():
        me = ctx.student
        if not me:
            return '<p class="muted">只有学生账号可以查看错题本。</p>'

        plat = platform()
        items = my_items(me["id"])
        limit = int(ctrl("daily_limit", 20))
        return render_template(
            "mine.html",
            me=me,
            items=items,
            today=today_count(me["id"]),
            limit=limit,
            tip=str(ctrl("tip", "")),
            # —— 两层管控叠加 ——
            allow_search=bool(plat.get("search_show", True)),   # 平台关了搜索，插件也不给搜索框
            list_on=bool(plat.get("file_list_show", True)),     # 平台关了列表，给个说明
            csrf=ctx.csrf_token(),
            script_url=url_for("static", filename="wrongbook.js"),
            css_url=url_for("static", filename="wrongbook.css"),
            levels=LEVELS,
        )

    @app.get("/api/items")
    def api_items():
        me = ctx.student
        if not me:
            return jsonify({"error": "forbidden", "message": "仅学生可用"}), 403
        keyword = (request.args.get("q") or "").strip()[:40]
        mastered = request.args.get("mastered", "")
        mastered = int(mastered) if mastered in ("0", "1") else None
        return jsonify({"items": my_items(me["id"], keyword, mastered)})

    @app.post("/api/items")
    def api_add_item():
        me = ctx.student
        if not me:
            return jsonify({"error": "forbidden", "message": "仅学生可用"}), 403
        data = request.get_json(silent=True) or {}
        subject = str(data.get("subject") or "").strip()[:40]
        knowledge = str(data.get("knowledge") or "").strip()[:60]
        reason = str(data.get("reason") or "").strip()[:200]
        if not subject and not knowledge:
            return jsonify({"error": "invalid", "message": "科目或知识点至少填一项"}), 400
        try:
            level = int(data.get("level") or 1)
        except (TypeError, ValueError):
            level = 1
        level = level if level in LEVELS else 1

        limit = int(ctrl("daily_limit", 20))
        if today_count(me["id"]) >= limit:
            return jsonify({"error": "limit",
                            "message": f"今日记录已达上限（{limit} 条），明天再来"}), 429

        db().execute(
            "INSERT INTO item (sid, sname, subject, knowledge, reason, level,"
            " mastered, created_at) VALUES (?,?,?,?,?,?,0,?)",
            (me["id"], me.get("name", ""), subject, knowledge, reason, level, ctx.now()),
        )
        ctx.audit("wrongbook_add", f"{me['id']} 记录错题：{knowledge or subject}")
        return jsonify({"ok": True, "today": today_count(me["id"]), "limit": limit})

    @app.post("/api/items/<int:item_id>/mastered")
    def api_toggle_mastered(item_id: int):
        me = ctx.student
        if not me:
            return jsonify({"error": "forbidden", "message": "仅学生可用"}), 403
        row = db().execute("SELECT * FROM item WHERE id=? AND sid=?",
                           (item_id, me["id"])).fetchone()
        if row is None:
            return jsonify({"error": "not_found", "message": "错题不存在"}), 404
        new_val = 0 if row["mastered"] else 1
        db().execute("UPDATE item SET mastered=? WHERE id=?", (new_val, item_id))
        return jsonify({"ok": True, "mastered": new_val})

    # ---------------- 教师端面板（独立整页） ----------------

    @app.get("/dashboard")
    def dashboard():
        # 纵深防御：宿主的代理层已经按 manifest 拦了角色，这里插件自己再判一次
        if not ctx.is_teacher:
            return '<p class="muted">仅教师可查看错题分析。</p>'
        plat = platform()
        raw_rows = [dict(r) for r in db().execute(
            "SELECT * FROM item ORDER BY id DESC").fetchall()]
        # 预先补上班级名（模板里不要直接碰 ctx）
        rows = []
        for r in raw_rows:
            stu = ctx.students.get(r["sid"]) or {}
            r["class_name"] = stu.get("class_name", "") or "未分班"
            rows.append(r)

        total = len(rows)
        mastered_n = sum(1 for r in rows if r["mastered"])
        involved = len({r["sid"] for r in rows})
        stats = api_knowledge_stats()

        by_class = {}
        for r in rows:
            slot = by_class.setdefault(r["class_name"], {"n": 0, "mastered": 0})
            slot["n"] += 1
            slot["mastered"] += 1 if r["mastered"] else 0

        # ---- 插件生态：列出已安装插件，并演示跨插件调用（含降级） ----
        peers = [p for p in ctx.list_plugins() if p["id"] != ctx.id]
        peer_call = None
        try:
            peer_call = ctx.call_plugin("demo_plugin", "summarize")
        except Exception as exc:
            peer_call = {"error": str(exc)}

        ctx.audit("wrongbook_dashboard", f"查看了错题分析面板（{total} 条错题）")
        return render_template(
            "dashboard.html",
            rows=rows, total=total, mastered_n=mastered_n, involved=involved,
            stats=stats, by_class=by_class, peers=peers, peer_call=peer_call,
            platform_note=(not plat.get("file_list_show", True)),
            enabled=bool(ctrl("enabled", True)),
            limit=int(ctrl("daily_limit", 20)),
            tip=str(ctrl("tip", "")),
            levels=LEVELS,
        )

    @app.get("/api/stats")
    def api_stats():
        return jsonify({
            "total": db().execute("SELECT COUNT(*) AS c FROM item").fetchone()["c"],
            "knowledge": api_knowledge_stats(),
        })

    @app.get("/export.csv")
    def export_csv():
        """导出错题明细 CSV（教师端一键下载）。"""
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["学号", "姓名", "班级", "科目", "知识点", "错因",
                         "掌握程度", "是否已掌握", "记录时间"])
        for r in db().execute("SELECT * FROM item ORDER BY id DESC").fetchall():
            stu = ctx.students.get(r["sid"]) or {}
            writer.writerow([
                r["sid"], r["sname"] or "", stu.get("class_name", ""),
                r["subject"] or "", r["knowledge"] or "", r["reason"] or "",
                LEVELS.get(r["level"], ""), "已掌握" if r["mastered"] else "未掌握",
                r["created_at"] or "",
            ])
        payload = "﻿" + buf.getvalue()  # BOM：Excel 打开中文不乱码
        return Response(
            payload,
            content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": "attachment; filename=wrongbook.csv"},
        )

    return app
