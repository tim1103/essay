"""查看统计与心跳（§10）：同一文件多次打开累计、±5s、公共资料单列、成绩只记打开。"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta

from .db import STATS_LOCK, execute, get_db, query, query_one, tx
from .utils import new_id, now_iso, parse_ts
from .visibility import scope_matches

BEAT_CAP_SECONDS = 8


# ---------------- 心跳 ----------------

def start_view(file_id: str, student, client_token: str = "") -> dict:
    db = get_db()
    ts = now_iso()
    session_id = new_id()
    title = query_one("SELECT title FROM files WHERE id=?", (file_id,))
    title_snapshot = title["title"] if title else ""
    with STATS_LOCK, tx(db):
        db.execute(
            "UPDATE view_sessions SET active=0 WHERE student_id=? AND file_id=? AND active=1",
            (student["id"], file_id),
        )
        db.execute(
            "INSERT INTO view_sessions (id, file_id, student_id, started_at, last_beat_at, visible, active, client_token)"
            " VALUES (?,?,?,?,?,1,1,?)",
            (session_id, file_id, student["id"], ts, ts, client_token[:64]),
        )
        exists = query_one(
            "SELECT 1 FROM file_views WHERE file_id=? AND student_id=?", (file_id, student["id"]), db
        )
        if exists:
            db.execute(
                "UPDATE file_views SET last_open=?, open_count=open_count+1 WHERE file_id=? AND student_id=?",
                (ts, file_id, student["id"]),
            )
        else:
            db.execute(
                "INSERT INTO file_views (file_id, student_id, first_open, last_open, open_count, total_seconds,"
                " title_snapshot, class_snapshot) VALUES (?,?,?,?,1,0,?,?)",
                (file_id, student["id"], ts, ts, title_snapshot, student["class_name"]),
            )
    return {"session_id": session_id, "server_time": ts}


def beat(session_id: str, student_id: str, visible: bool = True) -> dict:
    db = get_db()
    row = query_one("SELECT * FROM view_sessions WHERE id=? AND student_id=?", (session_id, student_id))
    if row is None or not row["active"]:
        return {"ok": False, "reason": "inactive"}
    ts = now_iso()
    last = parse_ts(row["last_beat_at"]) or parse_ts(ts)
    delta = (parse_ts(ts) - last).total_seconds()
    delta = max(0, min(delta, BEAT_CAP_SECONDS))
    add = int(delta) if (row["visible"] and visible) else 0
    with STATS_LOCK, tx(db):
        db.execute(
            "UPDATE view_sessions SET last_beat_at=?, visible=? WHERE id=?",
            (ts, 1 if visible else 0, session_id),
        )
        if add:
            db.execute(
                "UPDATE file_views SET total_seconds=total_seconds+? WHERE file_id=? AND student_id=?",
                (add, row["file_id"], student_id),
            )
    return {"ok": True, "added": add}


def stop_view(session_id: str, student_id: str) -> dict:
    db = get_db()
    row = query_one("SELECT * FROM view_sessions WHERE id=? AND student_id=?", (session_id, student_id))
    if row is None:
        return {"ok": False}
    ts = now_iso()
    add = 0
    if row["active"] and row["visible"]:
        last = parse_ts(row["last_beat_at"]) or parse_ts(ts)
        add = int(max(0, min((parse_ts(ts) - last).total_seconds(), BEAT_CAP_SECONDS)))
    with STATS_LOCK, tx(db):
        db.execute("UPDATE view_sessions SET active=0, visible=0, last_beat_at=? WHERE id=?", (ts, session_id))
        if add:
            db.execute(
                "UPDATE file_views SET total_seconds=total_seconds+? WHERE file_id=? AND student_id=?",
                (add, row["file_id"], student_id),
            )
    return {"ok": True, "added": add}


def sweep_stale_sessions(minutes: int = 10) -> int:
    """清理超时未心跳的「正在看」会话。

    学生直接关掉平板 / 断网时 pagehide 的 beacon 可能发不出去，
    view_sessions 会永久停在 active=1。后台按 last_beat_at 兜底关闭。
    """
    cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    cur = execute(
        "UPDATE view_sessions SET active=0, visible=0 WHERE active=1 AND last_beat_at < ?", (cutoff,)
    )
    return int(cur.rowcount or 0)


def open_grade(grade_id: int, student) -> dict:
    db = get_db()
    ts = now_iso()
    g = query_one("SELECT title FROM grades WHERE id=?", (grade_id,))
    with STATS_LOCK, tx(db):
        row = query_one("SELECT 1 FROM grade_views WHERE grade_id=? AND student_id=?", (grade_id, student["id"]), db)
        if row:
            db.execute(
                "UPDATE grade_views SET last_open=?, open_count=open_count+1 WHERE grade_id=? AND student_id=?",
                (ts, grade_id, student["id"]),
            )
        else:
            db.execute(
                "INSERT INTO grade_views (grade_id, student_id, first_open, last_open, open_count,"
                " title_snapshot, class_snapshot) VALUES (?,?,?,?,1,?,?)",
                (grade_id, student["id"], ts, ts, g["title"] if g else "", student["class_name"]),
            )
    return {"ok": True}


# ---------------- 报表 ----------------

def _date_clause(field: str, date_from: str, date_to: str) -> tuple[str, list]:
    sql, args = "", []
    if date_from:
        sql += f" AND {field} >= ?"
        args.append(date_from + " 00:00:00")
    if date_to:
        sql += f" AND {field} <= ?"
        args.append(date_to + " 23:59:59")
    return sql, args


def personal_rows(date_from="", date_to="", student_id="", class_name="") -> list[dict]:
    """个人报告：按绑定学生（scope=single）。未打开也列出（是否打开=否）。"""
    sql = """
        SELECT f.id AS file_id, f.title, f.sent_at, f.status, f.bound_student_id,
               s.name AS stu_name, s.class_name AS stu_class,
               v.first_open, v.last_open, v.open_count, v.total_seconds
        FROM files f
        LEFT JOIN students s ON s.id = f.bound_student_id
        LEFT JOIN file_views v ON v.file_id = f.id AND v.student_id = f.bound_student_id
        WHERE f.scope_type = 'single' AND f.kind IN ('file','note')
    """
    args: list = []
    if student_id:
        sql += " AND f.bound_student_id = ?"
        args.append(student_id)
    if class_name:
        sql += " AND s.class_name = ?"
        args.append(class_name)
    sql += " ORDER BY f.sent_at DESC"
    rows = []
    for r in query(sql, args):
        opened = r["open_count"] is not None
        if (date_from or date_to) and not opened:
            continue
        if (date_from or date_to) and r["last_open"]:
            if date_from and r["last_open"] < date_from + " 00:00:00":
                continue
            if date_to and r["last_open"] > date_to + " 23:59:59":
                continue
        rows.append({
            "file": r["title"],
            "student": r["stu_name"] or "（已移除）",
            "sid": r["bound_student_id"] or "",
            "class_name": r["stu_class"] or "",
            "opened": "是" if opened else "否",
            "first_open": r["first_open"] or "",
            "last_open": r["last_open"] or "",
            "count": r["open_count"] or 0,
            "seconds": r["total_seconds"] or 0,
            "duration": _fmt_duration(r["total_seconds"] or 0),
        })
    return rows


def public_rows(date_from="", date_to="", student_id="", class_name="") -> list[dict]:
    """公共资料：按实际查看学生逐人记录（scope != single）。"""
    sql = """
        SELECT f.title, f.sent_at, v.student_id, v.first_open, v.last_open, v.open_count,
               v.total_seconds, v.class_snapshot,
               COALESCE(s.name, '') AS stu_name, COALESCE(s.class_name, v.class_snapshot) AS stu_class
        FROM file_views v
        JOIN files f ON f.id = v.file_id
        LEFT JOIN students s ON s.id = v.student_id
        WHERE f.scope_type <> 'single' AND f.scope_type <> 'none'
    """
    args: list = []
    if student_id:
        sql += " AND v.student_id = ?"
        args.append(student_id)
    if class_name:
        sql += " AND COALESCE(s.class_name, v.class_snapshot) = ?"
        args.append(class_name)
    dsql, dargs = _date_clause("v.last_open", date_from, date_to)
    sql += dsql + " ORDER BY v.last_open DESC"
    rows = []
    for r in query(sql, args + dargs):
        rows.append({
            "file": r["title"],
            "student": r["stu_name"] or "（已移除）",
            "sid": r["student_id"],
            "class_name": r["stu_class"] or "",
            "opened": "是",
            "first_open": r["first_open"],
            "last_open": r["last_open"],
            "count": r["open_count"],
            "seconds": r["total_seconds"],
            "duration": _fmt_duration(r["total_seconds"]),
        })
    return rows


def grade_rows(date_from="", date_to="", student_id="", class_name="") -> list[dict]:
    """成绩：只记打开，无时长。"""
    sql = """
        SELECT g.id AS grade_id, g.title, g.sent_at, gr.student_id,
               COALESCE(s.name,'') AS stu_name, COALESCE(s.class_name,'') AS stu_class,
               v.first_open, v.last_open, v.open_count
        FROM grade_rows gr
        JOIN grades g ON g.id = gr.grade_id
        LEFT JOIN students s ON s.id = gr.student_id
        LEFT JOIN grade_views v ON v.grade_id = g.id AND v.student_id = gr.student_id
        WHERE g.status IN ('published','withdrawn','deleted') AND gr.student_id IS NOT NULL
    """
    args: list = []
    if student_id:
        sql += " AND gr.student_id = ?"
        args.append(student_id)
    if class_name:
        sql += " AND s.class_name = ?"
        args.append(class_name)
    sql += " ORDER BY g.sent_at DESC"
    rows = []
    for r in query(sql, args):
        opened = r["open_count"] is not None
        if (date_from or date_to) and not opened:
            continue
        if (date_from or date_to) and r["last_open"]:
            if date_from and r["last_open"] < date_from + " 00:00:00":
                continue
            if date_to and r["last_open"] > date_to + " 23:59:59":
                continue
        rows.append({
            "file": r["title"],
            "student": r["stu_name"] or "（已移除）",
            "sid": r["student_id"],
            "class_name": r["stu_class"] or "",
            "opened": "是" if opened else "否",
            "first_open": r["first_open"] or "",
            "last_open": r["last_open"] or "",
            "count": r["open_count"] or 0,
            "seconds": None,
            "duration": "—",
        })
    return rows


def _fmt_duration(seconds: int) -> str:
    seconds = int(seconds or 0)
    if seconds < 60:
        return f"{seconds} 秒"
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h} 小时 {m} 分"
    return f"{m} 分 {s} 秒"


def class_summary(date_from="", date_to="", class_name="") -> list[dict]:
    """班级汇总：发布数（授权文件数）、打开人数/率、累计时长、成绩打开率。

    日期区间同时约束「发布」与「打开」：只按打开时间筛会让分母（发布数）
    仍是全量，打开率被系统性低估/高估。
    """
    students = query("SELECT * FROM students WHERE is_active=1")
    classes = sorted({s["class_name"] for s in students if s["class_name"]})
    if class_name:
        classes = [c for c in classes if c == class_name]

    files = query("SELECT * FROM files WHERE status='published' AND kind='file'")
    targets_cache: dict[str, list] = {}
    views = {(r["file_id"], r["student_id"]): r for r in query("SELECT * FROM file_views")}
    grade_targets: dict[int, list] = {}
    grades = query("SELECT * FROM grades WHERE status='published'")
    grade_view = {(r["grade_id"], r["student_id"]): r for r in query("SELECT * FROM grade_views")}
    grade_row_pairs = {(r["grade_id"], r["student_id"]) for r in query("SELECT grade_id, student_id FROM grade_rows WHERE student_id IS NOT NULL")}

    out = []
    for cls in classes:
        members = [s for s in students if s["class_name"] == cls]
        member_ids = {s["id"] for s in members}
        published_pairs = 0
        opened_pairs = 0
        opened_students = set()
        total_seconds = 0

        for f in files:
            if f["id"] not in targets_cache:
                targets_cache[f["id"]] = query(
                    "SELECT target_type, target_id FROM file_scope_targets WHERE file_id=?", (f["id"],)
                )
            # 发布日不在区间内的文件不进分母
            if date_from and (f["sent_at"] or "") < date_from + " 00:00:00":
                continue
            if date_to and (f["sent_at"] or "") > date_to + " 23:59:59":
                continue
            for s in members:
                if not scope_matches(s, f["scope_type"], f["bound_student_id"], targets_cache[f["id"]]):
                    continue
                published_pairs += 1
                v = views.get((f["id"], s["id"]))
                if v:
                    if date_from and v["last_open"] < date_from + " 00:00:00":
                        continue
                    if date_to and v["last_open"] > date_to + " 23:59:59":
                        continue
                    opened_pairs += 1
                    opened_students.add(s["id"])
                    total_seconds += v["total_seconds"] or 0

        grade_pairs = 0
        grade_opened = 0
        for g in grades:
            if date_from and (g["sent_at"] or "") < date_from + " 00:00:00":
                continue
            if date_to and (g["sent_at"] or "") > date_to + " 23:59:59":
                continue
            if g["id"] not in grade_targets:
                grade_targets[g["id"]] = query(
                    "SELECT target_type, target_id FROM grade_scope_targets WHERE grade_id=?", (g["id"],)
                )
            for s in members:
                if (g["id"], s["id"]) not in grade_row_pairs:
                    continue
                if not scope_matches(s, g["scope_type"], None, grade_targets[g["id"]]):
                    continue
                grade_pairs += 1
                if (g["id"], s["id"]) in grade_view:
                    grade_opened += 1

        rate = round(opened_pairs / published_pairs * 100, 1) if published_pairs else 0.0
        grate = round(grade_opened / grade_pairs * 100, 1) if grade_pairs else 0.0
        out.append({
            "class_name": cls,
            "students": len(members),
            "published": published_pairs,
            "opened_students": len(opened_students),
            "opened_pairs": opened_pairs,
            "open_rate": rate,
            "total_seconds": total_seconds,
            "duration": _fmt_duration(total_seconds),
            "grade_rate": grate,
        })
    return out


# ---------------- 导出 ----------------

EXPORT_COLUMNS = ["文件名", "学生", "学号", "班级", "是否打开", "首次打开", "最近打开", "打开次数", "累计时长", "累计秒"]


def export_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(EXPORT_COLUMNS)
    for r in rows:
        writer.writerow([
            r.get("file", ""), r.get("student", ""), r.get("sid", ""), r.get("class_name", ""),
            r.get("opened", ""), r.get("first_open", ""), r.get("last_open", ""),
            r.get("count", ""), r.get("duration", ""),
            "" if r.get("seconds") is None else r.get("seconds"),
        ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def export_xlsx(rows: list[dict], sheet_title: str = "统计") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    ws.append(EXPORT_COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1E3A5F")
    for r in rows:
        ws.append([
            r.get("file", ""), r.get("student", ""), r.get("sid", ""), r.get("class_name", ""),
            r.get("opened", ""), r.get("first_open", ""), r.get("last_open", ""),
            r.get("count", ""), r.get("duration", ""),
            "" if r.get("seconds") is None else r.get("seconds"),
        ])
    widths = [34, 12, 12, 14, 10, 20, 20, 10, 14, 10]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[chr(64 + i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def class_summary_rows(summary: list[dict]) -> list[dict]:
    return [{
        "file": "班级汇总",
        "student": s["class_name"],
        "sid": "",
        "class_name": s["class_name"],
        "opened": f"{s['opened_students']}/{s['students']}",
        "first_open": "",
        "last_open": "",
        "count": s["published"],
        "duration": s["duration"],
        "seconds": s["total_seconds"],
    } for s in summary]


# 班级汇总是聚合口径，不能复用明细表头（"发布数"被导出成"打开次数"）
CLASS_EXPORT_COLUMNS = ["班级", "学生数", "发布数", "打开人数", "打开份次", "打开率", "累计时长", "累计秒", "成绩打开率"]


def _class_row_values(s: dict) -> list:
    return [
        s["class_name"], s["students"], s["published"], s["opened_students"],
        s["opened_pairs"], f"{s['open_rate']}%", s["duration"], s["total_seconds"],
        f"{s['grade_rate']}%",
    ]


def export_class_csv(summary: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CLASS_EXPORT_COLUMNS)
    for s in summary:
        writer.writerow(_class_row_values(s))
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def export_class_xlsx(summary: list[dict], sheet_title: str = "班级汇总") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    ws.append(CLASS_EXPORT_COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1E3A5F")
    for s in summary:
        ws.append(_class_row_values(s))
    for i, w in enumerate([18, 10, 10, 10, 10, 10, 14, 10, 12], start=1):
        ws.column_dimensions[chr(64 + i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def validate_date_range(date_from: str, date_to: str) -> str | None:
    """统计日期参数校验：非法格式返回错误文案（接口应返回 400，而不是静默空表）。"""
    for value in (date_from, date_to):
        if not value:
            continue
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return f"日期格式不合法：{value}（应为 YYYY-MM-DD）"
    if date_from and date_to and date_from > date_to:
        return "开始日期不能晚于结束日期"
    return None
