"""独立复核：test_review2 未覆盖的 P1-7 / P2-15 / P2-16。"""
from __future__ import annotations
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_review2 as T

def v_p1_7():
    with tempfile.TemporaryDirectory() as tmp:
        with T.fresh_app(tmp) as (app, data_dir):
            c = app.test_client(); T.login_teacher(c); csrf = T.get_csrf(c)
            c.post("/api/students", json={"id": "2023001", "name": "张三",
                                          "class_name": "高一(1)班", "_csrf": csrf},
                   headers={"X-CSRF-Token": csrf})
            with app.app_context():
                from app.db import execute
                from app.utils import new_id, now_iso
                fid = new_id()
                # multi_student：可见名单里含 1 班学生，但 scope_type 不是 grade/class
                execute("INSERT INTO files (id, kind, title, fmt_key, size, scope_type,"
                        " status, sent_at, created_at) VALUES (?,'file','多学生卷','pdf',1,"
                        "'multi_student','published','2026-01-02 10:00:00',?)", (fid, now_iso()))
                execute("INSERT INTO file_scope_targets (file_id, target_type, target_id)"
                        " VALUES (?, 'student', '2023001')", (fid,))
            py = '''
from flask import Flask
def create_app(ctx):
    a = Flask(__name__)
    @a.get("/p")
    def p():
        rows = ctx.files.list(class_name="高一(1)班", limit=50)
        return {"n": len(rows), "titles": [r["title"] for r in rows]}
    return a
'''
            r = T.install_zip(c, csrf, T.make_zip(tmp, "p7plug", "1.0", py,
                                                  {"permissions": ["files.read"]}))
            T.check("P1-7 前置安装", r.status_code == 200, f"HTTP {r.status_code} {r.get_data(as_text=True)[:150]}")
            from app.plugins import get_registry
            h = get_registry().get("p7plug")
            rows = h.ctx.files.list(class_name="高一(1)班", limit=50)
            T.check("P1-7 files.list(class_name=) 应包含 multi_student scope 的文件",
                    len(rows) >= 1,
                    f"库里有一条 scope_type='multi_student'、可见名单含高一(1)班学生 2023001 的已发布文件；"
                    f"ctx.files.list(class_name='高一(1)班', limit=50) 返回 {len(rows)} 条（期望 >=1）。"
                    f"源码条件只有 bound_student_id in ids / id in class_file_ids / scope_type=='grade'，漏了 multi_student")

def v_p2_15():
    with tempfile.TemporaryDirectory() as tmp:
        with T.fresh_app(tmp) as (app, data_dir):
            c = app.test_client(); T.login_teacher(c); csrf = T.get_csrf(c)
            py = 'from flask import Flask\ndef create_app(ctx):\n    return Flask(__name__)\n'
            T.install_zip(c, csrf, T.make_zip(tmp, "p15plug", "1.0", py))
            # 找停用端点
            r = c.post("/api/plugins/p15plug/disable", json={"_csrf": csrf},
                       headers={"X-CSRF-Token": csrf})
            T.check("P2-15 前置：停用请求", r.status_code == 200,
                    f"HTTP {r.status_code} {r.get_data(as_text=True)[:150]}")
            from app.plugins import get_registry
            h = get_registry().get("p15plug")
            T.check("P2-15 前置：注册表里已移除/停用", h is None or not getattr(h, "enabled", True),
                    f"handle={h} enabled={getattr(h,'enabled',None) if h else None}")
            # 升级
            r2 = T.install_zip(c, csrf, T.make_zip(tmp, "p15plug", "1.1", py))
            T.check("P2-15 升级 HTTP", r2.status_code == 200,
                    f"HTTP {r2.status_code} {r2.get_data(as_text=True)[:150]}")
            h2 = get_registry().get("p15plug")
            T.check("P2-15 升级后应保持停用态",
                    h2 is None,
                    f"停用后升级到 1.1：注册表 handle={h2}（期望 None，即保持停用）。"
                    f"install() 无条件 _load_from 重新装载并注册，把已停用插件强制启用")

def v_p2_16():
    src = open(os.path.join(T.SRC, "app/plugins/host_api.py"), encoding="utf-8").read()
    import re
    i = src.find("    def expose_api")
    body = src[i:src.find("    def pending_apis", i)]
    # 去掉 docstring 与 # 注释，只看可执行语句
    body_nodoc = re.sub(r'"""[\s\S]*?"""', "", body)
    body_code = re.sub(r"#[^\n]*", "", body_nodoc)
    reads_manifest = "manifest" in body_code
    body_code_strip = " ".join(body_code.split())
    T.check("P2-16 expose_api 应校验 manifest.apis 声明",
            reads_manifest,
            f"剔除 docstring 与注释后，expose_api 可执行代码中出现 manifest 校验 = {reads_manifest}。"
            f"docstring 写「必须在 manifest.apis 里声明」，但实现只做 callable / 空名 / 重名三项检查，"
            f"不对账 manifest 声明，运行时可注册任意未声明 API。实际可执行代码：{body_code_strip[:300]}")

if __name__ == "__main__":
    for f in (v_p1_7, v_p2_15, v_p2_16):
        try:
            f()
        except Exception as e:
            import traceback; traceback.print_exc()
            T.check(f"{f.__name__} 执行异常", False, f"{type(e).__name__}: {e}")
    print("\n========== 汇总 ==========")
    bad = [r for r in T.RESULTS if not r[1]]
    print(f"坐实 {len(bad)} / {len(T.RESULTS)}")
    for n, ok, d in T.RESULTS:
        print(("  ✗ " if not ok else "  ✓ ") + n)
