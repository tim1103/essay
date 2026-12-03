"""截图：AI 服务（配置页 / 插件点评台 / 学生端收到 AI 点评）。

用法：python3 scripts/ai_shots.py [输出目录]

前置：服务已启动。脚本会自行：
  1. 起一个假 AI 服务端（本地，不调真实服务商）；
  2. 安装示例插件④「AI 学情点评」ai_comment；
  3. 把平台的 AI 地址指向假服务端并写入演示 KEY；
  4. 生成一条点评（插件自己发请求），推送给学生；
  5. 截图：教师端配置页 / 点评台 / 学生端消息中心与点评视图。

演示数据会被清理，重复运行结果一致。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
from playwright.sync_api import sync_playwright

BASE = os.environ.get("ESSAY_BASE", "http://127.0.0.1:8760")
OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/shots"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZIP = os.path.join(ROOT, "ai_comment.zip")

CSRF_RE = re.compile(r'id="t-data">\{"csrf": "([^"]+)"')
DEMO_KEY = "sk-demo-key-for-screenshot"


def csrf_of(html: str) -> str:
    m = CSRF_RE.search(html)
    if m:
        return m.group(1)
    m = re.search(r'name="_csrf" value="([^"]+)"', html)
    if m:
        return m.group(1)
    raise SystemExit("取不到 csrf token")


# ---------------- 假 AI 服务端 ----------------

class FakeAI(BaseHTTPRequestHandler):
    """模拟 OpenAI 兼容的 /chat/completions。"""

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}
        prompt = ""
        msgs = body.get("messages") or []
        if msgs:
            prompt = str(msgs[-1].get("content") or "")

        if "数学需加强" in prompt:
            text = ("这两周函数部分明显吃力：作业 12 题里有 7 题没思路，"
                    "期中同类题也丢了 18 分。建议先把一次函数的图像与性质过一遍，"
                    "再练两道复合函数求解析式，明天午休我给你讲一遍。")
        else:
            text = ("最近资料都按时看了，作业完成质量也稳，函数专题还差一点火候。"
                    "建议把错题本里那 3 道复合函数重做一遍，期中之前补上。")

        payload = {"model": body.get("model") or "gpt-4o-mini", "choices": [
            {"message": {"role": "assistant", "content": text}}]}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def start_fake_ai():
    httpd = HTTPServer(("127.0.0.1", 0), FakeAI)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


# ---------------- 演示数据准备 ----------------

def reset_demo_data() -> None:
    """清掉历轮演示留下的点评与投递记录，保证每次截图内容一致。"""
    import configparser
    import sqlite3

    cfg = configparser.ConfigParser()
    cfg.read(os.path.join(ROOT, "config.ini"), encoding="utf-8")
    data_dir = cfg.get("storage", "data_dir", fallback="./data")
    if not os.path.isabs(data_dir):
        data_dir = os.path.join(ROOT, data_dir)
    db_path = os.path.join(data_dir, "db", "platform.sqlite3")
    if os.path.exists(db_path):
        conn = sqlite3.connect(db_path)
        try:
            n1 = conn.execute("DELETE FROM messages").rowcount
            n2 = conn.execute("DELETE FROM item_reads").rowcount
            conn.commit()
            print(f"· 清理演示数据：投递记录 {n1} 条，确认记录 {n2} 条")
        finally:
            conn.close()
    plug_db = os.path.join(data_dir, "plugins", "ai_comment", "data", "plugin.db")
    if os.path.exists(plug_db):
        pc = sqlite3.connect(plug_db)
        try:
            pc.execute("DELETE FROM comment")
            pc.commit()
            print("· 清理插件点评库")
        finally:
            pc.close()


def prepare(ai_base: str) -> None:
    """安装插件、配置 AI、生成一条点评。"""
    s = requests.Session()
    r = s.get(BASE + "/teacher/login")
    s.post(BASE + "/teacher/login",
           data={"username": "admin", "password": "123456",
                 "_csrf": csrf_of(r.text)}, allow_redirects=True)
    tok = csrf_of(s.get(BASE + "/teacher/plugins").text)

    if os.path.exists(ZIP):
        with open(ZIP, "rb") as f:
            r = s.post(BASE + "/api/plugins/install",
                       files={"file": ("ai_comment.zip", f, "application/zip")},
                       headers={"X-CSRF-Token": tok})
        print("· 安装 ai_comment:", r.status_code)
    else:
        print("! 未找到 ai_comment.zip（先跑 package_plugin.py）")

    reset_demo_data()

    # 配置 AI（指向假服务端）
    tok = csrf_of(s.get(BASE + "/teacher/ai").text)
    r = s.put(BASE + "/api/ai/config",
              json={"api_base": ai_base, "api_key": DEMO_KEY,
                    "model": "gpt-4o-mini", "timeout": 30, "enabled": True},
              headers={"X-CSRF-Token": tok})
    print("· 配置 AI:", r.status_code, (r.json().get("config") or {}).get("api_base"))

    # 插件生成点评（自己发请求）
    tok = csrf_of(s.get(BASE + "/teacher/plugins").text)
    r = s.post(BASE + "/plug/ai_comment/api/generate",
               json={"student_id": "2023001", "extra": "数学需加强"},
               headers={"X-CSRF-Token": tok})
    j = r.json() or {}
    print("· 生成点评:", r.status_code, "推送", j.get("pushed"), "人")


def teacher_login(page):
    page.goto(BASE + "/teacher/login", wait_until="networkidle")
    page.fill('input[name="username"]', "admin")
    page.fill('input[name="password"]', "123456")
    page.click('button[type="submit"]')
    page.wait_for_load_state("networkidle")


def student_login(page):
    page.goto(BASE + "/login", wait_until="networkidle")
    page.fill('input[name="sid"]', "2023001")
    page.fill('input[name="password"]', "123456")
    page.click('button[type="submit"]')
    page.wait_for_load_state("networkidle")


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    httpd, port = start_fake_ai()
    ai_base = f"http://127.0.0.1:{port}/v1"
    print("· 假 AI 服务端:", ai_base)

    prepare(ai_base)

    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        t_ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                                    device_scale_factor=2)
        s_ctx = browser.new_context(viewport={"width": 960, "height": 700},
                                    device_scale_factor=2)

        page = t_ctx.new_page()
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}")
                if m.type == "error" else None)

        student = s_ctx.new_page()
        student.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        student.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}")
                   if m.type == "error" else None)

        # ============ 教师端 ============
        teacher_login(page)

        page.goto(BASE + "/teacher/ai", wait_until="networkidle")
        page.wait_for_timeout(600)
        page.screenshot(path=f"{OUT}/20-教师端-AI服务配置.png", full_page=True)
        print("✓ 20 教师端-AI服务配置")
        body = page.content()
        assert DEMO_KEY not in body, "AI 配置页回显了明文 KEY"

        page.goto(BASE + "/plug/ai_comment/console", wait_until="networkidle")
        page.wait_for_timeout(800)
        page.screenshot(path=f"{OUT}/21-教师端-AI点评台.png", full_page=True)
        print("✓ 21 教师端-AI点评台")

        page.goto(BASE + "/teacher/announcement", wait_until="networkidle")
        page.wait_for_timeout(600)
        page.screenshot(path=f"{OUT}/22-教师端-公告AI拟稿.png", full_page=True)
        print("✓ 22 教师端-公告AI拟稿")

        # ============ 学生端 ============
        student_login(student)
        student.wait_for_timeout(500)
        student.goto(BASE + "/?tab=messages", wait_until="networkidle")
        student.wait_for_timeout(900)
        student.screenshot(path=f"{OUT}/23-学生端-消息中心-收到AI点评.png", full_page=True)
        print("✓ 23 学生端-消息中心-收到AI点评")
        assert "AI 学情点评" in student.content(), "学生端消息中心没有 AI 点评"

        student.goto(BASE + "/?tab=plug_ai_comment_inbox", wait_until="networkidle")
        student.wait_for_timeout(900)
        student.screenshot(path=f"{OUT}/24-学生端-插件我的点评-片段注入.png", full_page=True)
        print("✓ 24 学生端-插件我的点评")

    httpd.shutdown()

    if errors:
        print("\n浏览器报错：")
        for e in errors:
            print("  " + e)
        return 1
    print("\n全部截图完成，无浏览器报错。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
