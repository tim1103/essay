"""截图：消息中心（插件推送消息 + 新文件 + 新成绩聚合）。

用法：python3 scripts/message_shots.py [输出目录]

前置：服务已启动，且已安装示例插件③「通知推送」notify_demo。
      脚本会自行安装插件并推送若干条消息（幂等，可重复运行）。
"""
from __future__ import annotations

import os
import re
import sys

import requests
from playwright.sync_api import sync_playwright

BASE = os.environ.get("ESSAY_BASE", "http://127.0.0.1:8760")
OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/shots"
ZIP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "notify_demo.zip")

CSRF_RE = re.compile(r'id="t-data">\{"csrf": "([^"]+)"')


def csrf_of(html: str) -> str:
    m = CSRF_RE.search(html)
    if m:
        return m.group(1)
    m = re.search(r'name="_csrf" value="([^"]+)"', html)
    if m:
        return m.group(1)
    raise SystemExit("取不到 csrf token")


def reset_student_messages(sid: str = "2023001") -> None:
    """把演示学生的消息清干净，保证每次截图内容一致。

    * messages 表 —— 清掉历次推送的插件消息（避免重复条目堆积）
    * item_reads —— 清掉「一键已读」留下的确认记录（恢复"新文件未读"）

    仅影响演示数据，不改动任何业务逻辑。
    """
    import configparser
    import sqlite3

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = configparser.ConfigParser()
    cfg.read(os.path.join(root, "config.ini"), encoding="utf-8")
    data_dir = cfg.get("storage", "data_dir", fallback="./data")
    if not os.path.isabs(data_dir):
        data_dir = os.path.join(root, data_dir)
    db_path = os.path.join(data_dir, "db", "platform.sqlite3")
    if not os.path.exists(db_path):
        print("· 跳过清理（未找到演示库）")
        return
    conn = sqlite3.connect(db_path)
    try:
        # 演示环境：清掉历轮推送的全部投递记录（教师端推送台账才不会堆积）
        n1 = conn.execute("DELETE FROM messages").rowcount
        n2 = conn.execute("DELETE FROM item_reads WHERE student_id=?", (sid,)).rowcount
        conn.commit()
        print(f"· 清理演示数据：投递记录 {n1} 条，确认记录 {n2} 条")
    finally:
        conn.close()

    # 插件自己的台账也清一下（推送台截图更干净）
    plug_db = os.path.join(data_dir, "plugins", "notify_demo", "data", "plugin.db")
    if os.path.exists(plug_db):
        pc = sqlite3.connect(plug_db)
        try:
            pc.execute("DELETE FROM push_log")
            pc.commit()
            print("· 清理插件台账 push_log")
        finally:
            pc.close()


def seed_messages() -> None:
    """安装 notify_demo 并推送几条消息，让截图里有真实数据。"""
    s = requests.Session()
    r = s.get(BASE + "/teacher/login")
    s.post(BASE + "/teacher/login",
           data={"username": "admin", "password": "123456",
                 "_csrf": csrf_of(r.text)}, allow_redirects=True)
    tok = csrf_of(s.get(BASE + "/teacher/plugins").text)

    with open(ZIP, "rb") as f:
        r = s.post(BASE + "/api/plugins/install",
                   files={"file": ("notify_demo.zip", f, "application/zip")},
                   headers={"X-CSRF-Token": tok})
    print("· 安装 notify_demo:", r.status_code)

    # 先把该学生历史消息清空，保证每次截图都是同一状态
    st = requests.Session()
    r = st.get(BASE + "/login")
    st.post(BASE + "/login", data={"sid": "2023001", "password": "123456",
                                   "_csrf": csrf_of(r.text)}, allow_redirects=True)
    reset_student_messages()

    payload = [
        {"title": "期末统考安排通知",
         "body": "本周五下午 14:00 举行期末统考，请携带准考证、提前 20 分钟入场。",
         "scope": "all", "level": "urgent", "link": "/plug/notify_demo/inbox"},
        {"title": "本周数学作业已发布",
         "body": "第三章「函数及其表示」课后练习共 12 题，请在周五前完成并拍照上传。",
         "scope": "class", "class_name": "高一(1)班", "level": "warn", "link": "/"},
    ]
    for m in payload:
        r = s.post(BASE + "/plug/notify_demo/api/push", json=m,
                   headers={"X-CSRF-Token": tok})
        print("· 推送:", r.json().get("target"), "→", r.json().get("recipients"), "人")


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
    seed_messages()
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        t_ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                                    device_scale_factor=2)
        s_ctx = browser.new_context(viewport={"width": 960, "height": 543},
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

        page.goto(BASE + "/plug/notify_demo/console", wait_until="networkidle")
        page.wait_for_timeout(600)
        page.screenshot(path=f"{OUT}/10-教师端-通知推送台.png", full_page=True)
        print("✓ 10 教师端-通知推送台")

        page.goto(BASE + "/teacher/plugins", wait_until="networkidle")
        page.wait_for_timeout(1200)
        page.screenshot(path=f"{OUT}/11-教师端-插件管理-含推送记录.png", full_page=True)
        print("✓ 11 教师端-插件管理-含推送记录")
        assert "通知推送" in page.content(), "插件管理页未出现 notify_demo"

        # ============ 学生端 ============
        student_login(student)
        student.wait_for_timeout(500)
        student.screenshot(path=f"{OUT}/12-学生端-侧栏新消息未读提示.png")
        print("✓ 12 学生端-侧栏新消息未读提示")
        body = student.content()
        assert "条新消息未读" in body, "侧栏未出现「N 条新消息未读」提示"

        student.goto(BASE + "/?tab=messages", wait_until="networkidle")
        student.wait_for_timeout(900)
        # 视口调高一点，让三个分区（含空状态）都落在同一屏里
        student.set_viewport_size({"width": 960, "height": 1400})
        student.wait_for_timeout(400)
        student.screenshot(path=f"{OUT}/13-学生端-消息中心-三分区.png", full_page=True)
        print("✓ 13 学生端-消息中心")
        body = student.content()
        for label in ("插件消息", "新文件", "新成绩"):
            assert label in body, f"消息中心缺少分区：{label}"

        # 点「全部标为已读」→ 未读数归零
        student.click("#msg-readall")
        student.wait_for_timeout(1600)
        student.screenshot(path=f"{OUT}/14-学生端-消息中心-一键已读后.png", full_page=True)
        print("✓ 14 学生端-消息中心-一键已读后")
        assert "条新消息未读" not in student.content(), "一键已读后侧栏仍有未读提示"

        # 插件自己的「我的通知」视角（片段注入）
        student.goto(BASE + "/?tab=plug_notify_demo_inbox", wait_until="networkidle")
        student.wait_for_timeout(800)
        student.screenshot(path=f"{OUT}/15-学生端-插件我的通知-片段注入.png")
        print("✓ 15 学生端-插件我的通知")
        assert "<iframe" not in student.content(), "学生端插件视图出现了 iframe！"

        browser.close()

    if errors:
        print("\n浏览器控制台报错：")
        for e in errors[:20]:
            print("  ", e)
    print(f"\n截图已保存到 {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
