"""AI 学情点评（示例插件④）

本插件演示一件此前没做过的事：**插件自己与 AI 服务商交互**。

宿主（学情中心）只做两件事：
1. 保管教师填写的「API 地址 + KEY」，加密存放；
2. 按 manifest 声明的权限（``ai.use``）把凭据交给插件。

拿到凭据后，**请求怎么发、协议怎么解析、提示词怎么写，全部由本插件决定** ——
宿主不代转请求、不代管各家服务商的协议差异。想换服务商，改本插件的代码即可，
不用动平台。

本插件做的事：
1. 教师端「AI 点评台」：选学生 → 采集该生的平台学情数据 → 调 AI 生成点评；
2. 生成结果存**插件自己的库**（主库零业务数据）；
3. 可选：同时通过平台消息中心（``ctx.notify.push``）推送给学生，
   学生在自己的「消息中心」里看到 —— 与 v1.6.0 的消息聚合是同一条通道。

⚠ 线程安全提醒：ctx.db() 返回的是**线程局部连接**，每次请求都要重新取，
不要在 create_app 里把连接捕获进闭包。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from flask import Flask, jsonify, render_template, request, url_for

# 插件自己的表（建在插件自己的库里，主库完全没有这张表）
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS comment ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " sid TEXT NOT NULL,"
    " sname TEXT,"
    " content TEXT NOT NULL,"
    " model TEXT,"
    " pushed INTEGER DEFAULT 0,"
    " created_at TEXT"
    ")"
)
INDEX_SQL = "CREATE INDEX IF NOT EXISTS idx_comment_sid ON comment(sid)"

# 采集学情时看最近多少条记录
RECENT_LIMIT = 8


def create_app(ctx):
    """宿主调用这个入口拿到插件的 Flask 应用。

    ctx 是宿主注入的上下文：只用 ctx 上的能力，不要 import 宿主内部模块。
    """
    app = Flask(__name__)

    boot = ctx.db()
    boot.execute(SCHEMA)
    boot.execute(INDEX_SQL)

    # ---------------- 内部工具 ----------------

    def db():
        """每请求取当前线程的连接（ctx.db() 是线程局部的）。"""
        return ctx.db()

    def ctrl(key, default=None):
        return ctx.settings.get(key, default)

    def now():
        return ctx.now()

    def esc(text):
        return ctx.escape(text)

    # ---------------- 取用平台 AI 凭据 ----------------

    def ai_config():
        """向宿主要 AI 凭据。

        需要 manifest 声明 ai.use 权限，否则宿主会直接拒绝并写审计。
        拿到的就是原始地址 + KEY，后面的交互由本插件自己做。
        """
        return ctx.ai.config()

    def call_ai(prompt, system=""):
        """本插件自己发请求给 AI 服务商。

        这里刻意**不用**平台的 chat()：演示插件可以完全按自己的方式
        （甚至自己的协议、自己的重试策略）去和服务商打交道。
        协议按 OpenAI 兼容的 /chat/completions 写。
        """
        cfg = ai_config()
        if not cfg.get("enabled"):
            return {"ok": False, "error": "平台 AI 服务未启用或未配置，请教师到「AI 服务」页填写"}
        base = (cfg.get("api_base") or "").rstrip("/")
        if base.endswith("/chat/completions"):
            url = base
        else:
            url = base + "/chat/completions"

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload = {"messages": messages}
        if cfg.get("model"):
            payload["model"] = cfg["model"]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {cfg.get('api_key') or ''}")

        timeout = max(5, min(300, int(cfg.get("timeout") or 60)))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            return {"ok": False, "error": f"AI 服务返回 {exc.code}：{detail or exc.reason}"}
        except urllib.error.URLError as exc:
            return {"ok": False, "error": f"无法连接 AI 服务：{exc.reason}"}
        except Exception as exc:
            return {"ok": False, "error": f"调用失败：{type(exc).__name__}: {exc}"}

        try:
            data = json.loads(raw)
        except ValueError:
            return {"ok": False, "error": "AI 服务返回的不是合法 JSON"}

        try:
            choices = data.get("choices") or []
            text = ""
            if choices:
                msg = choices[0].get("message") or {}
                text = str(msg.get("content") or "")
        except (AttributeError, IndexError, TypeError):
            text = ""
        if not text:
            return {"ok": False, "error": "AI 服务未返回文本内容"}
        return {"ok": True, "text": text, "model": data.get("model", cfg.get("model", ""))}

    # ---------------- 采集平台学情数据 ----------------

    def collect_context(student_id):
        """采集该生的学情素材（读主库的数据，属于 students.read 能力范畴）。"""
        stu = ctx.students.get(student_id)
        if stu is None:
            return None

        rows = ctx.main_query(
            "SELECT title, sent_at, status FROM files"
            " WHERE status='published' AND scope_type IN ('all','class')"
            " ORDER BY sent_at DESC LIMIT ?", (RECENT_LIMIT,))
        files = [f"{r['title']}（{r['sent_at'] or ''}）" for r in rows]

        grades = ctx.main_query(
            "SELECT title, sent_at FROM grades WHERE status='published'"
            " ORDER BY sent_at DESC LIMIT ?", (RECENT_LIMIT,))
        grade_titles = [g["title"] for g in grades]

        # 本插件自己存的点评数量（业务数据只在插件自己的库里）
        n = db().execute("SELECT COUNT(*) FROM comment WHERE sid=?", (student_id,)).fetchone()[0]

        return {
            "id": stu["id"],
            "name": stu["name"],
            "class_name": stu["class_name"],
            "files": files,
            "grades": grade_titles,
            "comment_count": n,
        }

    def build_prompt(info, extra=""):
        """把学情素材拼成给 AI 的提示词。"""
        style = str(ctrl("style", "鼓励为主。"))
        lines = [
            f"学生：{info['name']}（学号 {info['id']}，班级 {info['class_name'] or '未分班'}）",
            f"最近收到的资料：{'；'.join(info['files']) or '（无）'}",
            f"最近的成绩：{'；'.join(info['grades']) or '（无）'}",
        ]
        if extra:
            lines.append(f"教师补充：{extra}")
        lines.append(f"请用以下口吻写学情点评：{style}")
        return "\n".join(lines)

    # ---------------- 存点评 ----------------

    def save_comment(student_id, sname, content, model):
        db().execute(
            "INSERT INTO comment (sid, sname, content, model, pushed, created_at)"
            " VALUES (?,?,?,?,0,?)",
            (student_id, sname or "", content, model or "", now()))
        return db().execute("SELECT last_insert_rowid()").fetchone()[0]

    def comments_of(student_id, limit=20):
        rows = db().execute(
            "SELECT * FROM comment WHERE sid=? ORDER BY id DESC LIMIT ?",
            (student_id, limit)).fetchall()
        return [dict(r) for r in rows]

    # ---------------- 对外 API ----------------

    def api_list_comments(student_id, limit=20):
        return comments_of(student_id, limit=int(limit or 20))

    def api_ai_status():
        """凭据是否就绪 —— 不返回 KEY 明文。"""
        cfg = ai_config()
        return {
            "ready": bool(cfg.get("enabled")),
            "api_base": cfg.get("api_base", ""),
            "model": cfg.get("model", ""),
        }

    ctx.expose_api("list_comments", api_list_comments)
    ctx.expose_api("ai_status", api_ai_status)

    # ---------------- 教师端视图 ----------------

    @app.get("/console")
    def console():
        students = ctx.students.list()
        try:
            status = api_ai_status()
        except Exception:
            status = {"ready": False, "api_base": "", "model": ""}
        return render_template(
            "console.html",
            students=students,
            status=status,
            recent=[dict(r) for r in db().execute(
                "SELECT * FROM comment ORDER BY id DESC LIMIT 20").fetchall()],
            auto_push=bool(ctrl("auto_push", True)),
            csrf=ctx.csrf_token(),
            script_url=url_for("static", filename="ai_comment.js"),
            css_url=url_for("static", filename="ai_comment.css"),
        )

    @app.post("/api/generate")
    def api_generate():
        if not ctx.is_teacher:
            return jsonify({"error": "forbidden", "message": "仅教师可用"}), 403

        body = request.get_json(silent=True) or {}
        student_id = str(body.get("student_id") or "").strip()
        extra = str(body.get("extra") or "").strip()[:300]
        if not student_id:
            return jsonify({"error": "bad_request", "message": "请选择学生"}), 400

        info = collect_context(student_id)
        if info is None:
            return jsonify({"error": "not_found", "message": "学生不存在"}), 404

        res = call_ai(build_prompt(info, extra),
                      system="你是中学班主任助手，只输出点评正文，不要解释。")
        if not res.get("ok"):
            return jsonify({"error": "ai_error", "message": res.get("error") or "AI 调用失败"}), 502

        text = str(res.get("text") or "").strip()[:1000]
        if not text:
            return jsonify({"error": "ai_error", "message": "AI 未返回内容"}), 502

        save_comment(student_id, info["name"], text, res.get("model", ""))

        pushed = 0
        if ctrl("auto_push", True):
            try:
                pushed = ctx.notify.push(
                    title="AI 学情点评",
                    body=text,
                    students=[student_id],
                    link="/plug/ai_comment/inbox",
                    level="info",
                )
                db().execute(
                    "UPDATE comment SET pushed=1 WHERE id=(SELECT MAX(id) FROM comment)")
            except Exception as exc:
                ctx.log(f"推送点评失败：{exc}", "warn")

        return jsonify({"ok": True, "text": text, "pushed": pushed,
                        "model": res.get("model", "")})

    # ---------------- 学生端视图（片段注入，不用 iframe） ----------------

    @app.get("/inbox")
    def inbox():
        me = ctx.student
        if not me:
            return '<p class="muted">只有学生账号可以查看点评。</p>'
        return render_template(
            "inbox.html",
            me=me,
            items=comments_of(me["id"]),
            script_url=url_for("static", filename="ai_comment.js"),
            css_url=url_for("static", filename="ai_comment.css"),
        )

    return app
