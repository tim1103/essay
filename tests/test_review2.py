"""第二轮审查验证：针对 v1.9.0-review-fixed 的新假设。

每条用例都对应一个明确假设，目标是**推翻**它；推翻失败即坐实缺陷。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import zipfile
from contextlib import contextmanager

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(BASE)
sys.path.insert(0, SRC)
sys.path.insert(0, BASE)

RESULTS = []


def check(name: str, ok: bool, detail: str = ""):
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}\n        {detail}")


@contextmanager
def fresh_app(tmp: str, base_path: str = ""):
    cfg_path = os.path.join(tmp, "config.ini")
    data_dir = os.path.join(tmp, "data")
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(
            "[server]\nhost=127.0.0.1\nport=8000\nbase_path=" + base_path + "\n"
            "[storage]\ndata_dir=" + data_dir.replace("\\", "/") + "\n"
            "[security]\nsecret_key=test-secret-key-for-review2\nsso_secret=test-sso-secret\n"
            "session_days=30\nlogin_max_fail=50\nlogin_lock_seconds=1\n"
            "[limits]\nmax_file_mb=50\nmax_audio_mb=500\nmax_video_mb=1024\nmax_zip_mb=1024\n"
            "zip_max_total_mb=2048\nzip_max_entries=2000\n"
            "[upload]\nsession_ttl_hours=2\n"
            "[convert]\nsoffice_path=soffice\nworkers=1\ntimeout_seconds=5\nretry=0\n"
            "[plugin]\nenabled=1\nmax_package_mb=50\nmax_body_mb=8\ndebug=0\n"
        )
    os.environ["ESSAY_CONFIG"] = cfg_path
    for mod in [m for m in list(sys.modules) if m == "app" or m.startswith("app.")]:
        del sys.modules[mod]
    import app as app_pkg
    application = app_pkg.create_app(cfg_path)
    application.config["TESTING"] = True
    yield application, data_dir


def _extract_csrf(html: str) -> str:
    import re
    m = (re.search(r'name="_csrf" value="([^"]+)"', html)
         or re.search(r'"csrf"\s*:\s*"([^"]+)"', html)
         or re.search(r'csrf["\']?\s*[:=]\s*["\']([^"\']+)', html))
    return m.group(1) if m else ""


def login_teacher(client):
    html = client.get("/teacher/login").get_data(as_text=True)
    csrf = _extract_csrf(html)
    r = client.post("/teacher/login", data={"username": "admin", "password": "123456",
                                            "_csrf": csrf}, follow_redirects=False)
    assert r.status_code == 302, (r.status_code, r.get_data(as_text=True)[:300])
    csrf = get_csrf(client) or csrf
    r = client.post("/change-password", data={
        "current_password": "123456", "new_password": "review2-pass",
        "confirm_password": "review2-pass", "_csrf": csrf}, follow_redirects=False)
    assert r.status_code == 302, (r.status_code, r.get_data(as_text=True)[:300])


def get_csrf(client):
    r = client.get("/teacher/settings")
    csrf = _extract_csrf(r.get_data(as_text=True))
    if csrf:
        return csrf
    return _extract_csrf(client.get("/login").get_data(as_text=True))


def make_zip(tmp, pid, version, plugin_py, manifest_extra=None, files=None):
    manifest = {
        "id": pid, "name": "测试插件", "version": version,
        "entry": "plugin:create_app", "permissions": [],
        "controls": [], "teacher_views": [], "student_views": [], "apis": [],
    }
    if manifest_extra:
        manifest.update(manifest_extra)
    path = os.path.join(tmp, f"{pid}-{version}.zip")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        zf.writestr("plugin.py", plugin_py)
        for name, content in (files or {}).items():
            zf.writestr(name, content)
    return path


def install_zip(client, csrf, zpath, allow_downgrade=False):
    with open(zpath, "rb") as f:
        data = f.read()
    form = {"file": (io.BytesIO(data), os.path.basename(zpath)), "_csrf": csrf}
    if allow_downgrade:
        form["allow_downgrade"] = "1"
    return client.post("/api/plugins/install", data=form,
                       content_type="multipart/form-data",
                       headers={"X-CSRF-Token": csrf})


# ============================================================
# H1: 升级后事件订阅泄漏 —— 旧版本 handler 仍在订阅表里
# ============================================================
EVT_PLUGIN = '''
from flask import Flask

def create_app(ctx):
    app = Flask(__name__)

    def on_uploaded(payload):
        # 把每次被调用都记到插件自己的库里，便于计数
        ctx.db().execute("CREATE TABLE IF NOT EXISTS hits (v TEXT)")
        ctx.db().execute("INSERT INTO hits (v) VALUES (?)", (ctx.version,))

    ctx.on("file.uploaded", on_uploaded)

    @app.get("/hits")
    def hits():
        rows = ctx.db().execute("SELECT v, COUNT(*) c FROM hits GROUP BY v").fetchall()
        return {"hits": [[r["v"], r["c"]] for r in rows]}

    @app.get("/")
    def index():
        return "ok"
    return app
'''


def h1_event_leak_on_upgrade():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            r = install_zip(client, csrf, make_zip(tmp, "evtplug", "1.0", EVT_PLUGIN))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]

            from app.plugins.host_api import emit_event, _EVENTS
            n_after_install = len(_EVENTS.get("file.uploaded", {}).get("evtplug", []))

            # 升级到 1.1
            r = install_zip(client, csrf, make_zip(tmp, "evtplug", "1.1", EVT_PLUGIN))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            n_after_upgrade = len(_EVENTS.get("file.uploaded", {}).get("evtplug", []))

            # 触发一次事件
            emit_event("file.uploaded", {"file_id": "x", "title": "t",
                                         "fmt_key": "pdf", "scope_type": "single"})
            import time
            time.sleep(0.6)

            from app.plugins import get_registry
            h = get_registry().get("evtplug")
            rows = h.ctx.db().execute("SELECT v, COUNT(*) c FROM hits GROUP BY v").fetchall()
            got = {r["v"]: r["c"] for r in rows}

            detail = (f"订阅数：安装后={n_after_install}，升级后={n_after_upgrade}（期望仍为 1）；"
                      f"触发 1 次 file.uploaded 后各版本 handler 被调用次数={got}（期望只有 1.1:1）")
            ok = (n_after_upgrade == 1 and got == {"1.1": 1})
            check("H1 热升级后事件订阅不泄漏（旧 handler 应被解除）", ok, detail)


# ============================================================
# H2: 升级 / 回滚后旧线程池不 shutdown
# ============================================================
JOB_PLUGIN = '''
from flask import Flask

def create_app(ctx):
    app = Flask(__name__)

    @app.get("/pool")
    def pool():
        p = ctx.jobs._pool
        return {"pool_id": id(p) if p else None, "threads": ctx.jobs.MAX_WORKERS}

    @app.get("/")
    def index():
        return "ok"
    return app
'''


def h2_job_pool_leak():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            r = install_zip(client, csrf, make_zip(tmp, "jobplug", "1.0", JOB_PLUGIN))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            from app.plugins import get_registry
            old_handle = get_registry().get("jobplug")
            old_ctx = old_handle.ctx
            # 让旧 ctx 真的建出线程池
            old_ctx.jobs.submit(lambda: None, title="warm")
            import time
            time.sleep(0.3)
            old_pool = old_ctx.jobs._pool
            old_pool_id = id(old_pool)

            # 升级
            r = install_zip(client, csrf, make_zip(tmp, "jobplug", "1.1", JOB_PLUGIN))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]

            # 旧 ctx 的线程池是否被 shutdown
            still_alive = old_pool is not None and not getattr(old_pool, "_shutdown", False)
            # 新 ctx 应有自己独立的池
            new_handle = get_registry().get("jobplug")
            new_pool_id = id(new_handle.ctx.jobs._pool) if new_handle.ctx.jobs._pool else None
            detail = (f"旧 ctx 线程池对象={old_pool_id}，升级后是否仍在运行={still_alive}（期望 False）；"
                      f"新 ctx 池={new_pool_id}")
            ok = not still_alive
            check("H2 热升级后旧版本后台线程池应 shutdown", ok, detail)


# ============================================================
# H3: install() 遇到非 PluginError 异常时残留半成品版本目录
# ============================================================
def h3_install_nonpluginerror_residue():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            r = install_zip(client, csrf, make_zip(tmp, "resplug", "1.0", "from flask import Flask\n"
                                                                              "def create_app(ctx):\n"
                                                                              "    return Flask(__name__)\n"))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]

            from app.plugins import loader
            real_copytree = loader.shutil.copytree

            def boom(src, dst, *a, **kw):
                # 模拟磁盘满 / 权限错误：写到一半抛 OSError（非 PluginError）
                import os as _os
                _os.makedirs(dst, exist_ok=True)
                with open(_os.path.join(dst, "half_written.py"), "w") as f:
                    f.write("# partial")
                raise OSError("No space left on device")

            loader.shutil.copytree = boom
            try:
                r = install_zip(client, csrf, make_zip(tmp, "resplug", "2.0", "from flask import Flask\n"
                                                                                  "def create_app(ctx):\n"
                                                                                  "    return Flask(__name__)\n"))
                status = r.status_code
                body = r.get_data(as_text=True)[:200]
            except Exception as exc:
                # 异常直接冒出 install()，一路冒到 Flask → 500
                status = 500
                body = f"<未捕获异常 {type(exc).__name__}: {exc}>"
            finally:
                loader.shutil.copytree = real_copytree

            vdir = os.path.join(data_dir, "plugins", "resplug", "versions")
            residue = sorted(os.listdir(vdir)) if os.path.isdir(vdir) else []
            has_half = os.path.exists(os.path.join(vdir, "2.0", "half_written.py"))
            detail = (f"上传 v2.0 时 copytree 抛 OSError → HTTP {status}，响应={body!r}；"
                      f"versions/ 残留={residue}，其中 2.0/half_written.py 存在={has_half}。"
                      f"期望：返回可读 400 且 versions/ 里只有 1.0")
            ok = (status == 400 and residue == ["1.0"] and not has_half)
            check("H3 安装中途非 PluginError 异常应回滚干净（不留半成品版本）", ok, detail)


# ============================================================
# H4: notify link 可用 .. 穿越到教师端页面
# ============================================================
def h4_notify_link_traversal():
    from app.plugins.host_api import _Notifications

    class FakeCtx:
        id = "myplug"
        def log(self, *a, **kw): pass

    n = _Notifications(FakeCtx())
    evil = "/plug/myplug/../../teacher/files"
    got = n._check_link(evil)
    detail = (f"_check_link({evil!r}) = {got!r}（期望 ''）。"
              f"浏览器会把该地址规范化成 /teacher/files，"
              f"手册 §6.10 承诺「防把学生带去教师端页面」被绕过")
    check("H4 notify link 应拒绝含 .. 的路径穿越", got == "", detail)


# ============================================================
# H5: ctx.grades.list(class_name=) 忽略 class 型 scope 目标
# ============================================================
def h5_grades_class_filter():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            client.post("/api/students", json={"id": "2023001", "name": "张三",
                                               "class_name": "高一(1)班", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            # 直接造一条「按班级发布」的已发布成绩
            with app.app_context():
                from app.db import execute, query_one
                from app.utils import now_iso
                execute("INSERT INTO grades (title, scope_type, status, sent_at, header_json, created_at)"
                        " VALUES ('期中', 'class', 'published', ?, '[\"姓名\"]', ?)",
                        (now_iso(), now_iso()))
                gid = query_one("SELECT MAX(id) AS i FROM grades")["i"]
                execute("INSERT INTO grade_scope_targets (grade_id, target_type, target_id)"
                        " VALUES (?, 'class', '高一(1)班')", (gid,))
                execute("INSERT INTO grade_rows (grade_id, student_id, row_json, match_status)"
                        " VALUES (?, '2023001', '[\"张三\"]', 'matched')", (gid,))

            # 装一个带 grades.read 的插件
            py = '''
from flask import Flask
def create_app(ctx):
    app = Flask(__name__)
    @app.get("/g")
    def g():
        return {"rows": ctx.grades.list(class_name="高一(1)班")}
    return app
'''
            r = install_zip(client, csrf, make_zip(tmp, "gplug", "1.0", py,
                                                   {"permissions": ["grades.read"]}))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            from app.plugins import get_registry
            h = get_registry().get("gplug")
            rows = h.ctx.grades.list(class_name="高一(1)班")
            detail = (f"库里有一条 scope_type='class'、target=高一(1)班 的已发布成绩；"
                      f"ctx.grades.list(class_name='高一(1)班') 返回 {len(rows)} 条（期望 1）。"
                      f"SDK 只比对 target_type='student' 的目标，班级型目标被漏掉")
            check("H5 ctx.grades.list(class_name=) 应包含班级型 scope 的成绩", len(rows) == 1, detail)


# ============================================================
# H6: ctx.files.list / grades.list 的 limit 在过滤之前生效
# ============================================================
def h6_limit_before_filter():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            client.post("/api/students", json={"id": "2023001", "name": "张三",
                                               "class_name": "高一(1)班", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            client.post("/api/students", json={"id": "2023002", "name": "李四",
                                               "class_name": "高一(2)班", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            with app.app_context():
                from app.db import execute
                from app.utils import new_id, now_iso
                # 10 份给 2 班（较新），1 份给 1 班（最旧）
                for i in range(10):
                    fid = new_id()
                    execute("INSERT INTO files (id, kind, title, fmt_key, size, scope_type,"
                            " status, sent_at, created_at) VALUES (?,'file',?,'pdf',1,'class',"
                            "'published',?,?)",
                            (fid, f"二班{i}", f"2025-01-{20 - i:02d} 10:00:00", now_iso()))
                    execute("INSERT INTO file_scope_targets (file_id, target_type, target_id)"
                            " VALUES (?, 'class', '高一(2)班')", (fid,))
                fid = new_id()
                execute("INSERT INTO files (id, kind, title, fmt_key, size, scope_type,"
                        " status, sent_at, created_at) VALUES (?,'file','一班卷','pdf',1,'class',"
                        "'published','2024-01-01 10:00:00',?)", (fid, now_iso()))
                execute("INSERT INTO file_scope_targets (file_id, target_type, target_id)"
                        " VALUES (?, 'class', '高一(1)班')", (fid,))

            py = '''
from flask import Flask
def create_app(ctx):
    app = Flask(__name__)
    @app.get("/f")
    def f():
        return {"rows": [r["title"] for r in ctx.files.list(class_name="高一(1)班", limit=5)]}
    return app
'''
            r = install_zip(client, csrf, make_zip(tmp, "fplug", "1.0", py,
                                                   {"permissions": ["files.read"]}))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            from app.plugins import get_registry
            h = get_registry().get("fplug")
            rows = h.ctx.files.list(class_name="高一(1)班", limit=5)
            detail = (f"1 班有 1 份文件、2 班有 10 份更新文件；"
                      f"ctx.files.list(class_name='高一(1)班', limit=5) 返回 {len(rows)} 条"
                      f"（期望 1）。SQL 先 LIMIT 5 再按班级过滤，班级文件被截断掉")
            check("H6 ctx.files.list 应先按 class_name 过滤再应用 limit", len(rows) == 1, detail)


# ============================================================
# H7: 管控项「清空」写入空串而非删除键，默认值无法恢复
# ============================================================
def h7_control_clear_semantics():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            py = '''
from flask import Flask
def create_app(ctx):
    app = Flask(__name__)
    @app.get("/v")
    def v():
        return {"v": ctx.settings.get("feature_on", "DEFAULT")}
    return app
'''
            manifest_extra = {"controls": [
                {"key": "feature_on", "label": "开关", "type": "bool", "default": True}]}
            r = install_zip(client, csrf, make_zip(tmp, "cplug", "1.0", py, manifest_extra))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            from app.plugins import get_registry
            h = get_registry().get("cplug")
            # 不传 default：键不存在时应回落到 manifest 声明的 default（True）
            before = h.ctx.settings.get("feature_on")
            # 教师点「清空」
            r = client.put("/api/plugins/controls", json={
                "pid": "cplug", "key": "feature_on", "clear": True, "_csrf": csrf},
                headers={"X-CSRF-Token": csrf})
            after = h.ctx.settings.get("feature_on")
            # 显式传 default 时以调用方为准（不能被 manifest default 覆盖）
            explicit = h.ctx.settings.get("feature_on", "CALLER")
            detail = (f"manifest default=true；清空前={before!r}；"
                      f"PUT clear=true 后 ctx.settings.get('feature_on')={after!r}"
                      f"（期望 True，即回落 manifest 默认值）、"
                      f"get('feature_on','CALLER')={explicit!r}（期望 'CALLER'，尊重调用方）"
                      f"；接口返回={r.get_data(as_text=True)[:120]}")
            check("H7 管控项「清空」应删除键以恢复 manifest 默认值",
                  after is True and explicit == "CALLER", detail)


# ============================================================
# H8: ctx.jobs.submit(timeout=) 参数被完全忽略
# ============================================================
def h8_jobs_timeout_ignored():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            py = '''
import time
from flask import Flask
def create_app(ctx):
    app = Flask(__name__)
    @app.get("/slow")
    def slow():
        def work():
            time.sleep(1.2)
            return "done"
        jid = ctx.jobs.submit(work, title="slow", timeout=1)
        return {"jid": jid}
    @app.get("/st/<jid>")
    def st(jid):
        return ctx.jobs.status(jid) or {}
    return app
'''
            r = install_zip(client, csrf, make_zip(tmp, "tplug", "1.0", py))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            from app.plugins import get_registry
            h = get_registry().get("tplug")
            jid = h.ctx.jobs.submit(lambda: __import__("time").sleep(1.2), title="slow", timeout=1)
            import time
            time.sleep(1.8)
            st = h.ctx.jobs.status(jid)
            state = st["state"]
            keys = sorted(st.keys())
            detail = (f"submit(timeout=1) 跑 1.2 秒后 state={state!r}，status 字段={keys}。"
                      f"手册 §6.14 称「timeout 参数只标注状态」——但代码里没有任何 timeout 状态，"
                      f"参数被完全丢弃，任务跑完仍是 done")
            check("H8 ctx.jobs.submit(timeout=) 应至少把状态标为 timeout", state == "timeout", detail)


# ============================================================
# H9: ZIP 炸弹 —— 总量上限只校验声明值，不校验实际写入字节
# ============================================================
def h9_zip_bomb_total():
    from app.plugins.loader import _extract_zip, PluginError
    from app.plugins import manifest as mf
    with tempfile.TemporaryDirectory() as tmp:
        zpath = os.path.join(tmp, "bomb.zip")
        # 造一个 声明 file_size 很小、实际解压很大的条目
        # 用 zipfile 正常写，file_size 就是真实值；这里改为直接篡改中央目录做不到，
        # 因此退一步验证：多个条目各自 < MAX_ENTRY_BYTES，累计远超 MAX_TOTAL_BYTES 时
        # 声明值检查能否拦住。
        payload = b"0" * (4 * 1024 * 1024)  # 4MB，压缩后极小
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            for i in range(80):   # 80 × 4MB = 320MB > MAX_TOTAL_BYTES(256MB)
                zf.writestr(f"f{i}.bin", payload)
        dest = os.path.join(tmp, "out")
        try:
            _extract_zip(__import__("pathlib").Path(zpath), __import__("pathlib").Path(dest))
            caught = False
            err = ""
        except PluginError as exc:
            caught = True
            err = str(exc)
        detail = (f"80 个 4MB 条目（声明总量 320MB > 上限 256MB）→ "
                  f"{'被拦截：' + err if caught else '未被拦截，全部解压'}。"
                  f"期望拦截")
        check("H9 声明总量超限应被拦截", caught, detail)

        # 再验证「实际写入字节」是否被累计校验：把 MAX_TOTAL_BYTES 调到很小，
        # 声明值与实际值一致时当然能拦；关键是声明值被篡改的情形。
        # 这里检查 _extract_zip 是否存在「写入期累计字节」校验。
        import inspect
        src = inspect.getsource(_extract_zip)
        has_running_total = ("written_total" in src or "total_written" in src
                             or "accum" in src)
        detail2 = ("_extract_zip 源码中不存在写入期累计字节校验（只有 infolist 声明值之和 + "
                   "单条目 MAX_ENTRY_BYTES）。恶意 ZIP 可篡改 file_size 声明，"
                   "2000 条目 × 32MB ≈ 64GB 落盘，绕过 256MB 总量上限")
        check("H9b 解压期应有累计字节校验（防篡改 file_size 的 ZIP 炸弹）",
              has_running_total, detail2)


# ============================================================
# H10: 插件卸载并连数据删除后重装，日志 handler 仍指向已删除文件
# ============================================================
def h10_logger_stale_handler():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            py = '''
from flask import Flask
def create_app(ctx):
    app = Flask(__name__)
    ctx.log("hello from v1")
    @app.get("/")
    def index():
        ctx.log("request hit")
        return "ok"
    return app
'''
            r = install_zip(client, csrf, make_zip(tmp, "logplug", "1.0", py))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            log1 = os.path.join(data_dir, "plugins", "logplug", "logs", "plugin.log")
            size1 = os.path.getsize(log1) if os.path.exists(log1) else -1

            # 卸载并连数据一起删
            r = client.post("/api/plugins/logplug/uninstall",
                            json={"purge_data": True, "confirm": "logplug", "_csrf": csrf},
                            headers={"X-CSRF-Token": csrf})
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            dir_gone = not os.path.exists(os.path.join(data_dir, "plugins", "logplug"))

            # 重装
            r = install_zip(client, csrf, make_zip(tmp, "logplug", "1.0", py))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            size2 = os.path.getsize(log1) if os.path.exists(log1) else -1

            import logging
            lg = logging.getLogger("essay.plugin.logplug")
            handler_files = [getattr(h, "baseFilename", "?") for h in lg.handlers]

            detail = (f"首次安装日志 {size1} 字节；卸载+purge 后插件目录已删={dir_gone}；"
                      f"重装后 plugin.log 大小={size2}（期望 > 0）。"
                      f"logger handlers 仍指向={handler_files}——"
                      f"_make_logger 用 `if not logger.handlers` 复用旧 handler，"
                      f"新日志写进已 unlink 的 inode，教师端「日志」页永远为空")
            check("H10 卸载重装后插件日志应能正常写入", size2 > 0, detail)


# ============================================================
# H11: ctx.files.text() / grades.rows() 不过滤 status
# ============================================================
def h11_status_filter_bypass():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            with app.app_context():
                from app.db import execute, query_one
                from app.utils import new_id, now_iso
                fid = new_id()
                fpath = os.path.join(data_dir, "files", fid + ".txt")
                os.makedirs(os.path.dirname(fpath), exist_ok=True)
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write("已删除文件的正文")
                execute("INSERT INTO files (id, kind, title, fmt_key, size, storage_path,"
                        " preview_status, scope_type, status, sent_at, created_at)"
                        " VALUES (?,'file','已撤回','txt',10,?,'none','grade','deleted',?,?)",
                        (fid, fpath, now_iso(), now_iso()))
                execute("INSERT INTO grades (title, scope_type, status, sent_at, header_json, created_at)"
                        " VALUES ('草稿成绩','grade','draft',?,'[\"姓名\"]',?)",
                        (now_iso(), now_iso()))
                gid = query_one("SELECT MAX(id) AS i FROM grades")["i"]
                execute("INSERT INTO grade_rows (grade_id, student_id, row_json, match_status)"
                        " VALUES (?, '2023001', '[\"张三\"]', 'matched')", (gid,))

            py = '''
from flask import Flask
def create_app(ctx):
    app = Flask(__name__)
    @app.get("/probe")
    def probe():
        return {"deleted_text": ctx.files.text("%s"),
                "draft_rows": ctx.grades.rows(%d)}
    return app
''' % (fid, gid)
            r = install_zip(client, csrf, make_zip(tmp, "splug", "1.0", py,
                                                   {"permissions": ["files.read", "grades.read"]}))
            assert r.status_code == 200, r.get_data(as_text=True)[:300]
            from app.plugins import get_registry
            h = get_registry().get("splug")
            txt = h.ctx.files.text(fid)
            rows = h.ctx.grades.rows(gid)
            detail = (f"status='deleted' 的文件，ctx.files.text() 返回 {txt!r}（期望 ''）；"
                      f"status='draft' 的成绩，ctx.grades.rows() 返回 {len(rows)} 行（期望 0）。"
                      f"list() 都按 status='published' 过滤，text()/rows() 没有任何 status 过滤，"
                      f"插件可读到已撤回/草稿数据")
            check("H11 files.text()/grades.rows() 应与 list() 同样过滤 status",
                  txt == "" and len(rows) == 0, detail)


# ============================================================
# H12: 版本号语义相等（1.0 vs 1.0.0）绕过降级保护
# ============================================================
def h12_semver_equal_downgrade():
    from app.plugins.loader import compare_versions
    a = compare_versions("1.0", "1.0.0")
    b = compare_versions("1.0.0", "1.0")
    detail = (f"compare_versions('1.0','1.0.0')={a!r}，compare_versions('1.0.0','1.0')={b!r}。"
              f"PEP440 下两者相等，因此从 1.0.0 换到 1.0 被判成 'new'（升级），"
              f"降级保护形同虚设，且 versions/ 下会同时存在两个等价版本目录")
    check("H12 语义相等的版本号应判为 same 而非绕过降级保护",
          a == "same" and b == "same", detail)


def main():
    tests = [
        h1_event_leak_on_upgrade, h2_job_pool_leak, h3_install_nonpluginerror_residue,
        h4_notify_link_traversal, h5_grades_class_filter, h6_limit_before_filter,
        h7_control_clear_semantics, h8_jobs_timeout_ignored, h9_zip_bomb_total,
        h10_logger_stale_handler, h11_status_filter_bypass, h12_semver_equal_downgrade,
    ]
    for t in tests:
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
    for name, ok, detail in fails:
        print(f"  ✗ {name}\n      {detail}")


if __name__ == "__main__":
    main()
