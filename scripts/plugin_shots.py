"""截图：插件管理页 / 插件管控页 / 学生端插件视图 / 插件教师面板。

用法：python3 scripts/plugin_shots.py [输出目录]

覆盖两个示例插件：
  示例① 学情速览（demo_plugin）—— 只读看板
  示例② 错题本（wrongbook）—— 双向数据流 + 跨插件调用 + 三种管控项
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

        # 教师端与学生端必须用**不同的 context**：同 context 共享 cookie，
        # 学生登录会把教师会话覆盖掉，导致教师页面被判成"无权访问"。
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

        # ==================== 教师端 ====================
        teacher_login(page)
        page.goto(BASE + "/teacher/plugins", wait_until="networkidle")
        page.wait_for_timeout(600)
        page.screenshot(path=f"{OUT}/01-教师端-插件管理.png", full_page=True)
        print("✓ 01 教师端-插件管理")

        page.goto(BASE + "/teacher/controls", wait_until="networkidle")
        page.wait_for_timeout(800)
        page.screenshot(path=f"{OUT}/02-教师端-功能管控-含插件管控.png", full_page=True)
        print("✓ 02 教师端-功能管控")

        page.goto(BASE + "/plug/demo_plugin/panel", wait_until="networkidle")
        page.wait_for_timeout(400)
        page.screenshot(path=f"{OUT}/03-插件-教师面板.png", full_page=True)
        print("✓ 03 插件-教师面板")

        page.goto(BASE + "/plug/wrongbook/dashboard", wait_until="networkidle")
        page.wait_for_timeout(600)
        page.screenshot(path=f"{OUT}/07-错题本-教师端分析面板.png", full_page=True)
        print("✓ 07 错题本-教师端分析面板")
        assert "无权访问" not in page.content(), "教师面板被判成无权访问（身份串味？）"

        # ==================== 学生端 ====================
        student_login(student)
        student.screenshot(path=f"{OUT}/04-学生端-总览.png")
        print("✓ 04 学生端-总览")

        student.goto(BASE + "/?tab=plug_demo_plugin_main", wait_until="networkidle")
        student.wait_for_timeout(700)
        student.screenshot(path=f"{OUT}/05-学生端-插件视图-片段注入.png")
        print("✓ 05 学生端-插件视图")
        assert "<iframe" not in student.content(), "学生端出现了 iframe！"
        print("  ↳ 已确认：学生端插件视图不含 iframe")

        # ---- 错题本：学生端片段注入（960×543 平板位）----
        student.goto(BASE + "/?tab=plug_wrongbook_mine", wait_until="networkidle")
        student.wait_for_timeout(700)
        student.screenshot(path=f"{OUT}/08-学生端-错题本-片段注入.png")
        print("✓ 08 学生端-错题本")
        assert "<iframe" not in student.content(), "错题本视图出现了 iframe！"
        print("  ↳ 已确认：错题本视图不含 iframe")

        # ---- 错题本：学生端 fetch 交互（填表提交 → 局部刷新）----
        student.fill('input[name="subject"]', "英语")
        student.fill('input[name="knowledge"]', "定语从句")
        student.fill('input[name="reason"]', "关系词选错")
        student.click('#wb-form button[type="submit"]')
        student.wait_for_timeout(1200)
        student.screenshot(path=f"{OUT}/09-学生端-错题本-新增后.png")
        print("✓ 09 学生端-错题本-新增后")

        # ==================== 管控联动 ====================
        # 教师端关掉「我的学情」开关 → 学生端该 tab 立即消失
        page.goto(BASE + "/teacher/controls", wait_until="networkidle")
        page.wait_for_timeout(800)
        page.evaluate("""() => {
            const row = document.querySelector('tr[data-pid="demo_plugin"][data-key="enabled"] input');
            if (row && row.checked) row.click();
        }""")
        page.wait_for_timeout(1200)
        student.goto(BASE + "/?tab=plug_demo_plugin_main", wait_until="networkidle")
        student.wait_for_timeout(600)
        student.screenshot(path=f"{OUT}/06-学生端-管控关闭后插件入口消失.png")
        print("✓ 06 学生端-管控关闭")

        # 复原开关
        page.goto(BASE + "/teacher/controls", wait_until="networkidle")
        page.wait_for_timeout(800)
        page.evaluate("""() => {
            const row = document.querySelector('tr[data-pid="demo_plugin"][data-key="enabled"] input');
            if (row && !row.checked) row.click();
        }""")
        page.wait_for_timeout(1000)
        page.screenshot(path=f"{OUT}/02-教师端-功能管控-含插件管控.png", full_page=True)

        browser.close()

    if errors:
        print("\n浏览器控制台报错：")
        for e in errors[:20]:
            print("  ", e)
    print(f"\n截图已保存到 {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
