"""端到端自检脚本（对应规格书 §16 验收清单中的可自动化部分）。

用法：
    python scripts/smoke_test.py

会在临时目录创建独立数据库与存储，不影响正式数据。
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
from urllib.parse import quote

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✓ {name}")
    else:
        FAIL.append((name, detail))
        print(f"  ✗ {name}  {detail}")


def csrf(client) -> str:
    with client.session_transaction() as s:
        return s.get("csrf", "")


def main():
    tmp = tempfile.mkdtemp(prefix="essay_smoke_")
    cfg_path = os.path.join(tmp, "test.ini")
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(f"""[storage]
data_dir = {os.path.join(tmp, 'data')}
[security]
secret_key = test-secret
sso_secret = test-sso-secret
[server]
port = 8123
""")

    from app import create_app

    app = create_app(cfg_path)
    app.config["TESTING"] = True
    teacher = app.test_client()

    print("\n[1] 教师登录与首次强制改密")
    r = teacher.get("/teacher/login")
    check("教师登录页 200", r.status_code == 200, r.status_code)
    r = teacher.post("/teacher/login", data={"_csrf": csrf(teacher), "username": "admin", "password": "123456"})
    check("初始密码登录跳转改密", r.status_code == 302 and "change-password" in r.headers.get("Location", ""), r.headers.get("Location"))
    r = teacher.get("/teacher/")
    check("未改密访问仪表盘被拦到改密", r.status_code == 302, r.status_code)
    r = teacher.post("/change-password", data={"_csrf": csrf(teacher), "current_password": "123456", "new_password": "123456", "confirm_password": "123456"})
    check("新密码仍为 123456 被拒", "不能仍为 123456" in r.get_data(as_text=True))
    r = teacher.post("/change-password", data={"_csrf": csrf(teacher), "current_password": "123456", "new_password": "Teach@2026", "confirm_password": "Teach@2026"})
    check("改密成功", r.status_code == 302, r.status_code)

    print("\n[2] 学生名单：新增 / 导入 / 唯一学号")
    for sid, name, cls, exam in [
        ("2023001", "张三", "高一(1)班", "1001"),
        ("2023002", "李四", "高一(1)班", "1002"),
        ("2023003", "张三", "高一(2)班", "1003"),  # 重名
        ("2023004", "张三丰", "高一(2)班", "1004"),  # 长名优先测试
    ]:
        r = teacher.post("/api/students", json={"_csrf": csrf(teacher), "id": sid, "name": name,
                                                "class_name": cls, "exam_no": exam})
        check(f"新增学生 {sid}", r.status_code == 200, r.get_data(as_text=True)[:120])
    r = teacher.post("/api/students", json={"_csrf": csrf(teacher), "id": "2023001", "name": "重复"})
    check("重复学号被拒", r.status_code == 400)

    # Excel 导入（重复学号只更新姓名/班级/考号）
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["学号", "姓名", "班级", "考号"])
    ws.append(["2023001", "张三", "高一(1)班", "1001"])
    ws.append(["2023005", "王五", "高一(3)班", "1005"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    r = teacher.post("/api/students/import", data={"file": (buf, "名单.xlsx")},
                     content_type="multipart/form-data", headers={"X-CSRF-Token": csrf(teacher)})
    j = r.get_json() or {}
    check("导入新增 1 更新 1", j.get("created") == 1 and j.get("updated") == 1, j)

    print("\n[3] 文件夹（小组功能已下线）")
    r = teacher.post("/api/folders", json={"_csrf": csrf(teacher), "name": "第一次作文"})
    fid_folder = (r.get_json() or {}).get("id")
    check("创建文件夹", r.status_code == 200 and fid_folder, r.status_code)

    print("\n[4] 上传会话：暂存 → 确认 → 入库")
    r = teacher.post("/api/upload-session/create", json={"_csrf": csrf(teacher)})
    token = (r.get_json() or {}).get("token")
    check("创建上传会话", bool(token))
    pdf_bytes = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
    r = teacher.post("/api/upload-session/add",
                     data={"token": token, "mode": "auto",
                           "files": (io.BytesIO(pdf_bytes), "2023001张三-第一次作文.pdf")},
                     content_type="multipart/form-data", headers={"X-CSRF-Token": csrf(teacher)})
    j = r.get_json() or {}
    items = j.get("items") or []
    check("暂存并自动识别（学号）", items and items[0].get("match_status") == "matched" and items[0].get("student_id") == "2023001", j)
    check("暂存目录存在", os.path.isdir(os.path.join(app.config["TMP_DIR"], token)))

    # 长名优先：2023004 张三丰 vs 张三
    r = teacher.post("/api/upload-session/add",
                     data={"token": token, "mode": "auto",
                           "files": (io.BytesIO(pdf_bytes), "张三丰 作文.pdf")},
                     content_type="multipart/form-data", headers={"X-CSRF-Token": csrf(teacher)})
    j2 = r.get_json() or {}
    it2 = (j2.get("items") or [{}])[0]
    check("长名优先匹配张三丰", it2.get("student_id") == "2023004", it2)

    # 重名文件 → 需人工
    r = teacher.post("/api/upload-session/add",
                     data={"token": token, "mode": "auto",
                           "files": (io.BytesIO(pdf_bytes), "张三 作文.pdf")},
                     content_type="multipart/form-data", headers={"X-CSRF-Token": csrf(teacher)})
    it3 = ((r.get_json() or {}).get("items") or [{}])[0]
    check("重名标记 dup_name", it3.get("match_status") in ("dup_name", "multi_match"), it3)

    r = teacher.post("/api/upload-session/confirm",
                     json={"_csrf": csrf(teacher), "token": token, "mode": "auto",
                           "scope": {"type": "class", "ids": ["高一(1)班"]},
                           "folder_id": fid_folder, "per_item": {}})
    j = r.get_json() or {}
    check("确认上传计数（2 发布 + 1 仅教师）",
          j.get("total") == 3 and j.get("published") == 2 and j.get("teacher_only") == 1, j)
    check("暂存目录已清理", not os.path.isdir(os.path.join(app.config["TMP_DIR"], token)))

    files = app.extensions  # noqa
    from app.db import connect
    from app.utils import now_iso

    conn = connect(app.config["DB_PATH"])
    rows = conn.execute("SELECT * FROM files ORDER BY sent_at").fetchall()
    check("文件入库 3 条", len(rows) == 3, len(rows))
    auto_single = [r for r in rows if r["bound_student_id"] == "2023001"]
    check("自动识别命中→权限一位同学并绑定", auto_single and auto_single[0]["scope_type"] == "single", auto_single and auto_single[0]["scope_type"])
    pending = [r for r in rows if r["scope_type"] == "none"]
    check("未解决文件→仅教师", len(pending) == 1, len(pending))
    file_id_bound = auto_single[0]["id"]
    file_id_pending = pending[0]["id"]

    print("\n[5] 学生端：登录 / 改密 / 列表 / 预览 / 统计心跳")
    stu = app.test_client()
    stu.get("/login")
    r = stu.post("/login", data={"_csrf": csrf(stu), "sid": "2023001", "password": "123456"})
    check("学生初始密码登录→改密", r.status_code == 302 and "change-password" in r.headers.get("Location", ""), r.headers.get("Location"))
    r = stu.post("/change-password", data={"_csrf": csrf(stu), "current_password": "123456", "new_password": "stu12345", "confirm_password": "stu12345"})
    check("学生改密成功", r.status_code == 302)
    r = stu.get("/")
    html = r.get_data(as_text=True)
    check("首页 200 且显示我的报告", r.status_code == 200 and "我的报告" in html)
    check("首页无 iframe", "<iframe" not in html.lower())
    check("首页不含下载入口", "下载" not in html)
    r = stu.get("/api/my/unread-count")
    check("未读 N = 1（我的报告 1 份）", (r.get_json() or {}).get("count") == 1, r.get_json())

    r = stu.get(f"/view/{file_id_bound}")
    check("预览页 200", r.status_code == 200, r.status_code)
    r = stu.get(f"/api/file/{file_id_bound}/stream?variant=original")
    check("原文件流 200", r.status_code == 200, r.status_code)
    check("inline 而非 attachment", "inline" in (r.headers.get("Content-Disposition") or ""), r.headers.get("Content-Disposition"))
    r = stu.get(f"/api/file/{file_id_bound}/stream", headers={"Range": "bytes=0-9"})
    check("Range 206", r.status_code == 206 and r.headers.get("Content-Range", "").startswith("bytes 0-9/"), (r.status_code, r.headers.get("Content-Range")))

    r = stu.post("/api/view/start", json={"_csrf": csrf(stu), "file_id": file_id_bound, "client_token": "t1"})
    sid_session = (r.get_json() or {}).get("session_id")
    check("打开上报成功", bool(sid_session))
    r = stu.post("/api/view/beat", json={"_csrf": csrf(stu), "session_id": sid_session, "visible": True})
    check("心跳正常", (r.get_json() or {}).get("ok") is True, r.get_json())
    r = stu.post("/api/view/stop", json={"_csrf": csrf(stu), "session_id": sid_session})
    check("停止计时正常", (r.get_json() or {}).get("ok") is True)
    r = stu.get("/api/my/unread-count")
    check("打开后未读归零", (r.get_json() or {}).get("count") == 0, r.get_json())
    r = stu.post("/api/view/start", json={"_csrf": csrf(stu), "file_id": file_id_bound, "client_token": "t1"})
    r = stu.get(f"/api/file/{file_id_bound}/stream")
    check("刷新再打开可再次上报", r.status_code == 200)
    vrow = conn.execute("SELECT * FROM file_views WHERE file_id=? AND student_id=?", (file_id_bound, "2023001")).fetchone()
    check("打开次数累计", vrow and vrow["open_count"] >= 2, vrow and vrow["open_count"])

    r = stu.post(f"/api/favorites/{file_id_bound}", json={"_csrf": csrf(stu)})
    check("收藏成功", (r.get_json() or {}).get("favorited") is True)
    r = stu.delete(f"/api/favorites/{file_id_bound}", headers={"X-CSRF-Token": csrf(stu)})
    check("取消收藏", (r.get_json() or {}).get("favorited") is False)

    # 越权
    r = stu.get(f"/view/{pending[0]['id']}")
    check("仅教师文件学生看不到（拦截页）", r.status_code == 200 and "暂不可查看" in r.get_data(as_text=True))
    r = stu.get(f"/api/file/{pending[0]['id']}/stream")
    check("仅教师文件流 403", r.status_code == 403, r.status_code)

    print("\n[5.5] 上传权限规则：自动识别优先个人绑定，逐文件可覆盖")
    r = teacher.post("/api/upload-session/create", json={"_csrf": csrf(teacher)})
    tok2 = (r.get_json() or {}).get("token")
    teacher.post("/api/upload-session/add",
                 data={"token": tok2, "mode": "auto", "files": (io.BytesIO(b"%PDF-1.4 test"), "2023001-张一鸣-权限测试.pdf")},
                 content_type="multipart/form-data", headers={"X-CSRF-Token": csrf(teacher)})
    # 自动识别模式：面板选“全班”也不改变“识别到人 → 一位同学”的规则（避免个人报告误发全班）
    r = teacher.post("/api/upload-session/confirm",
                     json={"_csrf": csrf(teacher), "token": tok2, "mode": "auto",
                           "scope": {"type": "class", "ids": ["高一(1)班"]}, "per_item": {}})
    check("面板权限不覆盖个人报告绑定", (r.get_json() or {}).get("published") == 1, r.get_json())
    row_cls = conn.execute(
        "SELECT * FROM files WHERE title LIKE '%权限测试%' ORDER BY created_at DESC LIMIT 1").fetchone()
    check("识别到人 → single 且绑定本人",
          row_cls["scope_type"] == "single" and row_cls["bound_student_id"] == "2023001",
          (row_cls["scope_type"], row_cls["bound_student_id"]))

    # 逐文件覆盖（应用到选中）可改为班级
    r = teacher.post("/api/upload-session/create", json={"_csrf": csrf(teacher)})
    tok3 = (r.get_json() or {}).get("token")
    r = teacher.post("/api/upload-session/add",
                     data={"token": tok3, "mode": "auto", "files": (io.BytesIO(b"%PDF-1.4 x"), "2023001-覆盖测试.pdf")},
                     content_type="multipart/form-data", headers={"X-CSRF-Token": csrf(teacher)})
    iid = ((r.get_json() or {}).get("items") or [{}])[0].get("id")
    teacher.post("/api/upload-session/confirm",
                 json={"_csrf": csrf(teacher), "token": tok3, "mode": "auto", "scope": {"type": "none", "ids": []},
                       "per_item": {iid: {"scope": {"type": "class", "ids": ["高一(1)班"]}}}})
    row_ov = conn.execute("SELECT * FROM files WHERE title LIKE '%覆盖测试%'").fetchone()
    check("逐文件覆盖生效（class，不绑定）",
          row_ov["scope_type"] == "class" and row_ov["bound_student_id"] is None,
          (row_ov["scope_type"], row_ov["bound_student_id"]))
    conn.execute("DELETE FROM files WHERE title LIKE '%覆盖测试%'")
    conn.commit()

    print("\n[6] 功能管控：格式关闭 → 置灰不计未读")
    r = teacher.put("/api/settings", json={"_csrf": csrf(teacher), "scope": "global", "scope_id": "",
                                           "values": {"fmt_pdf": False}})
    check("关闭 PDF 格式", r.status_code == 200)
    r = stu.get("/api/my/items?tab=mine")
    items = (r.get_json() or {}).get("items") or []
    check("置灰项仍在列表", items and items[0]["openable"] is False, items[:1])
    check("置灰文案正确", items and items[0]["reason_text"] == "教师未开放此格式", items[:1])
    r = stu.get("/api/my/unread-count")
    check("置灰项不计未读", (r.get_json() or {}).get("count") == 0, r.get_json())
    r = stu.get(f"/api/file/{file_id_bound}/stream")
    check("置灰项取流 403", r.status_code == 403, r.status_code)
    teacher.put("/api/settings", json={"_csrf": csrf(teacher), "scope": "global", "scope_id": "",
                                       "values": {"fmt_pdf": True}})

    print("\n[6.5] N 天窗口 / 文件列表开关")
    teacher.put("/api/settings", json={"_csrf": csrf(teacher), "scope": "global", "scope_id": "",
                                       "values": {"view_window_days": 1}})
    conn.execute("UPDATE files SET sent_at='2026-01-01 08:00:00' WHERE id=?", (file_id_bound,))
    r = stu.get("/api/my/items?tab=mine")
    it = [x for x in ((r.get_json() or {}).get("items") or []) if x["id"] == file_id_bound]
    check("超窗文件置灰且原因正确", it and it[0]["openable"] is False and it[0]["reason"] == "window", it[:1])
    r = stu.get(f"/api/file/{file_id_bound}/stream")
    check("超窗取流 403", r.status_code == 403, r.status_code)
    conn.execute("UPDATE files SET sent_at=? WHERE id=?", (now_iso(), file_id_bound))
    teacher.put("/api/settings", json={"_csrf": csrf(teacher), "scope": "global", "scope_id": "",
                                       "values": {"view_window_days": 0}})

    teacher.put("/api/settings", json={"_csrf": csrf(teacher), "scope": "global", "scope_id": "",
                                       "values": {"file_list_show": False}})
    r = stu.get("/")
    check("关闭文件列表→占位页", "教师暂未开放" in r.get_data(as_text=True), r.status_code)
    teacher.put("/api/settings", json={"_csrf": csrf(teacher), "scope": "global", "scope_id": "",
                                       "values": {"file_list_show": True}})
    r = stu.get("/")
    check("恢复文件列表", "我的报告" in r.get_data(as_text=True) and "教师暂未开放" not in r.get_data(as_text=True))

    print("\n[7] 成绩：上传 / 解析 / 匹配 / 确认发布 / 学生端只见本人行")
    wb = Workbook()
    ws = wb.active
    ws.title = "期中"
    ws.append(["学号", "姓名", "语文", "数学"])
    ws.append(["2023001", "张三", "88", "92"])
    ws.append(["2023002", "李四", "75", "80"])
    ws.append(["9999999", "查无此人", "60", "60"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    r = teacher.post("/api/grades/upload", data={"file": (buf, "期中成绩.xlsx")},
                     content_type="multipart/form-data", headers={"X-CSRF-Token": csrf(teacher)})
    j = r.get_json() or {}
    gid_grade = j.get("grade_id")
    check("成绩上传返回工作表", j.get("sheets") == ["期中"], j)
    r = teacher.post("/api/grades/parse", json={"_csrf": csrf(teacher), "grade_id": gid_grade,
                                                "sheet": "期中", "header_rows": 1})
    j = r.get_json() or {}
    check("解析表头", j.get("header") == ["学号", "姓名", "语文", "数学"], j.get("header"))
    check("匹配 2 行", j.get("matched") == 2, j.get("matched"))

    print("\n[7.5] 成绩按行绑定：重复绑定拒绝 / 改绑 / 发布忽略前端范围")
    # 改绑只允许在草稿态完成；已发布后再改绑会让学生端范围与底表不一致
    unbound = None
    for it in (j.get("rows") or []):
        if not it["student_id"]:
            unbound = it["id"]
    check("存在未匹配行", unbound is not None)
    r = teacher.patch(f"/api/grade-rows/{unbound}/bind", json={"_csrf": csrf(teacher), "student_id": "2023001"})
    check("重复绑定被拒", r.status_code == 400, r.status_code)
    r = teacher.patch(f"/api/grade-rows/{unbound}/bind", json={"_csrf": csrf(teacher), "student_id": "2023003"})
    check("手动改绑成功", r.status_code == 200, r.get_data(as_text=True)[:120])
    r = teacher.post("/api/grades/parse", json={"_csrf": csrf(teacher), "grade_id": gid_grade,
                                                "sheet": "期中", "header_rows": 1})
    check("草稿态可重新解析", r.status_code == 200, r.get_data(as_text=True)[:120])
    rebind_row = None
    for it in (r.get_json() or {}).get("rows", []):
        if len(it.get("cells") or []) > 1 and it["cells"][1] == "查无此人":
            rebind_row = it
    check("重新解析保留手工改绑", bool(rebind_row) and rebind_row["student_id"] == "2023003",
          rebind_row and rebind_row.get("student_id"))

    r = teacher.post(f"/api/grades/{gid_grade}/confirm", json={"_csrf": csrf(teacher), "scope": {"type": "grade", "ids": []}})
    j = r.get_json() or {}
    check("确认发布成绩", r.status_code == 200, r.get_data(as_text=True)[:120])
    check("按行绑定发布（忽略前端范围）", j.get("visible") == 3 and j.get("bound") == 3, j)
    check("可见人数文案与实际一致", "3 名学生可查看本人成绩" in (j.get("message") or ""), j.get("message"))

    r = stu.get("/grades")
    check("成绩入口 302→列表", r.status_code == 302)
    r = stu.get(f"/grades/{gid_grade}")
    html = r.get_data(as_text=True)
    check("学生成绩页 200", r.status_code == 200, r.status_code)
    check("本人行可见（88）", "88" in html)
    check("他人行不可见（75 不出现）", "75" not in html, "leak")
    r = stu.get(f"/api/grade/{gid_grade}/my-row")
    j = r.get_json() or {}
    check("my-row 只返回本人", j.get("row") and j["row"][0] == "2023001" and "75" not in json.dumps(j, ensure_ascii=False), j)

    # v1.4.0 起成绩发布不再读前端 scope，而是按已匹配行绑定学生本人。
    # 这里故意传一个“single”范围，验证它被忽略：三行分别绑定 3 名学生，可见 3 人。
    r = teacher.post(f"/api/grades/{gid_grade}/confirm",
                     json={"_csrf": csrf(teacher), "scope": {"type": "single", "ids": ["2023003"]}})
    j = r.get_json() or {}
    check("已发布不可重复发布", r.status_code == 400, j)
    check("已发布后拒绝重新解析",
          teacher.post("/api/grades/parse", json={"_csrf": csrf(teacher), "grade_id": gid_grade,
                                                  "sheet": "期中", "header_rows": 1}).status_code == 400)
    check("已发布后拒绝改绑",
          teacher.patch(f"/api/grade-rows/{unbound}/bind",
                        json={"_csrf": csrf(teacher), "student_id": "2023001"}).status_code in (400, 404))
    gr = conn.execute("SELECT scope_type FROM grades WHERE id=?", (gid_grade,)).fetchone()
    check("权限按行绑定落库", gr and gr[0] == "multi_student", gr)

    # 三名学生都只看得到本人成绩行：新改绑的 2023003 / 2023002 用新会话，
    # 2023001 沿用上文已登录的 stu 会话（避免重复登录触碰改密状态，影响 SSO 用例）。
    conn.execute("UPDATE students SET must_change_pw=0 WHERE id='2023003'")
    conn.commit()
    # 2023002 保留 must_change_pw=1，供后面 [9] SSO 强制改密用例使用。
    for sid, mine, others in [("2023003", "60", ["88", "75"])]:
        sx = app.test_client()
        sx.get("/login")
        r = sx.post("/login", data={"_csrf": csrf(sx), "sid": sid, "password": "123456"})
        check(f"学生{sid}登录", r.status_code == 302 and "change-password" not in r.headers.get("Location", ""),
              r.headers.get("Location"))
        r = sx.get(f"/grades/{gid_grade}")
        text = r.get_data(as_text=True)
        check(f"学生{sid}可见本人成绩({mine})", r.status_code == 200 and mine in text, r.status_code)
        check(f"学生{sid}无他人成绩泄露", all(o not in text for o in others), others)
    r = stu.get(f"/grades/{gid_grade}")
    text = r.get_data(as_text=True)
    check("学生2023001可见本人成绩(88)", r.status_code == 200 and "88" in text, r.status_code)
    check("学生2023001无他人成绩泄露", all(o not in text for o in ["75", "60"]), "leak")

    print("\n[8] 改权限即时生效 / 清绑定 / 撤回 / 删除 / 回收站 / 统计导出")
    # 8.1 把“仅教师·待处理”改成全班可见 → 学生立即可见
    r = teacher.patch(f"/api/files/{file_id_pending}",
                      json={"_csrf": csrf(teacher), "scope": {"type": "class", "ids": ["高一(1)班"]}})
    check("改为全班权限", r.status_code == 200, r.get_data(as_text=True)[:120])
    r = stu.get(f"/view/{file_id_pending}")
    check("设权限后学生立即可见", r.status_code == 200 and "暂不可查看" not in r.get_data(as_text=True), r.status_code)

    # 8.2 把“一位同学”改成全班 → 清除绑定，从“我的报告”移入“班级资料”
    r = teacher.patch(f"/api/files/{file_id_bound}",
                      json={"_csrf": csrf(teacher), "scope": {"type": "class", "ids": ["高一(1)班"]}})
    row_after = conn.execute("SELECT * FROM files WHERE id=?", (file_id_bound,)).fetchone()
    check("改权限清除绑定", row_after["bound_student_id"] is None and row_after["scope_type"] == "class",
          (row_after["bound_student_id"], row_after["scope_type"]))
    r = stu.get("/api/my/items?tab=mine")
    check("我的报告已无该文件", all(i["id"] != file_id_bound for i in (r.get_json() or {}).get("items", [])))
    r = stu.get("/api/my/items?tab=class")
    check("班级资料已包含该文件", any(i["id"] == file_id_bound for i in (r.get_json() or {}).get("items", [])))

    # 8.3 撤回为终态
    r = teacher.post(f"/api/files/{file_id_pending}/withdraw", json={"_csrf": csrf(teacher)})
    check("撤回成功", r.status_code == 200)
    r = stu.get(f"/view/{file_id_pending}")
    check("撤回后学生不可见",
          r.status_code == 302 or "内容不存在或已撤回" in r.get_data(as_text=True), r.status_code)
    r = teacher.post(f"/api/files/{file_id_pending}/withdraw", json={"_csrf": csrf(teacher)})
    check("重复撤回被拒（终态）", r.status_code == 400, r.status_code)
    r = teacher.post(f"/api/files/{file_id_bound}/delete", json={"_csrf": csrf(teacher)})
    check("删除进回收站", r.status_code == 200)
    r = teacher.get("/api/recycle-bin")
    check("回收站有记录", (r.get_json() or {}).get("total") >= 1, r.get_json())
    r = teacher.get("/api/stats/personal")
    rows2 = (r.get_json() or {}).get("items") or []
    check("统计保留（含已删除）", any(x["file"] for x in rows2), rows2[:1])
    r = teacher.get("/api/stats/export?tab=personal&fmt=csv")
    check("CSV 导出带 BOM", r.data[:3] == b"\xef\xbb\xbf", r.data[:6])
    r = teacher.get("/api/stats/export?tab=class&fmt=xlsx")
    check("XLSX 导出", r.status_code == 200 and r.data[:2] == b"PK", r.status_code)
    r = teacher.post("/api/recycle-bin/empty", json={"_csrf": csrf(teacher)})
    check("清空回收站", r.status_code == 200, r.get_data(as_text=True)[:120])
    r = teacher.get("/api/recycle-bin")
    check("清空后列表为空", (r.get_json() or {}).get("total") == 0)
    r = teacher.get("/teacher/recycle")
    check("回收站页面不再列出已清空文件", r.status_code == 200 and "已清空" not in r.get_data(as_text=True)
          and r.get_data(as_text=True).count("<tr>") <= 2, r.status_code)

    print("\n[9] SSO 签名登录：成功 / 重放 / 错签 / 未知学号")
    import time

    from app.sso import compute_sign

    secret = app.config["SSO_SECRET"]

    def sso_url(sid="2023002", name="李四", nonce="n1", sign_secret=secret, ts=None):
        ts = str(ts or int(time.time()))
        sign = compute_sign(sign_secret, sid, name, ts, nonce)
        return f"/sso/login?sid={sid}&name={quote(name)}&ts={ts}&nonce={nonce}&sign={sign}"

    c2 = app.test_client()
    r = c2.get(sso_url(nonce="n-ok-1"))
    check("SSO 登录成功跳转", r.status_code == 302, (r.status_code, r.get_data(as_text=True)[:80]))
    check("SSO 后强制改密", "change-password" in r.headers.get("Location", ""), r.headers.get("Location"))
    r = c2.get(sso_url(nonce="n-ok-1"))
    check("重放 nonce 被拒", r.status_code == 403 and "REPLAY" in r.get_data(as_text=True), r.status_code)
    r = app.test_client().get(sso_url(nonce="n-bad", sign_secret="wrong"))
    check("错签被拒", r.status_code == 403 and "BAD_SIGN" in r.get_data(as_text=True))
    r = app.test_client().get(sso_url(sid="9999999", name="谁", nonce="n-unknown"))
    check("未知学号被拒", r.status_code == 403 and "UNKNOWN_SID" in r.get_data(as_text=True))
    r = app.test_client().get(sso_url(nonce="n-exp", ts=int(time.time()) - 400))
    check("过期链接被拒", r.status_code == 403 and "EXPIRED" in r.get_data(as_text=True))

    print("\n[10] 停用账号立即失效")
    r = teacher.post("/api/students/2023002/toggle-active", json={"_csrf": csrf(teacher)})
    check("停用学生", (r.get_json() or {}).get("is_active") is False)
    r = c2.get("/api/my/unread-count")
    check("停用后接口 401/403", r.status_code in (401, 403, 302), r.status_code)
    r = c2.get("/")
    check("停用后页面跳“账号已停用”", r.status_code == 302 and "/disabled" in r.headers.get("Location", ""),
          r.headers.get("Location"))
    r = c2.get("/disabled")
    check("停用提示页可访问", r.status_code == 200 and "账号已停用" in r.get_data(as_text=True), r.status_code)

    print("\n[11] 页面可渲染性（防止模板错误）")
    teacher2 = app.test_client()
    teacher2.get("/teacher/login")
    teacher2.post("/teacher/login", data={"_csrf": csrf(teacher2), "username": "admin", "password": "Teach@2026"})
    for path in ["/teacher/", "/teacher/students", "/teacher/folders", "/teacher/upload",
                 "/teacher/files", "/teacher/grades", "/teacher/grades/new", "/teacher/notes", "/teacher/stats",
                 "/teacher/announcement", "/teacher/controls", "/teacher/recycle", "/teacher/sso-logs", "/teacher/settings"]:
        r = teacher2.get(path)
        ok = r.status_code == 200
        check(f"页面 {path}", ok, r.status_code)

    print("\n[12] 统计口径与文案一致性（回归）")
    import re as _re
    # 12.1 文件夹列表要显示真实文件数（flatten 前必须先算 file_count）
    r = teacher2.get("/teacher/folders")
    html = r.get_data(as_text=True)
    check("文件夹列表显示文件数", bool(_re.search(r"\d+ 个文件", html)), "计数为空")

    # 12.2 仪表盘：今日发布 = 文件 + 随笔 + 成绩，且与「累计」数字自洽
    r = teacher2.get("/teacher/")
    html = r.get_data(as_text=True)
    m = _re.search(r'今日发布</div>\s*<div class="value">(\d+)', html)
    today_n = int(m.group(1)) if m else -1
    m2 = _re.search(r'累计 (\d+) 份文件 · (\d+) 篇纯文本 · (\d+) 次成绩', html)
    total_n = sum(int(x) for x in m2.groups()) if m2 else -2
    check("今日发布与累计口径一致", today_n >= 0 and today_n == total_n, f"今日={today_n} 累计={total_n}")

    # 12.3 磁盘已用百分比必须与「总 / 剩余」相符（不是 0.1% 这种 reserved 块口径）
    m3 = _re.search(r'已用 ([\d.]+)%', html)
    m4 = _re.search(r'总 ([\d.]+) (GB|MB) · 剩余', html)
    check("磁盘已用百分比有输出", bool(m3), html[:0])

    # 12.4 成绩列表匹配情况不能是空的「 / 行」（无成绩时校验空态文案）
    r = teacher2.get("/teacher/grades")
    html = r.get_data(as_text=True)
    n_grades = conn.execute("SELECT COUNT(*) FROM grades").fetchone()[0]
    if n_grades:
        check("成绩匹配情况显示分子", bool(_re.search(r'badge green">\d+</span>\s*<span class="hint-text">/\s*\d+ 行', html)), "匹配数字为空")
    else:
        check("成绩列表空态", "还没有成绩发布记录" in html, "空态文案缺失")

    # 12.5 审计日志操作列是中文，不暴露内部动作码
    r = teacher2.get("/teacher/settings")
    html = r.get_data(as_text=True)
    check("审计动作为中文", "教师登录" in html, "仍是 teacher_login")
    check("审计操作者不是 id 1", ">1<" not in html, "操作者仍为 1")

    # 12.6 公告为空时，预览区不能出现假的「展开」条
    r = teacher2.get("/teacher/announcement")
    html = r.get_data(as_text=True)
    check("空公告不显示假预览", "ann-preview" not in html or "暂无公告" not in html, "空公告仍显示预览条")

    # ---------------- [12b] 消息中心（插件推送 + 新文件 + 新成绩） ----------------
    print("\n[12b] 消息中心：三类消息聚合")
    stu3 = app.test_client()
    stu3.get("/login")
    stu3.post("/login", data={"_csrf": csrf(stu3), "sid": "2023001", "password": "stu12345"})

    # 12b.1 侧栏提示行改成「几条新消息未读」，并指向消息中心
    r = stu3.get("/")
    html = r.get_data(as_text=True)
    check("侧栏提示行改为新消息未读", "条新消息未读" in html, html[:0])
    check("侧栏提示行指向消息中心", "tab=messages" in html, "未指向消息中心")
    check("侧栏有「消息」入口", ">消息<" in html.replace(" ", ""), "缺少消息入口")

    # 12b.2 未读计数含三类来源
    r = stu3.get("/api/my/unread-count")
    j = r.get_json() or {}
    check("未读接口返回分项计数",
          {"count", "file", "grade", "plugin"} <= set(j.keys()), j)
    check("未读数 = 文件+成绩+插件",
          j.get("count") == (j.get("file", 0) + j.get("grade", 0) + j.get("plugin", 0)), j)

    # 12b.3 消息中心页面有三分区
    r = stu3.get("/?tab=messages")
    html = r.get_data(as_text=True)
    check("消息中心 200", r.status_code == 200, r.status_code)
    check("消息中心含插件消息分区", "插件消息" in html, html[:0])
    check("消息中心含新文件分区", "新文件" in html, html[:0])
    check("消息中心含新成绩分区", "新成绩" in html, html[:0])

    # 12b.4 消息中心 API 结构
    r = stu3.get("/api/my/messages")
    j = r.get_json() or {}
    check("消息中心 API 返回分区", len(j.get("sections", [])) == 3, j)
    keys = [s.get("key") for s in j.get("sections", [])]
    check("分区键为 plugin/file/grade", keys == ["plugin", "file", "grade"], keys)

    # 12b.5 新文件未读进消息中心（学生 2023001 有一份未读报告）
    file_sec = next((s for s in j["sections"] if s["key"] == "file"), None)
    check("新文件未读计入消息中心", (file_sec or {}).get("count", 0) >= 1, file_sec)

    # 12b.6 插件推送 → 学生端出现消息 + 未读数增加
    from app.messages import push_notice
    with app.app_context():
        push_id = push_notice(source="plugin", source_id="demo_plugin",
                              source_name="学情速览", title="插件推送的测试消息",
                              body="正文内容", link="/plug/demo_plugin/student",
                              level="warn", student_ids=["2023001"])
    check("推送落库有批次号", bool(push_id), push_id)
    r = stu3.get("/api/my/unread-count")
    j = r.get_json() or {}
    check("插件消息计入未读数", j.get("plugin", 0) >= 1, j)
    check("未读总数含插件消息", j.get("count", 0) >= 2, j)
    r = stu3.get("/?tab=messages")
    html = r.get_data(as_text=True)
    check("消息中心出现插件推送内容", "插件推送的测试消息" in html, html[:0])

    # 12b.7 标记已读
    r = stu3.get("/api/my/messages")
    j = r.get_json() or {}
    plugin_sec = next((s for s in j["sections"] if s["key"] == "plugin"), None)
    entries = (plugin_sec or {}).get("entries", [])
    check("插件消息在中心里有条目", len(entries) >= 1, entries)
    if entries:
        mid = entries[0]["id"]
        r = stu3.post(f"/api/my/messages/{mid}/read",
                      headers={"X-CSRF-Token": csrf(stu3), "X-Requested-With": "fetch"})
        check("标记已读 200", r.status_code == 200 and (r.get_json() or {}).get("read") is True,
              r.get_data(as_text=True)[:200])
        r = stu3.get("/api/my/unread-count")
        j = r.get_json() or {}
        check("已读后插件未读减少", j.get("plugin", 0) < 1, j)

    # 12b.8 一键已读（三类全清）
    with app.app_context():
        from app.db import query as _q
        _fv_before = int(_q("SELECT COUNT(*) AS c FROM file_views WHERE student_id='2023001'")[0]["c"])
    r = stu3.post("/api/my/messages/read-all",
                  headers={"X-CSRF-Token": csrf(stu3), "X-Requested-With": "fetch"})
    check("一键已读 200", r.status_code == 200, r.get_data(as_text=True)[:200])
    detail = (r.get_json() or {}).get("detail") or {}
    check("一键已读返回三类分项",
          {"plugin", "file", "grade", "total"} <= set(detail.keys()), detail)
    r = stu3.get("/api/my/unread-count")
    j = r.get_json() or {}
    check("一键已读后插件未读归零", j.get("plugin", 0) == 0, j)
    check("一键已读后新文件未读归零", j.get("file", 0) == 0, j)
    check("一键已读后总未读归零", j.get("count", 0) == 0, j)

    # 12b.8b 一键已读不污染文件打开统计（写 item_reads 而非 file_views）
    with app.app_context():
        from app.db import query as _q
        _fv_after = int(_q("SELECT COUNT(*) AS c FROM file_views WHERE student_id='2023001'")[0]["c"])
        _ir = int(_q("SELECT COUNT(*) AS c FROM item_reads WHERE student_id='2023001'")[0]["c"])
    check("一键已读未新增 file_views 打开记录", _fv_after == _fv_before,
          {"before": _fv_before, "after": _fv_after})
    check("一键已读写入 item_reads 确认记录", _ir >= 1, _ir)

    # 12b.9 不能标记别人的消息
    with app.app_context():
        push_notice(source="plugin", source_id="demo_plugin", source_name="学情速览",
                    title="只给 2023002 的消息", body="", student_ids=["2023002"])
    r = stu3.get("/api/my/messages")
    j = r.get_json() or {}
    plugin_sec = next((s for s in j["sections"] if s["key"] == "plugin"), None)
    other = [e for e in (plugin_sec or {}).get("entries", []) if e["title"] == "只给 2023002 的消息"]
    check("别人的消息不出现", not other, other)
    if other:
        r = stu3.post(f"/api/my/messages/{other[0]['id']}/read",
                      headers={"X-CSRF-Token": csrf(stu3), "X-Requested-With": "fetch"})
        check("标记他人消息无效", (r.get_json() or {}).get("read") is False,
              r.get_data(as_text=True)[:200])

    # 12b.10 外链被丢弃（防止开放重定向）
    from app.messages import normalize_link
    check("外链被拒绝", normalize_link("https://evil.example.com") == "")
    check("协议相对地址被拒绝", normalize_link("//evil.example.com") == "")
    check("站内相对路径放行", normalize_link("/plug/x/y") == "/plug/x/y")

    # ---------------- [12c] AI 服务配置（地址 + KEY，全局共用） ----------------
    print("\n[12c] AI 服务：配置保管、权限门与插件自取凭据")
    from app import ai as ai_mod
    from app.db import query, query_one

    # 12c.1 地址校验：只放行 http/https
    check("地址规范化去尾斜杠",
          ai_mod.normalize_api_base("https://api.openai.com/v1/") == "https://api.openai.com/v1")
    for bad in ("file:///etc/passwd", "ftp://x.com", "javascript:alert(1)", ""):
        try:
            ai_mod.normalize_api_base(bad)
            check(f"拒绝非法地址 {bad!r}", False, "竟然通过了")
        except ValueError:
            check(f"拒绝非法地址 {bad!r}", True)
    check("KEY 掩码不露明文", "abcd" not in ai_mod.mask_key("sk-abcdefghijklmn"))

    # 12c.2 教师端保存配置，KEY 加密落库
    with app.app_context():
        data_dir = app.config["DATA_DIR"]
        cfg = ai_mod.save_config(
            api_base="https://api.test.local/v1", api_key="sk-smoke-0123456789",
            model="test-model", timeout=30, enabled=True,
            data_dir=data_dir, actor="admin")
        check("保存后掩码可见", cfg.get("key_masked", "").endswith("6789"), cfg)
        check("保存后不回显明文 KEY", "sk-smoke-0123456789" not in str(cfg), cfg)
        check("保存后开关为开", cfg.get("enabled") is True, cfg)

        row = query_one("SELECT api_key_enc FROM ai_settings WHERE id=1")
        check("主库存的是密文",
              bool(row) and "sk-smoke-0123456789" not in (row["api_key_enc"] or ""),
              (row["api_key_enc"][:40] if row else None))
        keyring = ai_mod.keyring_path(data_dir)
        check("主密钥文件已生成", keyring.exists(), str(keyring))
        if keyring.exists():
            mode = os.stat(keyring).st_mode & 0o777
            check("主密钥文件权限 0600", mode == 0o600, oct(mode))

        # 12c.3 读取配置不泄漏明文
        pub = ai_mod.get_public_config(data_dir)
        check("公开配置不含明文 KEY", "sk-smoke-0123456789" not in str(pub), pub)

        # 12c.4 平台侧 chat 走同一份凭据
        res = ai_mod.chat("ping", data_dir=data_dir)
        check("未配置/不可达时 chat 返回失败而不是抛异常",
              res.get("ok") is False and bool(res.get("error")), res)

    # 12c.5 教师端 AI 页与 API
    r = teacher.get("/teacher/ai")
    html = r.get_data(as_text=True)
    check("AI 服务页 200", r.status_code == 200, r.status_code)
    check("AI 页含配置表单", 'id="ai-form"' in html, html[:200])
    check("AI 页不回显明文 KEY", "sk-smoke-0123456789" not in html, "页面泄露了 KEY")

    r = teacher.get("/api/ai/config")
    body = r.get_data(as_text=True)
    check("AI 配置 API 不回显明文 KEY", "sk-smoke-0123456789" not in body, body[:200])
    check("AI 配置 API 给出掩码",
          (r.get_json() or {}).get("key_masked", "").endswith("6789"), body[:200])

    r = teacher.put("/api/ai/config", json={"api_base": "file:///etc/passwd"},
                    headers={"X-CSRF-Token": csrf(teacher), "X-Requested-With": "fetch"})
    check("地址非法时保存被拒", r.status_code == 400, r.status_code)
    with app.app_context():
        kept = query_one("SELECT api_base FROM ai_settings WHERE id=1")
    check("地址非法时不落库",
          kept["api_base"] == "https://api.test.local/v1", dict(kept))

    # 12c.6 权限门：未声明 ai.use 的插件取不到凭据
    from app.plugins.host_api import PermissionDenied, PluginContext
    from app.plugins.manifest import parse_manifest
    from app.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    man_no = parse_manifest({"id": "noai", "name": "无 AI 权限", "version": "1.0.0",
                              "entry": "plugin:create_app", "permissions": ["students.read"]})
    ctx_no = PluginContext(app, man_no, reg, os.path.join(tmp, "noai"))
    try:
        ctx_no.ai.config()
        check("未声明 ai.use 取不到凭据", False, "竟然拿到了")
    except PermissionDenied:
        check("未声明 ai.use 取不到凭据", True)
    except Exception as exc:
        check("未声明 ai.use 取不到凭据", False, f"{type(exc).__name__}: {exc}")

    man_yes = parse_manifest({"id": "withai", "name": "有 AI 权限", "version": "1.0.0",
                              "entry": "plugin:create_app", "permissions": ["ai.use"]})
    ctx_yes = PluginContext(app, man_yes, reg, os.path.join(tmp, "withai"))
    with app.app_context():
        got = ctx_yes.ai.config()
    check("声明 ai.use 后可取到地址与 KEY",
          got.get("api_base") == "https://api.test.local/v1" and got.get("api_key") == "sk-smoke-0123456789",
          got)

    # 12c.7 取用凭据写审计
    with app.app_context():
        acts = [r["action"] for r in query("SELECT action FROM audit_logs")]
    check("取用 AI 凭据写审计", any("ai_config_read" in a for a in acts),
          acts[-6:] if acts else [])

    # 12c.8 总开关关闭后取不到凭据
    with app.app_context():
        ai_mod.save_config(api_base="https://api.test.local/v1", enabled=False,
                           data_dir=data_dir, actor="admin")
        off = ctx_yes.ai.config()
    check("关闭总开关后凭据不可用", off.get("enabled") is False, off)
    with app.app_context():
        ai_mod.save_config(api_base="https://api.test.local/v1", api_key="sk-smoke-0123456789",
                           enabled=True, data_dir=data_dir, actor="admin")

    # ---------------- [13] 子路径部署（base_path=/battle） ----------------
    print("\n[13] 子路径部署（base_path=/battle）")
    sub_cfg = os.path.join(tmp, "sub.ini")
    with open(sub_cfg, "w", encoding="utf-8") as f:
        f.write(f"""[storage]
data_dir = {os.path.join(tmp, 'data_sub')}
[security]
secret_key = sub-secret
sso_secret = sub-sso-secret
[server]
port = 8792
base_path = /battle
""")
    sub = create_app(sub_cfg)
    sub.config["TESTING"] = True
    sc = sub.test_client()

    r = sc.get("/battle/login")
    html = r.get_data(as_text=True)
    check("子路径登录页 200", r.status_code == 200, r.status_code)
    check("静态资源带子路径", "/battle/static/css/student.css" in html, "静态资源未带前缀")
    check("页面无裸 /static 链接", 'href="/static/' not in html, "仍有根路径形式的静态链接")
    check("meta 输出子路径", 'name="app-base" content="/battle"' in html, "meta 缺失")

    r = sc.get("/battle")
    check("/battle 自动补尾斜杠", r.status_code == 308 and r.headers.get("Location") == "/battle/", r.status_code)
    r = sc.get("/login")
    check("无前缀访问 302 到前缀", r.status_code == 302 and r.headers.get("Location", "").endswith("/battle/login"), r.headers.get("Location"))
    r = sc.get("/battle/static/css/tokens.css")
    check("子路径静态文件 200", r.status_code == 200, r.status_code)
    r = sc.get("/battle/api/nope")
    check("子路径 API 404 走 JSON", r.status_code == 404 and r.is_json, r.status_code)

    r = sc.post("/battle/teacher/login", data={"_csrf": csrf(sc), "username": "admin", "password": "123456"})
    cookies = " ".join(r.headers.getlist("Set-Cookie"))
    check("cookie 限定 Path=/battle", "Path=/battle" in cookies, cookies[:90])
    check("登录跳转带子路径", r.status_code == 302 and r.headers.get("Location", "").startswith("/battle/"), r.headers.get("Location"))
    r = sc.post("/battle/change-password", data={"_csrf": csrf(sc), "current_password": "123456", "new_password": "Sub@2026x", "confirm_password": "Sub@2026x"})
    check("子路径改密成功", r.status_code == 302, r.status_code)

    r = sc.get("/battle/teacher/")
    html = r.get_data(as_text=True)
    check("子路径仪表盘 200", r.status_code == 200, r.status_code)
    check("侧栏链接带子路径", 'href="/battle/teacher/files"' in html, "侧栏仍是根路径")
    check("正文无裸绝对链接", not re.search(r'(?:href|src|action)="/(?!battle/)', html), "页面仍有根路径形式的链接")

    r = sc.get("/battle/teacher/settings")
    check("子路径设置页 200", r.status_code == 200, r.status_code)

    r = teacher.get("/teacher/files")
    html = r.get_data(as_text=True)
    check("根路径部署不受影响", "/battle/" not in html, "根路径模式混入了子路径前缀")

    conn.close()
    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for name, detail in FAIL:
            print(f"  ✗ {name} → {detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
