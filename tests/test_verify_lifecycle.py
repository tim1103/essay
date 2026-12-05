"""验证本轮生命周期修复：rollback 保留停用态、事件线程回收连接。"""
from __future__ import annotations
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_review2 as T

PY_SRC = 'from flask import Flask\ndef create_app(ctx):\n    return Flask(__name__)\n'

def v_rollback_keeps_disabled():
    with tempfile.TemporaryDirectory() as tmp:
        with T.fresh_app(tmp) as (app, data_dir):
            c = app.test_client(); T.login_teacher(c); csrf = T.get_csrf(c)
            T.install_zip(c, csrf, T.make_zip(tmp, "rbplug", "1.0", PY_SRC))
            T.install_zip(c, csrf, T.make_zip(tmp, "rbplug", "2.0", PY_SRC))
            # 停用
            r = c.post("/api/plugins/rbplug/disable", json={"_csrf": csrf},
                       headers={"X-CSRF-Token": csrf})
            T.check("RB 前置：停用", r.status_code == 200, f"HTTP {r.status_code}")
            from app.plugins import get_registry
            T.check("RB 前置：已停用", get_registry().get("rbplug") is None, "handle=None")
            # 回滚到 1.0
            r2 = c.post("/api/plugins/rbplug/rollback", json={"version": "1.0", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            T.check("RB 回滚 HTTP", r2.status_code == 200,
                    f"HTTP {r2.status_code} {r2.get_data(as_text=True)[:160]}")
            body = r2.get_json() or {}
            T.check("RB 回滚后应保持停用态",
                    get_registry().get("rbplug") is None and body.get("enabled") is False,
                    f"handle={get_registry().get('rbplug')} enabled={body.get('enabled')}（期望 None / False）")
            # 确认 current.txt 已切到 1.0（代码已更新，只是没加载）
            from app.plugins.loader import current_version
            T.check("RB current.txt 应切到 1.0",
                    current_version(app, "rbplug") == "1.0",
                    f"current_version={current_version(app, 'rbplug')}")

def v_event_thread_closes_db():
    src = open(os.path.join(T.SRC, "app/plugins/host_api.py"), encoding="utf-8").read()
    i = src.find("def _run_event")
    body = src[i:src.find("\ndef ", i + 10)]
    T.check("P2-17 _run_event 应调用 ctx.close_db()",
            "close_db()" in body,
            f"_run_event 函数体内 close_db 调用 = {'close_db()' in body}")

def v_retire_order():
    """确认 _retire_handle 在 _load_from 之前调用（否则会清掉新版本订阅）。"""
    src = open(os.path.join(T.SRC, "app/plugins/loader.py"), encoding="utf-8").read()
    i = src.find("def install(")
    seg = src[i:src.find("def set_enabled", i)]
    a = seg.find("_retire_handle(pid, prev_handle)")
    b = seg.find("_load_from(app, registry, pid, manifest.version")
    T.check("退役旧 handle 必须早于加载新版本",
            a != -1 and b != -1 and a < b,
            f"_retire_handle 位置={a}, _load_from 位置={b}（要求 retire < load）")

if __name__ == "__main__":
    for f in (v_rollback_keeps_disabled, v_event_thread_closes_db, v_retire_order):
        try:
            f()
        except Exception as e:
            import traceback; traceback.print_exc()
            T.check(f"{f.__name__} 异常", False, f"{type(e).__name__}: {e}")
    print("\n========== 汇总 ==========")
    for n, ok, d in T.RESULTS:
        print(("  ✓ " if ok else "  ✗ ") + n)
