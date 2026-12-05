"""P0-1 反证：.state-box（position:absolute; inset:0）的定位上下文必须是 .card。

修复前：.card 缺 position:relative → .state-box 退化成以 body 为准，
铺满整个视口并拦截所有指针事件（「上传并安装」点不动）。

做法：在真实页面上注入一个 .state-box，测它的 rect 与 offsetParent；
再临时把 .card 的 position 改回 static，验证问题会复现（反证修复确实有效）。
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


PROBE = """() => {
  const card = document.querySelector('.card');
  if (!card) return {err: 'no .card'};
  // 清掉之前注入的
  document.querySelectorAll('.__probe_sb').forEach(x => x.remove());
  const sb = document.createElement('div');
  sb.className = 'state-box __probe_sb';
  sb.textContent = 'probe';
  card.appendChild(sb);
  const r = sb.getBoundingClientRect();
  const cr = card.getBoundingClientRect();
  const out = {
    sbRect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
    cardRect: [Math.round(cr.left), Math.round(cr.top), Math.round(cr.width), Math.round(cr.height)],
    offsetParent: sb.offsetParent ? sb.offsetParent.tagName + '.' + sb.offsetParent.className : 'null',
    viewport: [window.innerWidth, window.innerHeight],
    position: getComputedStyle(card).position,
  };
  sb.remove();
  return out;
}"""


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        page = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
        page.goto(f"{BASE}/teacher/login", wait_until="networkidle")
        page.fill('input[name="username"]', USER)
        page.fill('input[name="password"]', PW)
        page.click('button[type="submit"]')
        page.wait_for_load_state("networkidle")
        page.goto(f"{BASE}/teacher/plugins", wait_until="networkidle")
        page.wait_for_timeout(500)

        # ① 修复后：.state-box 应以 .card 为定位上下文，被限制在卡片内
        after = page.evaluate(PROBE)
        if "err" in after:
            check("P0-1 反证 前置：找到 .card", False, after["err"])
            b.close()
            return 1
        vw, vh = after["viewport"]
        sb = after["sbRect"]
        inside = (sb[0] >= after["cardRect"][0] - 1 and sb[1] >= after["cardRect"][1] - 1
                  and sb[0] + sb[2] <= after["cardRect"][0] + after["cardRect"][2] + 1
                  and sb[1] + sb[3] <= after["cardRect"][1] + after["cardRect"][3] + 1)
        not_fullscreen = not (sb[2] >= vw - 2 and sb[3] >= vh - 2)
        check("P0-1 修复后：.state-box 被限制在 .card 内（不铺满视口）",
              inside and not_fullscreen and "card" in after["offsetParent"].lower(),
              f"state-box rect={sb}；card rect={after['cardRect']}；"
              f"offsetParent={after['offsetParent']}；视口={after['viewport']}；"
              f".card position={after['position']}")

        # ② 反证：把 .card 改回 static，问题必须复现（证明修复确实针对根因）
        page.evaluate("""() => {
          document.querySelectorAll('.card').forEach(c => c.style.position = 'static');
        }""")
        page.wait_for_timeout(200)
        before = page.evaluate(PROBE)
        sb2 = before["sbRect"]
        fullscreen = sb2[2] >= vw - 2 and sb2[3] >= vh - 2
        body_ctx = "body" in before["offsetParent"].lower() or "page" in before["offsetParent"].lower()
        check("P0-1 反证：去掉 .card 的 position:relative 后问题复现（铺满视口）",
              fullscreen and body_ctx,
              f"state-box rect={sb2}；offsetParent={before['offsetParent']}；视口={before['viewport']}"
              f"（期望铺满视口 + offsetParent 落到 body）")

        # ③ 复现态下按钮确实点不动
        #    注意 PROBE 测完会把注入的 .state-box 删掉，这里必须重新注入一个**保留**的，
        #    否则测的是「没有遮罩」的页面，命中自身是必然的。
        page.evaluate("""() => {
          const card = document.querySelector('.card');
          document.querySelectorAll('.__probe_sb').forEach(x => x.remove());
          const sb = document.createElement('div');
          sb.className = 'state-box __probe_sb';
          sb.textContent = 'probe';
          card.appendChild(sb);
        }""")
        page.wait_for_timeout(200)
        hit = page.evaluate("""() => {
          const b = document.getElementById('install-btn');
          if (!b) return {err: 'no btn'};
          const r = b.getBoundingClientRect();
          const top = document.elementFromPoint(r.left + r.width/2, r.top + r.height/2);
          const sb = document.querySelector('.__probe_sb');
          const sr = sb ? sb.getBoundingClientRect() : null;
          return {hitSelf: !!top && (top === b || b.contains(top)),
                  topEl: top ? top.tagName + '.' + top.className : null,
                  maskRect: sr ? [Math.round(sr.left), Math.round(sr.top), Math.round(sr.width), Math.round(sr.height)] : null};
        }""")
        check("P0-1 反证：复现态下「上传并安装」被遮罩拦截",
              hit.get("hitSelf") is False,
              f"{hit}（期望 hitSelf=False，被铺满视口的 .state-box 盖住）")
        page.evaluate("() => document.querySelectorAll('.__probe_sb').forEach(x => x.remove())")

        # ④ 还原
        page.evaluate("""() => {
          document.querySelectorAll('.card').forEach(c => c.style.position = '');
        }""")
        page.wait_for_timeout(200)
        restored = page.evaluate(PROBE)
        ok = restored["sbRect"][2] < vw - 2
        check("P0-1 还原：移除内联样式后恢复为 .card 定位",
              ok and "card" in restored["offsetParent"].lower(),
              f"state-box rect={restored['sbRect']}；offsetParent={restored['offsetParent']}")

        b.close()

    print("\n========== 汇总 ==========")
    fails = [r for r in RESULTS if not r[1]]
    print(f"通过 {len(RESULTS) - len(fails)} / {len(RESULTS)}")
    for n, ok, d in fails:
        print(f"  ✗ {n}\n      {d}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
