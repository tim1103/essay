"""插件系统端到端自检（可独立运行，不影响正式数据）。

用法：
    python scripts/plugin_test.py

覆盖：安装 → 即刻生效 → 学生端片段注入 → 管控开关联动 → 插件间 API
      → 热升级 → 停用 → 启用 → 回滚 → 卸载 → 越权拦截。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✓ {name}")
    else:
        FAIL.append((name, detail))
        print(f"  ✗ {name}  {detail}")


def csrf(client) -> str:
    with client.session_transaction() as s:
        return s.get("csrf", "")


def make_zip(source: Path, version: str = "1.0.0") -> bytes:
    """把示例插件目录打成 ZIP（内存），可指定版本号。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(source.rglob("*")):
            if path.is_dir() or "__pycache__" in path.parts:
                continue
            name = str(path.relative_to(source))
            data = path.read_bytes()
            if name == "manifest.json":
                manifest = json.loads(data.decode("utf-8"))
                manifest["version"] = version
                data = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
            zf.writestr(name, data)
    return buf.getvalue()


def upload(client, data: bytes, filename="demo_plugin.zip"):
    return client.post("/api/plugins/install",
                       data={"file": (io.BytesIO(data), filename)},
                       content_type="multipart/form-data",
                       headers={"X-CSRF-Token": csrf(client)})


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="essay_plugin_test_")
    cfg_path = os.path.join(tmp, "test.ini")
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(f"""[storage]
data_dir = {os.path.join(tmp, 'data')}
[security]
secret_key = test-secret
sso_secret = test-sso-secret
[server]
port = 8124
[plugin]
enabled = 1
""")

    from app import create_app

    app = create_app(cfg_path)
    app.config["TESTING"] = True
    teacher = app.test_client()

    print("\n[1] 教师登录")
    teacher.get("/teacher/login")
    r = teacher.post("/teacher/login",
                     data={"_csrf": csrf(teacher), "username": "admin", "password": "123456"})
    check("教师登录成功", r.status_code in (200, 302), r.status_code)
    teacher.post("/change-password",
                 data={"_csrf": csrf(teacher), "new_password": "Teach@2026",
                       "confirm_password": "Teach@2026"})
    # 建两个学生（插件要读学生名单）
    for sid, name, cls in [("2023001", "张三", "高一(1)班"), ("2023002", "李四", "高一(1)班")]:
        teacher.post("/api/students",
                     json={"id": sid, "name": name, "class_name": cls},
                     headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})

    print("\n[2] 插件管理页")
    r = teacher.get("/teacher/plugins")
    check("插件管理页 200", r.status_code == 200, r.status_code)
    check("侧边栏出现「插件」入口", "插件" in r.get_data(as_text=True))

    print("\n[3] 安装插件（上传 zip，无需重启）")
    sample = Path(BASE) / "plugins_samples" / "demo_plugin"
    zdata = make_zip(sample, "1.0.0")
    r = upload(teacher, zdata)
    j = r.get_json() or {}
    check("安装接口 200", r.status_code == 200, r.get_data(as_text=True)[:300])
    check("安装返回 manifest", j.get("manifest", {}).get("id") == "demo_plugin", j)

    from app.plugins import get_registry

    registry = get_registry()
    check("注册表已登记插件", "demo_plugin" in registry.ids(), registry.ids())

    print("\n[4] 插件页可直接访问（未重启）")
    r = teacher.get("/plug/demo_plugin/panel")
    check("插件教师面板 200", r.status_code == 200, r.status_code)
    check("插件页拿到学生数据", "学情速览" in r.get_data(as_text=True))

    print("\n[5] 插件静态资源同源可用")
    r = teacher.get("/plug/demo_plugin/static/none.js")
    check("不存在的静态资源 404（路由通）", r.status_code == 404, r.status_code)

    print("\n[6] 学生登录 + 片段注入（不用 iframe）")
    student = app.test_client()
    student.get("/login")
    r = student.post("/login", data={"_csrf": csrf(student), "sid": "2023001", "password": "123456"})
    check("学生登录成功", r.status_code in (200, 302), r.status_code)
    student.post("/change-password",
                 data={"_csrf": csrf(student), "new_password": "stu12345",
                       "confirm_password": "stu12345"})
    r = student.get("/?tab=plug_demo_plugin_main")
    html = r.get_data(as_text=True)
    check("学生端插件 tab 200", r.status_code == 200, r.status_code)
    check("插件片段已内联到主页面", "我的学情" in html, html[:200])
    check("片段里没有 iframe", "<iframe" not in html)
    check("页面 URL 仍是主站（无跳转）", r.request.path == "/")

    print("\n[7] 插件自己的数据库独立于主库")
    handle = registry.get("demo_plugin")
    rows = handle.ctx.db().execute("SELECT COUNT(*) AS c FROM visit").fetchone()["c"]
    check("插件库已记录访问", rows >= 1, rows)
    from app.db import query

    with app.app_context():
        tables = {r["name"] for r in query("SELECT name FROM sqlite_master WHERE type='table'")}
    check("主库没有插件业务表", "visit" not in tables, sorted(tables))

    print("\n[8] 管控开关：关掉后学生端入口消失")
    r = teacher.put("/api/plugins/controls",
                    json={"pid": "demo_plugin", "key": "enabled", "value": False},
                    headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    check("写管控值 200", r.status_code == 200, r.get_data(as_text=True)[:200])
    r = student.get("/?tab=plug_demo_plugin_main")
    html = r.get_data(as_text=True)
    check("管控关闭后插件 tab 消失", "我的学情" not in html)
    check("管控关闭后回落到总览页", "总览" in html)

    r = teacher.put("/api/plugins/controls",
                    json={"pid": "demo_plugin", "key": "enabled", "value": True},
                    headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    r = student.get("/?tab=plug_demo_plugin_main")
    check("管控开启后入口恢复", "我的学情" in r.get_data(as_text=True))

    print("\n[9] 插件管控项在「功能管控」页可见")
    r = teacher.get("/teacher/controls")
    check("管控页 200", r.status_code == 200, r.status_code)
    check("管控页含插件管控卡片", "插件管控" in r.get_data(as_text=True))

    print("\n[10] 插件间 API 调用")
    r = teacher.get("/plug/demo_plugin/api/summary")
    check("插件自有接口 200", r.status_code == 200, r.status_code)
    j = r.get_json() or {}
    check("插件接口返回学生数", j.get("count", 0) > 0, j)
    summary = registry.call("demo_plugin", "summarize")
    check("注册表直接调用插件 API", summary.get("count", 0) > 0, summary)
    try:
        registry.call("demo_plugin", "not_exist")
        check("调用未暴露 API 被拒", False, "居然成功了")
    except Exception as exc:
        check("调用未暴露 API 被拒", True, str(exc))

    print("\n[11] 权限门：未声明的权限被拒")
    handle = registry.get("demo_plugin")
    try:
        handle.ctx.platform.settings.set("grades_show", False)
        check("越权调用被拒", False, "居然成功了")
    except Exception as exc:
        check("越权调用被拒", "settings.write" in str(exc) or "权限" in str(exc), str(exc))

    print("\n[12] 热升级（不重启服务）")
    zdata2 = make_zip(sample, "1.1.0")
    r = upload(teacher, zdata2)
    j = r.get_json() or {}
    check("升级成功", r.status_code == 200 and j.get("version") == "1.1.0", j)
    check("注册表已是新版本", registry.get("demo_plugin").version == "1.1.0")
    check("升级后插件页仍可访问", teacher.get("/plug/demo_plugin/panel").status_code == 200)
    # 回归：热升级曾把 expose_api 注册到「即将被替换的旧 handle」上，导致 API 全丢
    check("升级后插件暴露的 API 仍在", "summarize" in registry.get("demo_plugin").apis,
          sorted(registry.get("demo_plugin").apis.keys()))

    print("\n[12b] 第二个示例插件（错题本）：双向数据流 / 跨插件调用 / 三种管控项")
    wb = Path(BASE) / "plugins_samples" / "wrongbook"
    r = upload(teacher, make_zip(wb, "1.0.0"), "wrongbook.zip")
    j = r.get_json() or {}
    check("错题本安装成功", r.status_code == 200 and j.get("manifest", {}).get("id") == "wrongbook", j)
    check("错题本已登记", "wrongbook" in registry.ids(), registry.ids())

    # --- 学生端片段注入 ---
    r = student.get("/?tab=plug_wrongbook_mine")
    html = r.get_data(as_text=True)
    check("错题本学生端 tab 200", r.status_code == 200, r.status_code)
    check("错题本片段已内联", "我的错题" in html, html[:200])
    check("错题本片段无 iframe", "<iframe" not in html)
    check("错题本脚本同源", "/plug/wrongbook/static/wrongbook.js" in html)
    check("错题本样式同源", "/plug/wrongbook/static/wrongbook.css" in html)
    check("提示文案来自 text 管控项", "把错题整理下来" in html)

    # --- 双向数据流：学生写入 → 教师端聚合 ---
    r = student.post("/plug/wrongbook/api/items",
                     json={"subject": "数学", "knowledge": "函数单调性",
                           "reason": "导数符号判断错了", "level": 2},
                     headers={"X-CSRF-Token": csrf(student), "Content-Type": "application/json"})
    check("学生新增错题 200", r.status_code == 200, r.get_data(as_text=True)[:200])
    r = teacher.get("/plug/wrongbook/dashboard")
    html = r.get_data(as_text=True)
    check("教师端能聚合到学生写入的错题", "函数单调性" in html, html[:200])
    check("知识点分布已统计", "知识点分布" in html)

    # --- 标记已掌握 ---
    r = student.get("/plug/wrongbook/api/items")
    items = (r.get_json() or {}).get("items", [])
    check("学生能查到自己的错题", len(items) >= 1, items)
    if items:
        r = student.post("/plug/wrongbook/api/items/%d/mastered" % items[0]["id"],
                         headers={"X-CSRF-Token": csrf(student)})
        check("标记已掌握 200", r.status_code == 200 and (r.get_json() or {}).get("mastered") == 1,
              r.get_data(as_text=True)[:200])

    # --- 角色隔离（宿主代理层按 manifest 强制） ---
    r = student.get("/plug/wrongbook/dashboard")
    check("学生访问教师面板被拒 403", r.status_code == 403, r.status_code)
    r = teacher.get("/plug/wrongbook/mine")
    check("教师访问学生视图被拒 403", r.status_code == 403, r.status_code)

    # --- 跨插件调用（错题本 → 学情速览） ---
    r = teacher.get("/plug/wrongbook/dashboard")
    html = r.get_data(as_text=True)
    check("跨插件调用成功", "成功：" in html, html[-600:])
    stats = registry.call("wrongbook", "knowledge_stats")
    check("错题本暴露的 API 可被调用", isinstance(stats, list) and len(stats) >= 1, stats)
    mine = registry.call("wrongbook", "list_items", student_id="2023001")
    check("按学号查错题 API 生效", len(mine) >= 1, mine)

    # --- 三种管控项类型 ---
    for key, value in (("enabled", True), ("daily_limit", 20), ("tip", "测试提示文案")):
        r = teacher.put("/api/plugins/controls",
                        json={"pid": "wrongbook", "key": key, "value": value},
                        headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
        check("管控项 %s 写入 200" % key, r.status_code == 200, r.get_data(as_text=True)[:150])
    r = student.get("/?tab=plug_wrongbook_mine")
    check("text 管控项即时生效", "测试提示文案" in r.get_data(as_text=True))

    # --- int 管控项真的拦得住 ---
    teacher.put("/api/plugins/controls",
                json={"pid": "wrongbook", "key": "daily_limit", "value": 1},
                headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    r = student.post("/plug/wrongbook/api/items",
                     json={"subject": "物理", "knowledge": "牛顿第二定律"},
                     headers={"X-CSRF-Token": csrf(student), "Content-Type": "application/json"})
    check("超出每日上限被拦截 429", r.status_code == 429, r.status_code)
    teacher.put("/api/plugins/controls",
                json={"pid": "wrongbook", "key": "daily_limit", "value": 20},
                headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})

    # --- CSV 导出 ---
    r = teacher.get("/plug/wrongbook/export.csv")
    check("CSV 导出 200", r.status_code == 200, r.status_code)
    check("CSV 含中文表头", "知识点" in r.get_data(as_text=True))

    # --- 错题本热升级后 API 不能丢 ---
    r = upload(teacher, make_zip(wb, "1.1.0"), "wrongbook.zip")
    check("错题本热升级成功", r.status_code == 200, r.get_data(as_text=True)[:200])
    apis = sorted(registry.get("wrongbook").apis.keys())
    check("错题本升级后暴露的 API 仍在", set(apis) >= {"list_items", "knowledge_stats"}, apis)

    print("\n[13] 停用 / 启用")
    r = teacher.post("/api/plugins/demo_plugin/disable", headers={"X-CSRF-Token": csrf(teacher)})
    check("停用 200", r.status_code == 200, r.get_data(as_text=True)[:200])
    check("停用后插件路由 404", teacher.get("/plug/demo_plugin/panel").status_code == 404)
    check("停用后注册表无此插件", "demo_plugin" not in registry.ids())
    r = teacher.post("/api/plugins/demo_plugin/enable", headers={"X-CSRF-Token": csrf(teacher)})
    check("启用 200", r.status_code == 200, r.get_data(as_text=True)[:200])
    check("启用后立即可访问", teacher.get("/plug/demo_plugin/panel").status_code == 200)

    print("\n[14] 回滚到旧版本")
    r = teacher.post("/api/plugins/demo_plugin/rollback", json={"version": "1.0.0"},
                     headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    check("回滚 200", r.status_code == 200, r.get_data(as_text=True)[:200])
    check("版本已回到 1.0.0", registry.get("demo_plugin").version == "1.0.0")

    print("\n[15] 卸载")
    r = teacher.post("/api/plugins/demo_plugin/uninstall", json={"purge_data": False},
                     headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    check("卸载 200", r.status_code == 200, r.get_data(as_text=True)[:200])
    check("卸载后路由 404", teacher.get("/plug/demo_plugin/panel").status_code == 404)
    r = teacher.post("/api/plugins/wrongbook/uninstall", json={"purge_data": False},
                     headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    check("错题本卸载 200", r.status_code == 200, r.get_data(as_text=True)[:200])
    check("错题本卸载后路由 404", teacher.get("/plug/wrongbook/dashboard").status_code == 404)
    r = teacher.get("/api/plugins")
    check("插件清单已为空", len((r.get_json() or {}).get("plugins", [])) == 0, r.get_data(as_text=True))

    print("\n[15b] 插件推送消息（notify.push）")
    nd = Path(BASE) / "plugins_samples" / "notify_demo"
    r = upload(teacher, make_zip(nd, "1.0.0"), "notify_demo.zip")
    j = r.get_json() or {}
    check("通知推送插件安装成功",
          r.status_code == 200 and j.get("manifest", {}).get("id") == "notify_demo", j)
    check("插件声明了 notify.push 权限",
          "notify.push" in (j.get("manifest", {}).get("permissions") or []),
          j.get("manifest", {}).get("permissions"))

    # 教师端推送台可访问
    r = teacher.get("/plug/notify_demo/console")
    check("推送台 200", r.status_code == 200, r.status_code)
    check("推送台含表单", "推送给学生" in r.get_data(as_text=True), r.get_data(as_text=True)[:200])

    # 推送给某个班
    r = teacher.post("/plug/notify_demo/api/push",
                     json={"title": "插件推送测试", "body": "这是插件推的消息正文",
                           "scope": "class", "class_name": "高一(1)班", "level": "warn"},
                     headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    j = r.get_json() or {}
    check("插件推送成功", r.status_code == 200 and j.get("ok") is True, r.get_data(as_text=True)[:300])
    check("推送覆盖全班 2 人", j.get("recipients") == 2, j)

    # 学生端未读计数增加
    r = student.get("/api/my/unread-count")
    j = r.get_json() or {}
    check("插件消息计入未读", j.get("plugin", 0) >= 1, j)
    check("未读总数含插件消息",
          j.get("count") == j.get("file", 0) + j.get("grade", 0) + j.get("plugin", 0), j)

    # 学生端消息中心出现该消息
    r = student.get("/?tab=messages")
    html = r.get_data(as_text=True)
    check("消息中心显示插件消息", "插件推送测试" in html, html[:0])
    check("消息中心含插件消息分区", "插件消息" in html, html[:0])

    # 学生端首页提示行
    r = student.get("/")
    html = r.get_data(as_text=True)
    check("首页提示行改为新消息未读", "条新消息未读" in html, html[:0])

    # 标记已读
    r = student.get("/api/my/messages")
    j = r.get_json() or {}
    plugin_sec = next((s for s in j["sections"] if s["key"] == "plugin"), None)
    entries = (plugin_sec or {}).get("entries", [])
    check("消息中心有插件条目", len(entries) >= 1, entries)
    if entries:
        mid = entries[0]["id"]
        r = student.post(f"/api/my/messages/{mid}/read",
                         headers={"X-CSRF-Token": csrf(student), "X-Requested-With": "fetch"})
        check("学生可标记已读", r.status_code == 200 and (r.get_json() or {}).get("read") is True,
              r.get_data(as_text=True)[:200])

    # 教师端能看到推送记录
    r = teacher.get("/api/plugins/messages")
    rows = (r.get_json() or {}).get("messages", [])
    check("教师端有推送记录", any(m["title"] == "插件推送测试" for m in rows), rows)
    if rows:
        rec = next(m for m in rows if m["title"] == "插件推送测试")
        check("推送记录含收件人数", rec.get("recipients") == 2, rec)
        check("推送记录含未读数", rec.get("unread") is not None, rec)

    # 跨插件调用推送 API
    summary = registry.call("notify_demo", "sent_summary")
    check("插件暴露的推送统计 API 可调用", summary.get("batches", 0) >= 1, summary)
    digest = registry.call("notify_demo", "push_digest", student_id="2023001")
    check("插件 API 能推送给单个学生",
          digest.get("ok") is True and digest.get("recipients") == 1, digest)

    # 权限门：未声明 notify.push 的插件不能推消息
    handle = registry.get("notify_demo")
    check("通知推送插件已启用", handle is not None)

    # 角色隔离：学生不能访问教师推送台
    r = student.get("/plug/notify_demo/console")
    check("学生访问推送台被拒 403", r.status_code == 403, r.status_code)

    # 越权推送（插件没声明权限时被拒）
    bad_push = io.BytesIO()
    with zipfile.ZipFile(bad_push, "w") as zf:
        zf.writestr("manifest.json", json.dumps({
            "id": "nopush_plugin", "name": "无推送权限", "version": "1.0.0",
            "entry": "plugin:create_app", "permissions": ["students.read"]}))
        zf.writestr("plugin.py", (
            "from flask import Flask\n"
            "def create_app(ctx):\n"
            "    app = Flask(__name__)\n"
            "    @app.get('/go')\n"
            "    def go():\n"
            "        try:\n"
            "            ctx.notify.push('x', students=['2023001'])\n"
            "            return 'ok'\n"
            "        except Exception as exc:\n"
            "            return 'ERR:%s' % exc\n"
            "    return app\n"))
    r = upload(teacher, bad_push.getvalue(), "nopush.zip")
    check("无推送权限的插件可安装", r.status_code == 200, r.get_data(as_text=True)[:200])
    r = teacher.get("/plug/nopush_plugin/go")
    body = r.get_data(as_text=True)
    check("未声明 notify.push 时推送被拒", "ERR:" in body and "notify.push" in body, body[:300])
    teacher.post("/api/plugins/nopush_plugin/uninstall", json={"purge_data": False},
                 headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})

    print("\n[15c] 插件取用 AI 凭据并自行与服务商交互（ai.use）")
    # 起一个假 AI 服务端，模拟 OpenAI 兼容的 /chat/completions
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    seen = {"auth": "", "body": None, "hits": 0}

    class FakeAI(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8", "replace")
            seen["auth"] = self.headers.get("Authorization") or ""
            seen["body"] = raw
            seen["hits"] += 1
            payload = {"model": "fake", "choices": [
                {"message": {"role": "assistant",
                             "content": "[假 AI] 这是自动生成的学情点评。"}}]}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), FakeAI)
    ai_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    # 教师端配置 AI（指向假服务）
    r = teacher.put("/api/ai/config",
                    json={"api_base": f"http://127.0.0.1:{ai_port}/v1",
                          "api_key": "sk-plugin-test-key", "model": "fake-model",
                          "timeout": 20, "enabled": True},
                    headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    check("AI 配置保存成功", r.status_code == 200, r.get_data(as_text=True)[:200])
    check("配置 API 不回显明文 KEY",
          "sk-plugin-test-key" not in r.get_data(as_text=True), r.get_data(as_text=True)[:200])

    # 安装示例插件④
    ac = Path(BASE) / "plugins_samples" / "ai_comment"
    r = upload(teacher, make_zip(ac, "1.0.0"), "ai_comment.zip")
    j = r.get_json() or {}
    check("AI 学情点评插件安装成功",
          r.status_code == 200 and j.get("manifest", {}).get("id") == "ai_comment", j)
    check("插件声明了 ai.use 权限",
          "ai.use" in (j.get("manifest", {}).get("permissions") or []),
          j.get("manifest", {}).get("permissions"))

    # 插件拿到地址与 KEY，自己发请求
    r = teacher.post("/plug/ai_comment/api/generate",
                     json={"student_id": "2023001", "extra": "数学需加强"},
                     headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    j = r.get_json() or {}
    check("插件生成点评成功", r.status_code == 200 and j.get("ok") is True,
          r.get_data(as_text=True)[:300])
    check("插件拿到了 AI 返回的文本", "假 AI" in str(j.get("text", "")), j)
    check("插件自己发出了请求", seen["hits"] >= 1, seen)
    check("插件用平台 KEY 鉴权", seen["auth"] == "Bearer sk-plugin-test-key", seen["auth"])
    check("插件发出的请求带上了学情素材",
          "2023001" in (seen["body"] or ""), (seen["body"] or "")[:200])

    # 点评推送到学生（走平台消息中心）
    r = student.get("/api/my/unread-count")
    j = r.get_json() or {}
    check("AI 点评计入学生未读", j.get("plugin", 0) >= 1, j)

    # 插件自己的库里才有业务数据
    pdb = Path(tmp) / "data" / "plugins" / "ai_comment" / "data" / "plugin.db"
    check("插件业务库已建立", pdb.exists(), str(pdb))
    if pdb.exists():
        import sqlite3
        conn = sqlite3.connect(str(pdb))
        rows = conn.execute("SELECT COUNT(*) FROM comment").fetchone()[0]
        conn.close()
        check("点评存在插件自己的库里", rows >= 1, rows)

    # 插件对外 API
    st = registry.call("ai_comment", "ai_status")
    check("插件 API 返回 AI 就绪状态",
          st.get("ready") is True and "api_key" not in st, st)
    lst = registry.call("ai_comment", "list_comments", student_id="2023001")
    check("插件 API 可查点评", len(lst) >= 1, lst)

    # 取用凭据写审计
    r = teacher.get("/api/audit-logs")
    rows = (r.get_json() or {}).get("items", [])
    check("取用 AI 凭据写审计",
          any("ai_config_read" in str(x.get("action", "")) for x in rows),
          [x.get("action") for x in rows[-6:]] if rows else r.get_data(as_text=True)[:200])

    # 权限门：未声明 ai.use 的插件取不到凭据
    noai = io.BytesIO()
    with zipfile.ZipFile(noai, "w") as zf:
        zf.writestr("manifest.json", json.dumps({
            "id": "noai_plugin", "name": "无 AI 权限", "version": "1.0.0",
            "entry": "plugin:create_app", "permissions": ["students.read"]}))
        zf.writestr("plugin.py", (
            "from flask import Flask\n"
            "def create_app(ctx):\n"
            "    app = Flask(__name__)\n"
            "    @app.get('/go')\n"
            "    def go():\n"
            "        try:\n"
            "            cfg = ctx.ai.config()\n"
            "            return 'GOT:%s' % cfg.get('api_key')\n"
            "        except Exception as exc:\n"
            "            return 'ERR:%s' % exc\n"
            "    return app\n"))
    r = upload(teacher, noai.getvalue(), "noai.zip")
    check("无 AI 权限的插件可安装", r.status_code == 200, r.get_data(as_text=True)[:200])
    r = teacher.get("/plug/noai_plugin/go")
    body = r.get_data(as_text=True)
    check("未声明 ai.use 时取不到凭据",
          "ERR:" in body and "ai.use" in body and "sk-plugin-test-key" not in body, body[:300])
    teacher.post("/api/plugins/noai_plugin/uninstall", json={"purge_data": False},
                 headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})

    # 总开关关闭后插件取不到凭据
    r = teacher.put("/api/ai/config",
                    json={"api_base": f"http://127.0.0.1:{ai_port}/v1", "enabled": False},
                    headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
    check("可关闭 AI 总开关", r.status_code == 200, r.get_data(as_text=True)[:200])
    r = teacher.get("/plug/ai_comment/console")
    check("关闭后插件页显示未就绪", "未就绪" in r.get_data(as_text=True),
          r.get_data(as_text=True)[:200])

    httpd.shutdown()

    print("\n[16] 异常插件不影响主站")
    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("manifest.json", json.dumps({
            "id": "bad_plugin", "name": "坏插件", "version": "1.0.0", "entry": "plugin:create_app"}))
        zf.writestr("plugin.py", "def create_app(ctx):\n    raise RuntimeError('故意炸')\n")
    r = upload(teacher, bad.getvalue(), "bad.zip")
    check("坏插件安装被拒", r.status_code == 400, r.get_data(as_text=True)[:200])
    check("主站仍正常", teacher.get("/teacher/").status_code == 200)

    print("\n[17] 缺 manifest 的包被拒")
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("readme.txt", "hello")
    r = upload(teacher, empty.getvalue(), "empty.zip")
    check("无 manifest 被拒", r.status_code == 400, r.get_data(as_text=True)[:200])

    print("\n[18] 教师端插件页面并入左侧导航")
    # 各插件的教师端页面以前是彼此独立的整页，老师要自己记入口在哪。
    # 现在统一挂进教师端左侧导航的「插件面板」分组。
    sample = Path(BASE) / "plugins_samples" / "demo_plugin"
    r = upload(teacher, make_zip(sample, "1.0.0"), "demo_nav.zip")
    check("安装带教师视图的插件", r.status_code == 200, r.get_data(as_text=True)[:200])

    html = teacher.get("/teacher/").get_data(as_text=True)
    check("教师端导航出现「插件面板」分组", "插件面板" in html)
    check("导航里有插件入口链接", "/teacher/plug/demo_plugin/main" in html)
    html = teacher.get("/teacher/plugins").get_data(as_text=True)
    check("插件管理页也带入口（所有教师页都有）", "/teacher/plug/demo_plugin/main" in html)

    r = teacher.get("/teacher/plug/demo_plugin/main")
    html = r.get_data(as_text=True)
    check("教师端插件视图 200", r.status_code == 200, r.status_code)
    check("插件整页由 iframe 承载", "<iframe" in html and "/plug/demo_plugin/panel" in html)
    check("教师端框架仍在（左侧导航保留）", 'class="t-nav"' in html)
    check("当前插件入口高亮", "t-nav-plug active" in html)
    check("面包屑标明来源插件", "学情速览" in html)

    html = teacher.get("/teacher/plugins").get_data(as_text=True)
    check("插件管理页「打开面板」带视图 key", 'data-tkeys="main"' in html)

    # 学生不该能进教师端的插件页面
    r = student.get("/teacher/plug/demo_plugin/main")
    check("学生访问教师端插件视图被拦", r.status_code in (302, 401, 403), r.status_code)

    # 停用后入口消失，启用后恢复
    teacher.post("/api/plugins/demo_plugin/disable", headers={"X-CSRF-Token": csrf(teacher)})
    html = teacher.get("/teacher/").get_data(as_text=True)
    check("停用后导航入口消失", "/teacher/plug/demo_plugin/main" not in html)
    check("停用后直接访问 404", teacher.get("/teacher/plug/demo_plugin/main").status_code == 404)
    teacher.post("/api/plugins/demo_plugin/enable", headers={"X-CSRF-Token": csrf(teacher)})
    html = teacher.get("/teacher/").get_data(as_text=True)
    check("启用后入口恢复", "/teacher/plug/demo_plugin/main" in html)

    # inline 模式：插件返回片段，直接内联到教师端框架里（不用 iframe）
    inline_pkg = io.BytesIO()
    with zipfile.ZipFile(inline_pkg, "w") as zf:
        zf.writestr("manifest.json", json.dumps({
            "id": "inline_plugin", "name": "片段插件", "version": "1.0.0",
            "entry": "plugin:create_app",
            "teacher_views": [{"key": "panel", "title": "片段面板", "path": "/panel",
                               "mode": "inline", "order": 5}],
        }, ensure_ascii=False))
        zf.writestr("plugin.py",
                    "from flask import Flask\n"
                    "def create_app(ctx):\n"
                    "    app = Flask(__name__)\n"
                    "    @app.get('/panel')\n"
                    "    def panel():\n"
                    "        return '<div class=\"inline-frag\">片段内容 OK</div>'\n"
                    "    return app\n")
    r = upload(teacher, inline_pkg.getvalue(), "inline.zip")
    check("安装 inline 视图插件", r.status_code == 200, r.get_data(as_text=True)[:200])
    html = teacher.get("/teacher/").get_data(as_text=True)
    check("inline 插件也进导航", "/teacher/plug/inline_plugin/panel" in html)
    r = teacher.get("/teacher/plug/inline_plugin/panel")
    html = r.get_data(as_text=True)
    check("inline 插件视图 200", r.status_code == 200, r.status_code)
    check("inline 片段已内联（无 iframe）", "<iframe" not in html)
    check("片段内容出现在教师端页面", "片段内容 OK" in html)
    check("教师端导航仍在（inline 也保留框架）", 'class="t-nav"' in html)

    teacher.post("/api/plugins/inline_plugin/uninstall", json={"purge_data": False},
                 headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})

    print("\n" + "=" * 56)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for name, detail in FAIL:
            print(f"  ✗ {name}  {detail}")
        return 1
    print("插件系统自检全部通过 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
