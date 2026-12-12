"""生成演示数据（不用于生产）。

用法：
    python scripts/seed_demo.py           # 追加演示数据
    python scripts/seed_demo.py --reset   # 清空并重建（危险，仅演示环境）

演示内容：12 名学生 / 2 个班级 / 3 篇随笔 / 4 份文件（PDF·TXT·图片·Excel）
/ 一套成绩 / 部分查看记录。
"""
from __future__ import annotations

import io
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app import create_app  # noqa: E402
from app.db import connect  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.utils import new_id, now_iso, now  # noqa: E402


def days_ago(n: int, hour: int = 9) -> str:
    """造演示数据用：n 天前的某个整点（让仪表盘趋势图有形状）。"""
    from datetime import timedelta

    return (now() - timedelta(days=n)).replace(hour=hour, minute=20, second=0).strftime("%Y-%m-%dT%H:%M:%S")

STUDENTS = [
    ("2023001", "张一鸣", "高一(1)班", "1001"),
    ("2023002", "李思远", "高一(1)班", "1002"),
    ("2023003", "王雨桐", "高一(1)班", "1003"),
    ("2023004", "陈子昂", "高一(1)班", "1004"),
    ("2023005", "赵一诺", "高一(1)班", "1005"),
    ("2023006", "周子涵", "高一(1)班", "1006"),
    ("2023007", "吴嘉言", "高一(2)班", "2001"),
    ("2023008", "徐若曦", "高一(2)班", "2002"),
    ("2023009", "孙浩然", "高一(2)班", "2003"),
    ("2023010", "马晨曦", "高一(2)班", "2004"),
    ("2023011", "朱一凡", "高一(2)班", "2005"),
    ("2023012", "胡清和", "高一(2)班", "2006"),
]

NOTES = [
    ("本次作文共性问题", "一、审题\n多数同学抓住了“变化”这一关键词，但仍有 6 位同学写成“一次活动”，偏题。\n\n"
     "二、结构\n建议采用“总—分—总”，中间两段各用一个具体场景支撑，避免空泛议论。\n\n"
     "三、语言\n少用“非常”“十分”，多写动作与细节；比喻要贴切，不要堆砌。\n\n"
     "下次课我们重点讲评开头与结尾的呼应。", "grade", []),
    ("给张一鸣的批注", "开头一句“灯亮着，人却不在”很好，直接把悬念抛了出来。\n"
     "第二段细节可以再放慢：把母亲整理书包的动作拆成三个小动作来写。\n"
     "结尾稍急，建议回扣开头那盏灯。\n\n评分：88 / 100", "single", ["2023001"]),
    ("朗诵组本周任务", "周四午休在阶梯教室合练，重点处理第二段的停顿与重音。\n"
     "请自带稿子，不要背错段落顺序。", "multi_student", ["2023007", "2023008"]),
]


def ensure_demo_files(app):
    """生成 PDF / TXT / 图片 / Excel 演示文件，返回待入库清单。"""
    files_dir = app.config["FILES_DIR"]
    os.makedirs(files_dir, exist_ok=True)
    out = []

    # ---- PDF（3 页作文批改报告）----
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfgen import canvas

        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        path = os.path.join(files_dir, new_id() + ".pdf")
        c = canvas.Canvas(path, pagesize=A4)
        for page in range(1, 4):
            c.setFont("STSong-Light", 18)
            c.drawString(60, 760, f"高一(1)班 张一鸣 · 作文批改报告（第 {page} 页）")
            c.setFont("STSong-Light", 12)
            lines = [
                "题目：那盏灯还亮着",
                "",
                "开头以“灯亮着，人却不在”制造悬念，扣题自然。",
                "第二段写母亲整理书包，细节真实，但节奏偏快。",
                "第三段议论略空，建议补一个具体场景支撑观点。",
                "结尾回扣题目，但收束稍急，可再留一句余味。",
                "",
                "教师批注：细节是这篇文章最好的部分，继续保持；",
                "议论部分要学会“用事实说话”，少用形容词。",
                "",
                "评分：88 / 100    等级：A-",
            ]
            y = 710
            for line in lines:
                c.drawString(60, y, line)
                y -= 26
            c.setStrokeColorRGB(0.85, 0.28, 0.23)
            c.setLineWidth(1.2)
            c.line(58, 700 - 26 * 2, 240, 700 - 26 * 2)
            c.setFillColorRGB(0.85, 0.28, 0.23)
            c.setFont("STSong-Light", 11)
            c.drawString(250, 648, "← 这里可以再慢一点")
            c.setFillColorRGB(0, 0, 0)
            c.showPage()
        c.save()
        out.append(("pdf", "张一鸣-作文批改报告.pdf", path, 3))
    except Exception as exc:  # pragma: no cover
        print("跳过 PDF 演示文件：", exc)

    # ---- TXT（范文）----
    txt = (
        "那盏灯还亮着\n\n"
        "夜里十一点，楼道的灯还亮着，人却不在。\n\n"
        "我推开门，看见母亲的针线盒摊在桌上，线头还挂在半空，"
        "像一句没说完的话。她大概又去楼下等我了。\n\n"
        "书包被整理过：作业本按科目叠好，水杯灌满，连铅笔都削好了。"
        "我忽然想起早上出门时，她问我要不要带伞，我头也没回。\n\n"
        "灯亮着，人不在。原来有些关心，是不出声的。\n"
    )
    path = os.path.join(files_dir, new_id() + ".txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(txt)
    out.append(("txt", "范文-那盏灯还亮着.txt", path, 2))

    # ---- 图片（批改截图示意）----
    try:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (900, 1200), "#F6F2EA")
        d = ImageDraw.Draw(img)
        d.rectangle([60, 60, 840, 1140], fill="#FFFFFF", outline="#E4DCCB", width=3)
        d.text((90, 100), "Essay draft with teacher marks (demo)", fill="#1E3A5F")
        for i in range(8):
            y = 200 + i * 90
            d.line([90, y, 810, y], fill="#D9D2C3", width=4)
        d.line([90, 380, 420, 380], fill="#D9483B", width=3)
        d.text((430, 360), "detail!", fill="#D9483B")
        path = os.path.join(files_dir, new_id() + ".png")
        img.save(path)
        out.append(("image", "批改截图-细节描写.png", path, 1))
    except Exception as exc:  # pragma: no cover
        print("跳过图片演示文件：", exc)

    # ---- Excel（成绩底表）----
    try:
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "期中"
        ws.append(["学号", "姓名", "语文", "数学", "英语"])
        for sid, name, _, _ in STUDENTS:
            ws.append([sid, name, 80 + int(sid[-1]), 75 + int(sid[-1]), 85 - int(sid[-1])])
        path = os.path.join(files_dir, new_id() + ".xlsx")
        wb.save(path)
        out.append(("excel", "期中成绩底表.xlsx", path, 1))
    except Exception as exc:  # pragma: no cover
        print("跳过 Excel 演示文件：", exc)

    return out


def main():
    reset = "--reset" in sys.argv
    app = create_app(os.environ.get("ESSAY_CONFIG"))
    conn = connect(app.config["DB_PATH"])
    cfg = app.config

    if reset:
        for table in ("file_views", "view_sessions", "grade_views", "grade_rows", "grades",
                      "grade_scope_targets", "file_scope_targets", "favorites", "files",
                      "folders", "group_members", "groups", "settings", "sso_logs", "audit_logs",
                      "upload_sessions"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM students")
        print("已清空演示数据")

    pw = hash_password("123456")
    # 演示环境：教师账号也设为免改密，方便直接看页面（正式部署保留首登强制改密）
    conn.execute("UPDATE teacher SET password_hash=?, must_change_pw=0 WHERE id=1", (pw,))
    for sid, name, cls, exam in STUDENTS:
        conn.execute(
            "INSERT INTO students (id, name, class_name, exam_no, password_hash, must_change_pw,"
            " is_active, session_epoch, created_at) VALUES (?,?,?,?,?,0,1,0,?)"
            " ON CONFLICT(id) DO UPDATE SET name=excluded.name, class_name=excluded.class_name, exam_no=excluded.exam_no",
            (sid, name, cls, exam, pw, now_iso()),
        )

    conn.execute("INSERT OR IGNORE INTO groups (name, created_at) VALUES ('朗诵组', ?)", (now_iso(),))
    conn.execute("INSERT OR IGNORE INTO groups (name, created_at) VALUES ('培优组', ?)", (now_iso(),))
    g1 = conn.execute("SELECT id FROM groups WHERE name='朗诵组'").fetchone()[0]
    g2 = conn.execute("SELECT id FROM groups WHERE name='培优组'").fetchone()[0]
    for sid in ["2023001", "2023003", "2023005", "2023007"]:
        conn.execute("INSERT OR IGNORE INTO group_members (group_id, student_id) VALUES (?,?)", (g1, sid))
    for sid in ["2023002", "2023004", "2023008"]:
        conn.execute("INSERT OR IGNORE INTO group_members (group_id, student_id) VALUES (?,?)", (g2, sid))

    # 文件夹
    if conn.execute("SELECT COUNT(*) FROM folders").fetchone()[0] == 0:
        conn.execute("INSERT INTO folders (parent_id, name, sort, created_at) VALUES (NULL,'第一次作文',0,?)", (now_iso(),))
        root = conn.execute("SELECT id FROM folders WHERE name='第一次作文'").fetchone()[0]
        conn.execute("INSERT INTO folders (parent_id, name, sort, created_at) VALUES (?,?,0,?)", (root, "优秀范文", now_iso()))
        conn.execute("INSERT INTO folders (parent_id, name, sort, created_at) VALUES (NULL,'期中讲评',0,?)", (now_iso(),))
    folders = conn.execute("SELECT * FROM folders ORDER BY id").fetchall()
    f_first = folders[0]["id"]
    f_model = [f["id"] for f in folders if f["name"] == "优秀范文"][0]

    # 随笔
    for i, (title, body, scope, ids) in enumerate(NOTES):
        fid = new_id()
        note_at = days_ago(i * 4, 10)
        conn.execute(
            "INSERT INTO files (id, kind, title, orig_name, ext, fmt_key, size, preview_status, folder_id,"
            " scope_type, bound_student_id, status, sent_at, confirmed_at, note_body, created_at)"
            " VALUES (?,?,?,NULL,NULL,'note',0,'none',NULL,?,?,'published',?,?,?,?)",
            (fid, "note", title, scope, ids[0] if scope == "single" and ids else None,
             note_at, note_at, body, note_at),
        )
        ttype = ("class" if scope in ("class", "multi_class")
                 else "student" if scope in ("single", "multi_student") else None)
        if ttype:
            for tid in ids:
                conn.execute("INSERT OR IGNORE INTO file_scope_targets VALUES (?,?,?)", (fid, ttype, str(tid)))

    # 文件
    demo = ensure_demo_files(app)
    now = now_iso()
    for i, (fmt, name, path, _pages) in enumerate(demo):
        fid = new_id()
        sent = days_ago((len(demo) - 1 - i) * 2, 9)
        size = os.path.getsize(path)
        scope_type, bound, folder_id = "class", None, f_first
        if fmt == "excel":
            scope_type, folder_id = "none", None
        if fmt == "pdf":
            scope_type, bound = "single", "2023001"
        conn.execute(
            "INSERT INTO files (id, kind, title, orig_name, ext, fmt_key, size, storage_path, preview_path,"
            " preview_status, folder_id, scope_type, bound_student_id, status, sent_at, confirmed_at,"
            " match_status, orig_name_snapshot, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,NULL,'none',?,?,?,'published',?,?,?,?,?)",
            (fid, "file", os.path.splitext(name)[0], name, os.path.splitext(name)[1], fmt, size, path,
             folder_id, scope_type, bound, sent, sent, "matched" if bound else None, name, sent),
        )
        if scope_type == "class":
            conn.execute("INSERT OR IGNORE INTO file_scope_targets VALUES (?,?,?)", (fid, "class", "高一(1)班"))
        if fmt == "image":
            conn.execute("UPDATE files SET folder_id=? WHERE id=?", (f_model, fid))

    # 查看记录（部分学生已读 + 时长）
    files = conn.execute("SELECT * FROM files WHERE kind='file'").fetchall()
    for f in files:
        for sid in ["2023001", "2023002", "2023003"]:
            conn.execute(
                "INSERT OR IGNORE INTO file_views (file_id, student_id, first_open, last_open, open_count,"
                " total_seconds, title_snapshot, class_snapshot) VALUES (?,?,?,?,?,?,?,?)",
                (f["id"], sid, f["sent_at"], f["sent_at"], 1, 78 + len(sid), f["title"], "高一(1)班"),
            )

    # 成绩
    grade_file = [p for f, n, p, _ in demo if f == "excel"]
    if grade_file:
        from openpyxl import load_workbook

        gid_dir = os.path.join(cfg["FILES_DIR"], "grades")
        os.makedirs(gid_dir, exist_ok=True)
        wb = load_workbook(grade_file[0], data_only=True)
        ws = wb.active
        header = [str(c.value) for c in ws[1]]
        cur = conn.execute(
            "INSERT INTO grades (title, orig_name, storage_path, sheet_name, header_rows, scope_type, status,"
            " sent_at, header_json, ident_columns_json, created_at)"
            " VALUES ('期中考试成绩','期中成绩底表.xlsx',?,'期中',1,'multi_student','published',?,?,'{}',?)",
            (grade_file[0], now, json.dumps(header, ensure_ascii=False), now),
        )
        gid = cur.lastrowid
        for row in ws.iter_rows(min_row=2, values_only=True):
            cells = [str(v) if v is not None else "" for v in row]
            conn.execute(
                "INSERT INTO grade_rows (grade_id, student_id, row_json, match_status, raw_name, raw_class, raw_no)"
                " VALUES (?,?,?,?,?,?,?)",
                (gid, cells[0], json.dumps(cells, ensure_ascii=False), "matched", cells[1], "高一(1)班", cells[0]),
            )
            # 与真实发布口径一致：成绩权限 = multi_student，目标为有数据行的学生
            conn.execute(
                "INSERT OR IGNORE INTO grade_scope_targets (grade_id, target_type, target_id) VALUES (?,?,?)",
                (gid, "student", cells[0]),
            )
        conn.execute("INSERT OR IGNORE INTO grade_views (grade_id, student_id, first_open, last_open, open_count,"
                     " title_snapshot, class_snapshot) VALUES (?,?,?,?,1,'期中考试成绩','高一(1)班')",
                     (gid, "2023001", now, now))

    conn.close()
    port = cfg["PORT"]
    print("演示数据已就绪。")
    print(f"学生端 http://127.0.0.1:{port}/login  学号 2023001 / 密码 123456（已设为免改密）")
    print(f"教师端 http://127.0.0.1:{port}/teacher/login  admin / 123456")


if __name__ == "__main__":
    main()
