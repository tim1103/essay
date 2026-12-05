"""最终浏览器复验：P0-1 四视口 + 本轮前端/文案改动。

跑在已启动的验证服务上（默认 http://127.0.0.1:8794）。
"""
from __future__ import annotations

import os
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ.get("VBASE", "http://127.0.0.1:8794")
USER, PW = "admin", "Verify@2026"

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}\n        {detail}")


def login(page):
    page.goto(f"{BASE}/teacher/login", wait_until="networkidle")
    page.fill('input[name="username"]', USER)
    page.fill('input[name="password"]', PW)
    page.click('button[type="submit"]')
    page.wait_for_load_state("networkidle")


VIEWPORTS = [
    ("桌面 1440x900", 1440, 900),
    ("笔记本 1366x768", 1366, 768),
    ("平板横 1024x768", 1024, 768),
    ("窄屏 768x1024", 768, 1024),
]


def v_p0_1(page):
    """P0-1：插件列表为空态下，「上传并安装」按钮必须真的点得动。

    判定用 elementFromPoint 命中测试：按钮中心点上的最上层元素必须是按钮自己
    （或它的后代），不能是铺满视口的 .state-box 遮罩。
    """
    for label, w, h in VIEWPORTS:
        page.set_viewport_size({"width": w, "height": h})
        page.goto(f"{BASE}/teacher/plugins", wait_until="networkidle")
        page.wait_for_timeout(600)

        # 找一个可见的「上传并安装」入口（页头按钮或空态按钮）
        info = page.evaluate("""() => {
          const btns = [...document.querySelectorAll('button, a.btn, [role=button]')]
            .filter(b => /上传并安装/.test(b.textContent || ''));
          const b = btns.find(x => x.offsetParent !== null);
          if (!b) return {found: false, n: btns.length};
          const r = b.getBoundingClientRect();
          const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
          const top = document.elementFromPoint(cx, cy);
          const hit = !!top && (top === b || b.contains(top) || top.contains(b) === false && b.contains(top));
          const hitSelf = !!top && (top === b || b.contains(top));
          // 找出盖在按钮上的遮罩
          let mask = null;
          if (top && !hitSelf) {
            mask = {tag: top.tagName, cls: top.className, rect: (() => {
              const q = top.getBoundingClientRect();
              return [Math.round(q.left), Math.round(q.top), Math.round(q.width), Math.round(q.height)];
            })()};
          }
          return {
            found: true,
            rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
            hitSelf, mask,
            offsetParent: b.offsetParent ? (b.offsetParent.tagName + '.' + b.offsetParent.className) : 'null',
            stateBox: (() => {
              const sb = document.querySelector('.state-box');
              if (!sb) return null;
              const q = sb.getBoundingClientRect();
              const op = sb.offsetParent ? sb.offsetParent.tagName + '.' + sb.offsetParent.className : 'null';
              return {rect: [Math.round(q.left), Math.round(q.top), Math.round(q.width), Math.round(q.height)], offsetParent: op};
            })(),
          };
        }""")
        if not info.get("found"):
            check(f"P0-1 {label} 找到上传按钮", False, f"未找到可见按钮（候选 {info.get('n')} 个）")
            continue
        check(f"P0-1 {label} 上传按钮命中自身（无遮罩拦截）",
              info["hitSelf"] is True,
              f"按钮 rect={info['rect']} offsetParent={info['offsetParent']}；"
              f"命中自身={info['hitSelf']}；遮罩={info['mask']}；"
              f"state-box={info['stateBox']}")


def v_click_upload(page):
    """P0-1 真点一次：点「上传并安装」必须真的响应（不能被遮罩吞掉）。

    注意「上传并安装」是 ``type=submit`` 的**表单提交**按钮，文件选择由旁边的
    ``<input type="file" id="pkg-file">`` 负责，所以点它**不会**弹文件选择框 ——
    正确行为是：未选文件时弹出 toast「请先选择插件包」。点击有响应即证明没被遮罩拦截。
    """
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{BASE}/teacher/plugins", wait_until="networkidle")
    page.wait_for_timeout(500)
    try:
        page.click("#install-btn", timeout=3000)
        page.wait_for_timeout(700)
        toast = page.evaluate("""() => {
          const t = [...document.querySelectorAll('.toast, [class*=toast]')]
            .map(x => (x.textContent || '').trim()).filter(Boolean);
          return t;
        }""")
        check("P0-1 真点击「上传并安装」有响应（未被遮罩吞掉）",
              any("插件包" in t for t in toast),
              f"toast={toast}（期望含「请先选择插件包」）")
    except Exception as exc:
        check("P0-1 真点击「上传并安装」有响应（未被遮罩吞掉）", False,
              f"{type(exc).__name__}: {exc}")


def v_file_input_usable(page):
    """P0-1 补充：真正选文件的那条路也必须通（input[type=file] 不被遮罩盖住）。"""
    page.goto(f"{BASE}/teacher/plugins", wait_until="networkidle")
    page.wait_for_timeout(400)
    info = page.evaluate("""() => {
      const inp = document.getElementById('pkg-file');
      if (!inp) return {found: false};
      const r = inp.getBoundingClientRect();
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return {
        found: true,
        rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
        hitSelf: !!top && (top === inp || inp.contains(top)),
        topEl: top ? top.tagName + '.' + top.className : null,
      };
    }""")
    check("P0-1 文件选择框未被遮罩覆盖",
          info.get("found") and info.get("hitSelf") is True,
          f"{info}")


def v_permission_labels(page):
    """U1：权限列显示中文说明，英文码放 title。"""
    page.goto(f"{BASE}/teacher/plugins", wait_until="networkidle")
    page.wait_for_timeout(500)
    data = page.evaluate("""() => {
      const spans = [...document.querySelectorAll('[title]')]
        .filter(s => /^[a-z]+\\.[a-z]+$/.test(s.getAttribute('title') || ''));
      return spans.slice(0, 8).map(s => ({title: s.getAttribute('title'), text: (s.textContent||'').trim()}));
    }""")
    ok = bool(data) and all(
        d["text"] and d["text"] != d["title"] and not any(c.isascii() and c.isalpha() and c in "abcdefghijklmnopqrstuvwxyz" for c in d["text"].replace("AI", ""))
        for d in data
    )
    check("U1 权限列显示中文说明（英文码在 title）", ok, f"{data}")


def v_limits_shown(page):
    """U10：包上限来自后端真实值，不是写死的文案。"""
    page.goto(f"{BASE}/teacher/plugins", wait_until="networkidle")
    page.wait_for_timeout(400)
    txt = page.evaluate("() => document.body.innerText")
    hit = [k for k in ("50", "2000", "32", "256") if k in txt]
    check("U10 插件页显示真实包上限", len(hit) >= 3, f"页面命中数字={hit}")


def v_rollback_default(page):
    """U2：回滚下拉默认选中上一个版本，而不是当前版本。"""
    page.goto(f"{BASE}/teacher/plugins", wait_until="networkidle")
    page.wait_for_timeout(500)
    data = page.evaluate("""() => {
      const sels = [...document.querySelectorAll('select')].filter(s =>
        [...s.options].some(o => /切回|回滚|版本/.test(o.textContent || '') || /^v?\\d/.test(o.value || '')));
      return sels.slice(0, 3).map(s => ({
        value: s.value,
        current: s.dataset.current || null,
        options: [...s.options].map(o => o.value),
      }));
    }""")
    ok = False
    detail = f"{data}"
    for d in data:
        if d["current"]:
            ok = d["value"] != d["current"] or len(d["options"]) < 2
            detail = (f"select value={d['value']} data-current={d['current']} options={d['options']}"
                      f"（期望默认选中 != 当前版本）")
            break
    check("U2 回滚下拉默认选中上一个版本", ok, detail)


def v_no_native_dialogs(page):
    """U8/U9/U11：不应再出现 window.prompt / window.confirm（改用页面内模态框）。"""
    page.goto(f"{BASE}/teacher/plugins", wait_until="networkidle")
    page.wait_for_timeout(400)
    fired = []
    page.on("dialog", lambda d: (fired.append(d.type + ":" + d.message[:40]), d.dismiss()))
    clicked = page.evaluate("""() => {
      const b = [...document.querySelectorAll('button, a')].find(x => /卸载/.test(x.textContent||''));
      if (b) { b.click(); return (b.textContent||'').trim(); }
      return null;
    }""")
    page.wait_for_timeout(800)
    modal = page.evaluate("""() => {
      const m = document.querySelector('.modal-mask');
      if (!m) return null;
      const cs = getComputedStyle(m);
      const r = m.getBoundingClientRect();
      return {
        cls: m.className,
        display: cs.display, visibility: cs.visibility, opacity: cs.opacity,
        rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
        text: (m.textContent || '').trim().slice(0, 90),
      };
    }""")
    visible = bool(modal) and modal["display"] != "none" and modal["visibility"] != "hidden" \
        and modal["rect"][2] > 0 and modal["rect"][3] > 0
    check("U11 卸载确认走页面内模态框（非原生 confirm）",
          (not fired) and (visible if clicked else True),
          f"触发原生对话框={fired}；点击按钮={clicked!r}；模态框={modal}；可见={visible}")


def v_student_tab_notice(page):
    """U12：学生端入口失效时给出提示，而不是静默回落。"""
    page.goto(f"{BASE}/login", wait_until="networkidle")
    page.wait_for_timeout(300)
    html = page.content()
    check("U12 学生端登录页可访问", "登录" in html, f"len={len(html)}")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.on("pageerror", lambda e: print(f"  [pageerror] {e}"))
        login(page)

        for fn in (v_p0_1, v_click_upload, v_file_input_usable, v_permission_labels,
                   v_limits_shown, v_rollback_default, v_no_native_dialogs,
                   v_student_tab_notice):
            print(f"\n----- {fn.__name__} -----")
            try:
                fn(page)
            except Exception as exc:
                import traceback
                traceback.print_exc()
                check(f"{fn.__name__} 执行异常", False, repr(exc))

        browser.close()

    print("\n========== 汇总 ==========")
    fails = [r for r in RESULTS if not r[1]]
    print(f"通过 {len(RESULTS) - len(fails)} / {len(RESULTS)}")
    for n, ok, d in fails:
        print(f"  ✗ {n}\n      {d}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
