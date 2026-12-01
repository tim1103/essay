"""截图：插件管理页 / 插件管控页 / 学生端插件视图 / 插件教师面板。

用法：python3 scripts/plugin_shots.py [输出目录]
"""
from __future__ import annotations

import os
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ.get("ESSAY_BASE", "http://127.0.0.1:8760")
OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/shots"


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
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                                  device_scale_factor=2)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}")
                if m.type == "error" else None)

        # ---- 教师端：插件管理 ----
        teacher_login(page)
        page.goto(BASE + "/teacher/plugins", wait_until="networkidle")
        page.wait_for_timeout(600)
        page.screenshot(path=f"{OUT}/01-教师端-插件管理.png", full_page=True)
        print("✓ 01 教师端-插件管理")

        # ---- 教师端：功能管控（含插件管控卡片）----
        page.goto(BASE + "/teacher/controls", wait_until="networkidle")
        page.wait_for_timeout(800)
        page.screenshot(path=f"{OUT}/02-教师端-功能管控-含插件管控.png", full_page=True)
        print("✓ 02 教师端-功能管控")

        # ---- 教师端：插件自己的面板（独立整页）----
        page.goto(BASE + "/plug/demo_plugin/panel", wait_until="networkidle")
        page.wait_for_timeout(400)
        page.screenshot(path=f"{OUT}/03-插件-教师面板.png", full_page=True)
        print("✓ 03 插件-教师面板")

        # ---- 学生端：插件 tab（片段注入，无 iframe）----
        student = ctx.new_page()
        student.set_viewport_size({"width": 960, "height": 543})
        student_login(student)
        student.screenshot(path=f"{OUT}/04-学生端-总览.png")
        print("✓ 04 学生端-总览")

        student.goto(BASE + "/?tab=plug_demo_plugin_main", wait_until="networkidle")
        student.wait_for_timeout(700)
        student.screenshot(path=f"{OUT}/05-学生端-插件视图-片段注入.png")
        print("✓ 05 学生端-插件视图")

        html = student.content()
        assert "<iframe" not in html, "学生端出现了 iframe！"
        print("  ↳ 已确认：学生端插件视图不含 iframe")

        # ---- 管控关闭后 tab 消失 ----
        t = ctx.new_page()
        teacher_login(t)
        t.goto(BASE + "/teacher/controls", wait_until="networkidle")
        t.wait_for_timeout(800)
        t.evaluate("""() => {
            const row = document.querySelector('tr[data-pid="demo_plugin"][data-key="enabled"] input');
            if (row && row.checked) row.click();
        }""")
        t.wait_for_timeout(1200)
        student.goto(BASE + "/?tab=plug_demo_plugin_main", wait_until="networkidle")
        student.wait_for_timeout(500)
        student.screenshot(path=f"{OUT}/06-学生端-管控关闭后插件入口消失.png")
        print("✓ 06 学生端-管控关闭")

        # 复原开关
        t.goto(BASE + "/teacher/controls", wait_until="networkidle")
        t.wait_for_timeout(800)
        t.evaluate("""() => {
            const row = document.querySelector('tr[data-pid="demo_plugin"][data-key="enabled"] input');
            if (row && !row.checked) row.click();
        }""")
        t.wait_for_timeout(1000)
        t.screenshot(path=f"{OUT}/02-教师端-功能管控-含插件管控.png", full_page=True)

        browser.close()

    if errors:
        print("\n浏览器控制台报错：")
        for e in errors[:20]:
            print("  ", e)
    print(f"\n截图已保存到 {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
