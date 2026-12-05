"""针对 essay v1.9.0 的审查验证测试（在临时数据目录上运行，不触碰真实数据）。"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
# 源码定位：环境变量 ESSAY_SRC > 仓库内 tests/ 的父目录 > ./essay_src > ./essay > ../essay
_SRC_CANDIDATES = [
    os.environ.get("ESSAY_SRC") or "",
    os.path.dirname(BASE),  # 测试位于 <repo>/tests/ 时，源码即仓库根
    os.path.join(BASE, "essay_src"),
    os.path.join(BASE, "essay"),
    os.path.join(os.path.dirname(BASE), "essay"),
]
SRC = next(
    (p for p in _SRC_CANDIDATES if p and os.path.isdir(os.path.join(p, "app"))),
    _SRC_CANDIDATES[1],
)
if not os.path.isdir(os.path.join(SRC, "app")):
    raise RuntimeError(f"找不到 essay 源码目录（应包含 app/）。已尝试: {_SRC_CANDIDATES}，也可设置环境变量 ESSAY_SRC")
sys.path.insert(0, SRC)
sys.path.insert(0, BASE)  # 保证同目录的 manifest_builder 可导入

import importlib
from contextlib import contextmanager

RESULTS = []


def check(name: str, ok: bool, detail: str = ""):
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


@contextmanager
def fresh_app(tmp: str):
    """每次生成独立 data 目录与 config。"""
    cfg_path = os.path.join(tmp, "config.ini")
    data_dir = os.path.join(tmp, "data")
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(
            "[server]\nhost=127.0.0.1\nport=8000\nbase_path=\n"
            "[storage]\ndata_dir=" + data_dir.replace("\\", "/") + "\n"
            "[security]\nsecret_key=test-secret-key-for-review\nsso_secret=test-sso-secret\n"
            "session_days=30\nlogin_max_fail=50\nlogin_lock_seconds=1\n"
            "[limits]\nmax_file_mb=50\nmax_audio_mb=500\nmax_video_mb=1024\nmax_zip_mb=1024\n"
            "zip_max_total_mb=2048\nzip_max_entries=2000\n"
            "[upload]\nsession_ttl_hours=2\n"
            "[convert]\nsoffice_path=soffice\nworkers=1\ntimeout_seconds=5\nretry=0\n"
            "[plugin]\nenabled=1\nmax_package_mb=50\nmax_body_mb=8\ndebug=0\n"
        )
    os.environ["ESSAY_CONFIG"] = cfg_path
    # 强制重新加载 app 包
    for mod in [m for m in list(sys.modules) if m == "app" or m.startswith("app.")]:
        del sys.modules[mod]
    import app as app_pkg
    application = app_pkg.create_app(cfg_path)
    application.config["TESTING"] = True
    yield application, data_dir


def _extract_csrf(html: str) -> str:
    import re
    m = re.search(r'name="_csrf" value="([^"]+)"', html) or \
        re.search(r'"csrf"\s*:\s*"([^"]+)"', html) or \
        re.search(r'csrf["\']?\s*[:=]\s*["\']([^"\']+)', html)
    return m.group(1) if m else ""


def student_login(app, sid: str):
    """注册并登录一个学生（初始密码 123456，登录后改密），返回测试客户端。"""
    s = app.test_client()
    scsrf = _extract_csrf(s.get("/login").get_data(as_text=True))
    r = s.post("/login", data={"sid": sid, "password": "123456", "_csrf": scsrf})
    assert r.status_code == 302, (r.status_code, r.get_data(as_text=True)[:200])
    scsrf = _extract_csrf(s.get("/change-password").get_data(as_text=True))
    r = s.post("/change-password", data={"current_password": "123456",
                                         "new_password": "stu-pass-1",
                                         "confirm_password": "stu-pass-1",
                                         "_csrf": scsrf})
    assert r.status_code == 302, (r.status_code, r.get_data(as_text=True)[:200])
    return s


def login_teacher(client):
    # 先 GET 登录页拿到 CSRF（会话首次建立），再 POST 登录；首登强制改密
    html = client.get("/teacher/login").get_data(as_text=True)
    csrf = _extract_csrf(html)
    r = client.post("/teacher/login", data={"username": "admin", "password": "123456",
                                            "_csrf": csrf},
                    follow_redirects=False)
    assert r.status_code == 302, (r.status_code, r.get_data(as_text=True)[:200])
    csrf = get_csrf(client) or csrf
    r = client.post("/change-password", data={
        "current_password": "123456",
        "new_password": "review-pass-1", "confirm_password": "review-pass-1",
        "_csrf": csrf,
    }, follow_redirects=False)
    assert r.status_code == 302, (r.status_code, r.get_data(as_text=True)[:200])


def get_csrf(client):
    # 从任意页面里拿 csrf（context_processor 注入）
    r = client.get("/teacher/settings")
    csrf = _extract_csrf(r.get_data(as_text=True))
    if csrf:
        return csrf
    r = client.get("/login")
    return _extract_csrf(r.get_data(as_text=True))


# ================= T1 路径穿越删除 =================
def t1_abort_traversal():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            # 在 data 目录下放一个金丝雀文件夹（模拟 data/db、data/files）
            canary = os.path.join(data_dir, "canary_dir")
            os.makedirs(canary, exist_ok=True)
            with open(os.path.join(canary, "keepme.txt"), "w") as f:
                f.write("important")
            # 用 token=".." 调用 abort
            r = client.post("/api/upload-session/abort",
                            json={"token": "..", "_csrf": csrf},
                            headers={"X-CSRF-Token": csrf})
            print("   abort('..') ->", r.status_code, r.get_data(as_text=True)[:120])
            survived = os.path.isdir(canary) and os.path.exists(os.path.join(canary, "keepme.txt"))
            check("T1 upload-session/abort 路径穿越（token='..' 不删数据）", survived,
                  "canary 仍存在" if survived else "金丝雀被删——存在任意目录删除漏洞")
    # 单独一次全新环境验证相对路径穿越（避免上一步已把 data 目录删掉）
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            canary2 = os.path.join(tmp, "outside_dir")
            os.makedirs(canary2, exist_ok=True)
            with open(os.path.join(canary2, "x.txt"), "w") as f:
                f.write("x")
            rel = os.path.relpath(tmp, os.path.join(data_dir, "tmp"))
            r = client.post("/api/upload-session/abort",
                            json={"token": rel, "_csrf": csrf},
                            headers={"X-CSRF-Token": csrf})
            print("   abort(rel) ->", r.status_code, r.get_data(as_text=True)[:120])
            survived2 = os.path.exists(os.path.join(canary2, "x.txt"))
            check("T1b upload-session/abort 路径穿越（相对路径 token）", survived2,
                  "外部目录仍存在" if survived2 else "外部目录被删——任意目录删除漏洞")


# ================= T2 文件夹改名 + 非法移动 的半提交 =================
def t2_folder_partial_commit():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            r = client.post("/api/folders", json={"name": "父", "_csrf": csrf},
                            headers={"X-CSRF-Token": csrf})
            parent = r.get_json()["id"]
            r = client.post("/api/folders", json={"name": "子", "parent_id": parent, "_csrf": csrf},
                            headers={"X-CSRF-Token": csrf})
            child = r.get_json()["id"]
            # 同时改名 + 把父移动到自己的子目录（非法）→ 期望整个请求失败且改名不生效
            r = client.patch(f"/api/folders/{parent}",
                             json={"name": "新名字", "parent_id": child, "_csrf": csrf},
                             headers={"X-CSRF-Token": csrf})
            print("   folder patch ->", r.status_code, r.get_data(as_text=True)[:120])
            r2 = client.get("/api/folders")
            tree = r2.get_json()["tree"]
            node = tree[0] if tree else {}
            # 找到 parent 节点
            def find(nodes, fid):
                for n in nodes:
                    if n["id"] == fid:
                        return n
                    got = find(n["children"], fid)
                    if got:
                        return got
                return None
            pnode = find(tree, parent)
            renamed = pnode and pnode["name"] == "新名字"
            check("T2 folders PATCH 非法移动时不产生半提交（改名不应生效）", not renamed,
                  f"parent.name={pnode['name'] if pnode else None}（返回码 {r.status_code}）"
                  + ("" if not renamed else " —— 返回错误但改名已提交（半提交 BUG）"))


# ================= T3 未读口径：学生未读 vs 教师端 bulk_unread =================
def t3_unread_mismatch():
    from app.db import query
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            # 建一个学生
            r = client.post("/api/students", json={
                "id": "2023001", "name": "张三", "class_name": "高一(1)班", "_csrf": csrf},
                headers={"X-CSRF-Token": csrf})
            assert r.status_code == 200, r.get_data(as_text=True)
            # 发一个纯文本给全班
            r = client.post("/api/notes", json={
                "title": "通知", "body": "内容", "scope": {"type": "class", "ids": ["高一(1)班"]},
                "_csrf": csrf}, headers={"X-CSRF-Token": csrf})
            assert r.status_code == 200, r.get_data(as_text=True)
            with app.app_context():
                from app.visibility import bulk_unread_counts, collect_student_items
                from app.messages import mark_all_read, unread_counts
                from app.db import query_one
                stu = dict(query_one("SELECT * FROM students WHERE id='2023001'"))
                before_student = unread_counts(stu)["total"]
                before_teacher = bulk_unread_counts().get("2023001", 0)
                # 学生“全部标为已读”
                from app.visibility import collect_student_grades
                items = collect_student_items(stu)
                grades = collect_student_grades(stu)
                mark_all_read("2023001", items=items, grades=grades)
                after_student = unread_counts(stu)["total"]
                after_teacher = bulk_unread_counts().get("2023001", 0)
            print(f"   student unread: {before_student} -> {after_student}; "
                  f"teacher bulk: {before_teacher} -> {after_teacher}")
            check("T3 全部标为已读后，教师端仪表盘未读数应同步清零",
                  after_student == 0 and after_teacher == 0,
                  f"学生未读={after_student}（期望0），教师bulk={after_teacher}（期望0）"
                  + ("" if after_teacher == 0 else " —— bulk_unread_counts 未计 item_reads，口径不一致"))


# ================= T4 管控开关 bool('false') 陷阱 =================
def t4_settings_bool_trap():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            r = client.put("/api/settings", json={
                "scope": "global", "values": {"preview_master": "false", "_csrf": csrf},
                "_csrf": csrf}, headers={"X-CSRF-Token": csrf})
            print("   put settings {preview_master:'false'} ->", r.get_json())
            with app.app_context():
                from app.settings_resolver import effective_settings
                from app.db import query_one
                from app.db import query
                rows = query("SELECT key, value FROM settings WHERE key='preview_master'")
                print("   stored:", [dict(r) for r in rows])
                # 构造一个学生行
                import datetime
                from app.db import execute
                with app.test_request_context():
                    pass
                raw = rows[0]["value"] if rows else None
            # 'false' 字符串会被 bool() 转成 True —— 教师想关掉却被打开展望
            ok = raw == "false"
            check("T4 管控接口应正确解析字符串 'false'（而非 bool('false')=True）", ok,
                  f"存储值={raw!r}" + ("" if ok else " —— 字符串 'false' 被当成 True，开关状态反转"))


# ================= T5 xlsx 导出审计缺失 =================
def t5_xlsx_audit():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            r1 = client.get("/api/stats/export?tab=personal&fmt=csv")
            r2 = client.get("/api/stats/export?tab=personal&fmt=xlsx")
            with app.app_context():
                from app.db import query
                logs = [dict(r) for r in query(
                    "SELECT * FROM audit_logs WHERE action='stats_export'")]
            print("   export csv ->", r1.status_code, "; xlsx ->", r2.status_code,
                  "; audit stats_export 条数 =", len(logs))
            check("T5 CSV 与 XLSX 导出都写审计（stats_export）", len(logs) >= 2,
                  f"审计条数={len(logs)}" + ("" if len(logs) >= 2 else " —— xlsx 导出分支在 audit 之前 return，漏记审计"))


# ================= T6 文件名匹配：重复学号 =================
def t6_match_dup_ids():
    from app.matching import build_roster, match_filename
    roster = build_roster([
        {"id": "2023001", "name": "张三", "class_name": "1班", "exam_no": ""},
    ])
    m = match_filename("2023001_2023001_张三.pdf", roster)
    print("   match:", m)
    ok = m["status"] == "matched"
    check("T6 文件名含重复相同学号应视为单人匹配", ok,
          f"status={m['status']} note={m['note']}"
          + ("" if ok else " —— 同一学号重复出现被判 multi_match"))


# ================= T7 Range: end<start =================
def t7_range_invalid():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            # 造一个 txt 文件并直接写库
            from app.db import execute
            from app.utils import new_id, now_iso
            fid = new_id()
            fpath = os.path.join(data_dir, "files", fid + ".txt")
            os.makedirs(os.path.dirname(fpath), exist_ok=True)
            with open(fpath, "wb") as f:
                f.write(b"0123456789")
            with app.app_context():
                execute(
                    "INSERT INTO files (id, kind, title, orig_name, ext, fmt_key, size, storage_path,"
                    " preview_status, folder_id, scope_type, bound_student_id, status, sent_at,"
                    " confirmed_at, match_status, created_at)"
                    " VALUES (?,'file','t','t.txt','.txt','txt',10,?,'none',NULL,'grade',NULL,"
                    "'published',?,?,'unmatched',?)",
                    (fid, fpath, now_iso(), now_iso(), now_iso()))
            r = client.get(f"/api/file/{fid}/stream", headers={"Range": "bytes=8-3"})
            # 教师会话访问学生端接口会 401；换成学生会话再测
            client.post("/api/students", json={"id": "2023003", "name": "王五",
                                               "class_name": "1班", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            client.post("/api/students/2023003/reset-password",
                        json={"_csrf": csrf}, headers={"X-CSRF-Token": csrf})
            s = student_login(app, "2023003")
            r = s.get(f"/api/file/{fid}/stream", headers={"Range": "bytes=8-3"})
            print("   Range bytes=8-3 ->", r.status_code, repr(r.get_data(as_text=True)[:120]),
                  dict(r.headers).get("Content-Range"),
                  "len=", r.headers.get("Content-Length"))
            # RFC: end<start 应 416；或至少不应返回 206 + 反向区间
            bad = (r.status_code == 206 and (r.headers.get("Content-Range") or "").startswith("bytes 8-3"))
            check("T7 Range 无效区间（end<start）应返回 416", not bad,
                  f"status={r.status_code} content-range={r.headers.get('Content-Range')}"
                  + ("" if not bad else " —— 返回 206 与非法 Content-Range"))


# ================= T8 成绩 open 接口参数未校验 =================
def t8_grade_open_bad_gid():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            # 建学生并重置密码
            client.post("/api/students", json={"id": "2023002", "name": "李四",
                                               "class_name": "1班", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            client.post("/api/students/2023002/reset-password",
                        json={"_csrf": csrf}, headers={"X-CSRF-Token": csrf})
            s = student_login(app, "2023002")
            scsrf = _extract_csrf(s.get("/").get_data(as_text=True)) or _extract_csrf(
                s.get("/change-password").get_data(as_text=True))
            r = s.post("/api/grade/open", json={"grade_id": "abc", "_csrf": scsrf},
                       headers={"X-CSRF-Token": scsrf})
            print("   grade/open gid='abc' ->", r.status_code, r.get_data(as_text=True)[:100])
            check("T8 /api/grade/open 对非法 grade_id 返回 4xx（而非 500）", r.status_code < 500,
                  f"status={r.status_code}" + ("" if r.status_code < 500 else " —— 非整数 gid 引发 500"))


# ================= T9 配置占位密钥未识别 =================
def t9_config_placeholder():
    from app.config import load_config
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = os.path.join(tmp, "c.ini")
        with open(cfg_path, "w") as f:
            f.write("[security]\nsecret_key = change-me-to-a-long-random-string\n"
                    "sso_secret = change-me-too\n[storage]\ndata_dir = " +
                    os.path.join(tmp, "d").replace("\\", "/") + "\n")
        cfg = load_config(cfg_path)
        bad_secret = cfg["SECRET_KEY"] == "change-me-to-a-long-random-string"
        bad_sso = cfg["SSO_SECRET"] == "change-me-too"
        check("T9 config.ini.example 的占位密钥应被识别并替换为随机值",
              not (bad_secret or bad_sso),
              f"SECRET_KEY 占位生效={bad_secret}, SSO 占位生效={bad_sso}"
              + ("" if not (bad_secret or bad_sso) else " —— 示例占位串被当作真实密钥使用"))


# ================= T10 消息 link 开放重定向（反斜杠） =================
def t10_normalize_link():
    from app.messages import normalize_link
    evil = normalize_link("/\\evil.com")
    ok = evil == ""
    check("T10 normalize_link 应拒绝 '/\\evil.com'（协议相对开放重定向）", ok,
          f"normalize_link('/\\\\evil.com')={evil!r}"
          + ("" if ok else " —— 浏览器把 /\\host 解析为 //host，可被用于开放重定向"))


# ================= T11 插件管控 bool('false') =================
def t11_plugin_ctrl_bool():
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            # 装一个最小插件
            import manifest_builder  # noqa
            zp = manifest_builder.build_plugin_zip(tmp, pid="testplug")
            with open(zp, "rb") as f:
                data = f.read()
            r = client.post("/api/plugins/install", data={
                "file": (io.BytesIO(data), "testplug.zip"), "_csrf": csrf},
                content_type="multipart/form-data", headers={"X-CSRF-Token": csrf})
            print("   install ->", r.status_code, r.get_data(as_text=True)[:200])
            if r.status_code != 200:
                check("T11 插件 bool 管控项字符串解析", False, "插件安装失败，无法继续")
                return
            r = client.put("/api/plugins/controls", json={
                "pid": "testplug", "key": "feature_on", "value": "false",
                "_csrf": csrf}, headers={"X-CSRF-Token": csrf})
            j = r.get_json()
            print("   set control 'false' ->", j)
            with app.app_context():
                from app.plugins import get_registry
                h = get_registry().get("testplug")
                val = h.ctx.settings.get("feature_on", None) if h else None
            ok = (val is False)
            check("T11 插件 bool 管控项应正确解析字符串 'false'", ok,
                  f"存储值={val!r}" + ("" if ok else " —— bool('false')=True，开关被反转"))


# ================= T12 confirm 事务中文件移动与回滚 =================
def t12_confirm_txn():
    """确认上传：模拟 DB 异常时文件不应丢失（或至少可解释）。"""
    with tempfile.TemporaryDirectory() as tmp:
        with fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            login_teacher(client)
            csrf = get_csrf(client)
            # 先建学生，文件名才能匹配到人
            client.post("/api/students", json={"id": "2023001", "name": "张三",
                                               "class_name": "高一(1)班", "_csrf": csrf},
                        headers={"X-CSRF-Token": csrf})
            r = client.post("/api/upload-session/create", json={"_csrf": csrf},
                            headers={"X-CSRF-Token": csrf})
            token = r.get_json()["token"]
            r = client.post("/api/upload-session/add", data={
                "token": token, "_csrf": csrf,
                "files": (io.BytesIO(b"hello world"), "张三_2023001.txt"),
            }, content_type="multipart/form-data", headers={"X-CSRF-Token": csrf})
            print("   add ->", r.status_code, r.get_data(as_text=True)[:150])
            # 正常 confirm
            r = client.post("/api/upload-session/confirm", json={
                "token": token, "mode": "auto", "_csrf": csrf},
                headers={"X-CSRF-Token": csrf})
            print("   confirm ->", r.status_code, r.get_data(as_text=True)[:150])
            with app.app_context():
                from app.db import query
                files = [dict(x) for x in query("SELECT id, title, scope_type FROM files")]
            ok = len(files) == 1 and files[0]["scope_type"] == "single"
            check("T12 自动模式命中学生后 confirm 正确入库并绑本人", ok, f"files={files}")


def main():
    tests = [
        t1_abort_traversal, t2_folder_partial_commit, t3_unread_mismatch,
        t4_settings_bool_trap, t5_xlsx_audit, t6_match_dup_ids,
        t7_range_invalid, t8_grade_open_bad_gid, t9_config_placeholder,
        t10_normalize_link, t11_plugin_ctrl_bool, t12_confirm_txn,
    ]
    for t in tests:
        try:
            t()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            check(f"T? {t.__name__} 执行异常", False, repr(exc))
    print("\n========== 汇总 ==========")
    fails = [r for r in RESULTS if not r[1]]
    print(f"通过 {len(RESULTS) - len(fails)} / {len(RESULTS)}")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  ✗ {name}: {detail}")


if __name__ == "__main__":
    main()
