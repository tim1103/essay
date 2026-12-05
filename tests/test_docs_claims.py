"""文档承诺逐条核对：手册/UI 文案说的 vs 代码实际做的。"""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from pathlib import Path

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(BASE)
sys.path.insert(0, SRC)
sys.path.insert(0, BASE)

import test_review2 as T

RESULTS = []


def check(name, ok, detail):
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}\n        {detail}")


# ---------------------------------------------------------------- D1
def d1_pycache_not_skipped():
    """手册 §2.2：「以 . 开头的目录/文件会被跳过（.git、.venv、__pycache__ 等）」"""
    from app.plugins.loader import _extract_zip, IGNORE_NAMES
    with tempfile.TemporaryDirectory() as tmp:
        z = Path(tmp) / "p.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("manifest.json", "{}")
            zf.writestr("plugin.py", "x=1")
            zf.writestr("__pycache__/plugin.cpython-311.pyc", b"\x00\x01")
            zf.writestr(".git/config", "x")
            zf.writestr("sub/__pycache__/helper.cpython-311.pyc", b"\x00")
        dest = Path(tmp) / "out"
        _extract_zip(z, dest)
        got = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
        pycache_kept = [g for g in got if "__pycache__" in g]
        detail = (f"IGNORE_NAMES={sorted(IGNORE_NAMES)}；解压后文件={got}。"
                  f"其中 __pycache__ 条目={pycache_kept}（手册称会被跳过）。"
                  f"`.git/config` 确实被跳过（以 . 开头），但 __pycache__ 不以 . 开头也不在 IGNORE_NAMES 里")
        check("D1 手册 §2.2 声称 __pycache__ 会被跳过", not pycache_kept, detail)


# ---------------------------------------------------------------- D2
def d2_inactive_students_receive():
    """手册 §6.10 规矩 3：**停用的学号不会被过滤**（v1.9.0 修订后的口径）。

    原文档承诺「停用/已删除的学号会被过滤掉」，与实现相反。评审后决定**改文档不改实现**：
    停用学生无法登录，消息存库无害且能保留历史通知，改实现会丢消息。
    因此本用例核对的是「文档与实现一致」+「手册给出的替代方案确实可用」。
    """
    with tempfile.TemporaryDirectory() as tmp:
        with T.fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            T.login_teacher(client)
            csrf = T.get_csrf(client)
            client.post("/api/students", json={"id": "2023001", "name": "在读",
                                               "class_name": "1班", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            client.post("/api/students", json={"id": "2023002", "name": "已停用",
                                               "class_name": "1班", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            with app.app_context():
                from app.db import execute
                execute("UPDATE students SET is_active=0 WHERE id='2023002'")

            py = '''
from flask import Flask
def create_app(ctx):
    app = Flask(__name__)
    @app.get("/push")
    def push():
        try:
            n = ctx.notify.push("标题", students=["2023001", "2023002"])
            return {"ok": True, "n": n}
        except Exception as e:
            return {"ok": False, "err": type(e).__name__ + ": " + str(e)}
    @app.get("/active")
    def active():
        try:
            return {"ok": True, "ids": [s["id"] for s in ctx.students.list(active_only=True)]}
        except Exception as e:
            return {"ok": False, "err": type(e).__name__ + ": " + str(e)}
    return app
'''
            r = T.install_zip(client, csrf, T.make_zip(tmp, "nplug", "1.0", py,
                                                       {"permissions": ["notify.push",
                                                                        "students.read"]}))
            assert r.status_code == 200, r.get_data(as_text=True)[:200]
            from app.plugins import get_registry
            h = get_registry().get("nplug")
            tc = h.app.test_client()
            res = tc.get("/push").get_json()
            act = tc.get("/active").get_json()
            with app.app_context():
                from app.db import query
                rows = [dict(x) for x in query("SELECT student_id FROM messages")]
            got = sorted(x["student_id"] for x in rows)

            # ① 实现行为：停用学号照常收到（与修订后的文档一致）
            check("D2 实现：停用学号不会被过滤（与修订后手册一致）",
                  got == ["2023001", "2023002"],
                  f"push(students=['2023001','2023002'])（2023002 已停用）→ {res}；"
                  f"messages 表收件人={got}（期望两者都在）")

            # ② 文档措辞：手册不再承诺过滤，且说明了原因
            doc = Path(SRC, "docs", "插件开发手册.md").read_text(encoding="utf-8")
            seg = doc[doc.find("### 6.10"):doc.find("### 6.11")] if "### 6.10" in doc else doc
            stale = "停用/已删除的学号会被过滤" in seg
            said = "停用的学号不会被过滤" in seg
            check("D2 文档：§6.10 已改为「停用的学号不会被过滤」",
                  said and not stale,
                  f"含新表述={said}；仍含旧承诺「停用/已删除的学号会被过滤」={stale}")

            # ③ 手册给的替代方案真的可用：active_only=True 只返回在读学生
            check("D2 手册替代方案 ctx.students.list(active_only=True) 可用",
                  act.get("ok") is True and act.get("ids") == ["2023001"],
                  f"active_only=True → {act}（期望只含在读的 2023001）")


# ---------------------------------------------------------------- D3
def d3_settings_default_none():
    """手册 §7：「插件里用 ctx.settings.get("enabled") 读就行」"""
    with tempfile.TemporaryDirectory() as tmp:
        with T.fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            T.login_teacher(client)
            csrf = T.get_csrf(client)
            py = '''
from flask import Flask
def create_app(ctx):
    app = Flask(__name__)
    @app.get("/v")
    def v():
        return {"raw": repr(ctx.settings.get("enabled")),
                "with_default": repr(ctx.settings.get("enabled", True))}
    return app
'''
            extra = {"controls": [{"key": "enabled", "label": "启用", "type": "bool",
                                   "default": True}]}
            r = T.install_zip(client, csrf, T.make_zip(tmp, "dplug", "1.0", py, extra))
            assert r.status_code == 200, r.get_data(as_text=True)[:200]
            from app.plugins import get_registry
            h = get_registry().get("dplug")
            res = h.app.test_client().get("/v").get_json()
            detail = (f"manifest 声明 default=true，教师从未改过。"
                      f"ctx.settings.get('enabled') = {res['raw']}（手册 §7 的写法），"
                      f"ctx.settings.get('enabled', True) = {res['with_default']}。"
                      f"按手册写法拿不到 manifest 默认值，插件会把默认开启的功能判成关闭")
            check("D3 手册 §7 的 ctx.settings.get(key) 写法能拿到 manifest 默认值",
                  res["raw"] == "True", detail)


# ---------------------------------------------------------------- D4
def d4_inspect_package_entry():
    """预检 vs 安装：入口写成包形式（sub/__init__.py）时口径不一致"""
    with tempfile.TemporaryDirectory() as tmp:
        with T.fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            T.login_teacher(client)
            csrf = T.get_csrf(client)
            py = "from flask import Flask\ndef create_app(ctx):\n    return Flask(__name__)\n"
            zpath = os.path.join(tmp, "pkgplug.zip")
            manifest = {"id": "pkgplug", "name": "包入口", "version": "1.0",
                        "entry": "sub:create_app", "permissions": []}
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("manifest.json", __import__("json").dumps(manifest))
                zf.writestr("sub/__init__.py", py)

            # 预检
            import io
            with open(zpath, "rb") as f:
                data = f.read()
            ri = client.post("/api/plugins/inspect",
                             data={"file": (io.BytesIO(data), "pkgplug.zip"), "_csrf": csrf},
                             content_type="multipart/form-data",
                             headers={"X-CSRF-Token": csrf})
            insp = ri.get_json()
            # 真装
            rinst = T.install_zip(client, csrf, zpath)
            detail = (f"entry='sub:create_app'（sub/__init__.py）。"
                      f"预检 /api/plugins/inspect → ok={insp.get('ok')}, problems={insp.get('problems')}；"
                      f"真装 /api/plugins/install → HTTP {rinst.status_code}。"
                      f"loader._load_module 支持 <module>/__init__.py，"
                      f"但 inspect 只查 <module>.py → 预检误报「入口模块不存在」，安装却成功")
            check("D4 预检与安装对包形式入口的口径应一致",
                  not (insp.get("ok") is False and rinst.status_code == 200), detail)


# ---------------------------------------------------------------- D5
def d5_plugin_test_count():
    """手册 §12.6：「scripts/plugin_test.py（193 项自检）」

    注意：不能用 ``grep -c "check("`` 对账 —— 那个数字含 ``def check(`` 定义本身，
    以及 try/except 的**互斥分支**（每组只执行一处），会虚高。真正的口径是
    **实际执行**的 check 调用次数，这里用插桩跑一遍来数。
    """
    import io
    import re
    import contextlib
    import importlib.util

    path = os.path.join(SRC, "scripts", "plugin_test.py")
    src = open(path, encoding="utf-8").read()
    n_raw = len(re.findall(r"\bcheck\(", src))

    spec = importlib.util.spec_from_file_location("_pt_count", path)
    mod = importlib.util.module_from_spec(spec)
    calls = []
    spec.loader.exec_module(mod)
    real_check = mod.check

    def counted(name, cond, detail=""):
        calls.append(name)
        return real_check(name, cond, detail)

    mod.check = counted
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            mod.main()
    except SystemExit:
        pass
    n_exec = len(calls)
    detail = (f"源码里 check( 出现 {n_raw} 处（含 def check 定义与 try/except 互斥分支，"
              f"grep 口径会虚高）；**实际执行 {n_exec} 项**。"
              f"手册 §12.6 与 README 写「193 项自检」→ "
              f"{'一致' if n_exec == 193 else '不一致'}（PASS {len(mod.PASS)} / FAIL {len(mod.FAIL)}）")
    check("D5 手册声称的 plugin_test.py 自检项数与实际执行一致", n_exec == 193, detail)


# ---------------------------------------------------------------- D6
def d6_root_view_locks_all_paths():
    """手册 §5.1：「未声明的路径 | 不限制（插件自己的 API）」"""
    from app.plugins.proxy import _role_error

    class V:
        def __init__(self, path):
            self.path = path

    class H:
        class manifest:
            teacher_views = [V("/")]
            student_views = [V("/student")]
    # 学生访问未声明的 /api/x
    err_student = _role_error(H, "api/x", {"role": "student", "sub": "2023001"})
    err_teacher = _role_error(H, "api/x", {"role": "teacher", "sub": "1"})
    detail = (f"manifest 声明 teacher_views=[{{path:'/'}}]、student_views=[{{path:'/student'}}]。"
              f"访问未声明的 /api/x：学生 → {err_student!r}，教师 → {err_teacher!r}。"
              f"手册 §5.1 表格写「未声明的路径 不限制（插件自己的 API）」，"
              f"但根路径视图的前缀匹配会把所有路径都纳入教师专属，"
              f"插件自己的学生端 API 会被宿主 403 拦掉")
    check("D6 根路径视图不应让未声明路径变成教师专属",
          err_student == "" and err_teacher == "", detail)


# ---------------------------------------------------------------- D7
def d7_close_db_scope():
    """手册 §6.5：「宿主在每个请求结束都会调用 ctx.close_db()」"""
    import inspect
    from app.plugins import host_api
    src = inspect.getsource(host_api._run_event)
    has_close = "close_db" in src
    detail = (f"事件处理器 _run_event 源码里是否调用 ctx.close_db() = {has_close}。"
              f"手册 §6.5 只说「每个请求结束」，但事件线程（_EVENT_POOL 4 个常驻线程）"
              f"与教师端 /api/plugins/controls 都不会 close_db，"
              f"每个线程各留一条主库连接 + 一条插件库连接")
    check("D7 事件处理器线程应回收自己的数据库连接", has_close, detail)


def main():
    for t in [d1_pycache_not_skipped, d2_inactive_students_receive,
              d3_settings_default_none, d4_inspect_package_entry,
              d5_plugin_test_count, d6_root_view_locks_all_paths, d7_close_db_scope]:
        print(f"\n----- {t.__name__} -----")
        try:
            t()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            check(f"{t.__name__} 执行异常", False, repr(exc))
    print("\n========== 汇总 ==========")
    fails = [r for r in RESULTS if not r[1]]
    print(f"通过 {len(RESULTS) - len(fails)} / {len(RESULTS)}")
    for n, ok, d in fails:
        print(f"  ✗ {n}\n      {d}")


if __name__ == "__main__":
    main()
