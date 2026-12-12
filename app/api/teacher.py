"""教师端页面。"""
from __future__ import annotations

import os
import shutil

from flask import Blueprint, current_app, redirect, render_template, request, url_for

from .. import convert
from ..db import query, query_one, scalar
from ..folders import build_tree, flatten, path_of
from ..matching import MATCH_LABEL
from ..security import current_teacher, teacher_required
from ..settings_resolver import DEFAULTS, KEY_META, effective_settings, scope_rows
from ..stats import (class_summary, grade_rows, personal_rows, public_rows,
                     validate_date_range)
from ..utils import FORMAT_LABEL, human_size, now_iso
from ..visibility import REASON_TEXT, SCOPE_LABEL, bulk_unread_counts

bp = Blueprint("teacher", __name__, url_prefix="/teacher")

NAV = [
    ("dashboard", "仪表盘", "/teacher/"),
    ("students", "学生名单", "/teacher/students"),
    ("folders", "文件夹", "/teacher/folders"),
    ("upload", "上传文件", "/teacher/upload"),
    ("files", "文件与数据", "/teacher/files"),
    ("grades", "成绩下发", "/teacher/grades"),
    ("notes", "纯文本", "/teacher/notes"),
    ("announcement", "公告", "/teacher/announcement"),
    ("controls", "功能管控", "/teacher/controls"),
    ("ai_config", "AI 服务", "/teacher/ai"),
    ("plugins", "插件", "/teacher/plugins"),
    ("recycle", "回收站", "/teacher/recycle"),
    ("sso_logs", "外部登录日志", "/teacher/sso-logs"),
    ("settings", "设置", "/teacher/settings"),
]


@bp.app_context_processor
def _nav():
    # NAV 里是根路径形式的 href；子路径部署（/battle）时补上 SCRIPT_NAME，
    # 否则每次点菜单都要先吃一次 302 重定向。
    script = request.script_root or ""
    return {
        "teacher_nav": [(k, label, script + href) for k, label, href in NAV],
        # 插件声明的教师端入口（左侧导航里的「插件面板」分组）
        "plugin_teacher_views": _plugin_teacher_views(),
    }


def _plugin_teacher_views() -> list[dict]:
    """收集插件声明的教师端入口，供左侧导航使用。

    与学生端 ``_plugin_student_views`` 同一套规则：
    - ``visible_control`` 指定的管控项为假时，入口隐藏（管控开关存在插件自己的库里，主站只读值）；
    - ``mode=inline`` 片段内联到教师端外壳；``mode=page`` 独立整页，用 iframe 承载，
      这样插件不用改一行代码也能留在教师端的导航与框架里。
    """
    from ..plugins import get_registry

    try:
        registry = get_registry()
    except Exception:
        return []
    out = []
    for handle, view in registry.teacher_views():
        if view.visible_control:
            try:
                ctrl = next((c for c in handle.manifest.controls if c.key == view.visible_control), None)
                default = ctrl.default if ctrl is not None else True
                if not handle.ctx.settings.get(view.visible_control, default):
                    continue
            except Exception:
                pass
        out.append({
            "pid": handle.pid,
            "plugin": handle.manifest.name,
            "key": view.key,
            "entry": f"plug_{handle.pid}_{view.key}",
            "title": view.title,
            "path": view.path if str(view.path or "/").startswith("/") else "/" + str(view.path),
            "mode": view.mode,
            # 插件自报的角标（ctx.badge(n)）：挂在该插件第一个入口上
            "badge": getattr(handle, "badge", 0) if view is handle.manifest.teacher_views[0] else 0,
        })
    return out


@bp.get("/")
@teacher_required
def dashboard():
    today = now_iso()[:10]
    stats = {
        "students": scalar("SELECT COUNT(*) FROM students WHERE is_active=1"),
        "files": scalar("SELECT COUNT(*) FROM files WHERE status='published' AND kind='file'"),
        "notes": scalar("SELECT COUNT(*) FROM files WHERE status='published' AND kind='note'"),
        "grades": scalar("SELECT COUNT(*) FROM grades WHERE status='published'"),
        # 今日发布 = 纯文本 + 成绩 + 文件（与下方「累计」口径一致）
        "today": scalar("SELECT COUNT(*) FROM files WHERE status='published' AND substr(sent_at,1,10)=?", (today,), default=0)
        + scalar("SELECT COUNT(*) FROM grades WHERE status='published' AND substr(sent_at,1,10)=?", (today,), default=0),
        "views_today": scalar("SELECT COUNT(*) FROM file_views WHERE substr(last_open,1,10)=?", (today,), default=0),
        "recycle": scalar("SELECT COUNT(*) FROM files WHERE status='deleted' AND purged=0"),
        "convert_failed": scalar("SELECT COUNT(*) FROM files WHERE preview_status='failed' AND status<>'deleted'"),
        "convert_pending": convert.pending_count(),
    }
    try:
        usage = shutil.disk_usage(current_app.config["DATA_DIR"])
        # 已用 = 总容量 - 可用（含系统保留块），否则「总 124.9 · 余 118.4 · 已用 0.1%」会自相矛盾
        disk = {"total": human_size(usage.total), "free": human_size(usage.free),
                "used_pct": round((usage.total - usage.free) / usage.total * 100, 1) if usage.total else 0}
    except OSError:
        disk = {"total": "-", "free": "-", "used_pct": 0}

    unread_map = bulk_unread_counts()
    unread_students = sum(1 for v in unread_map.values() if v > 0)

    recent_fail = query("SELECT * FROM sso_logs WHERE reason<>'OK' ORDER BY id DESC LIMIT 5")
    recent_audit = query("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 8")
    failed_files = query(
        "SELECT id, title, preview_error FROM files WHERE preview_status='failed' AND status<>'deleted' ORDER BY created_at DESC LIMIT 5"
    )

    # 待处理文件（自动识别未解决 → 仅教师可见）
    stats["pending"] = scalar(
        "SELECT COUNT(*) FROM files WHERE status='published' AND scope_type='none' "
        "AND IFNULL(match_status,'') IN ('unmatched','dup_name','multi_match','conflict')",
        default=0,
    )
    stats["sso_fail_today"] = scalar(
        "SELECT COUNT(*) FROM sso_logs WHERE reason<>'OK' AND substr(ts,1,10)=?", (today,), default=0
    )

    # 近 14 天趋势（发布数 / 打开次数）
    from datetime import date, timedelta

    today_d = date.today()
    day_list = [(today_d - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(13, -1, -1)]
    pub_map = {r["d"]: r["c"] for r in query(
        "SELECT substr(sent_at,1,10) d, COUNT(*) c FROM files "
        "WHERE status='published' AND substr(sent_at,1,10)>=? GROUP BY d", (day_list[0],))}
    open_map = {r["d"]: r["c"] for r in query(
        "SELECT substr(last_open,1,10) d, COUNT(*) c FROM file_views "
        "WHERE substr(last_open,1,10)>=? GROUP BY d", (day_list[0],))}
    trend = [
        {"d": d, "label": d[5:], "pub": pub_map.get(d, 0), "open": open_map.get(d, 0)}
        for d in day_list
    ]
    chart = _trend_chart(trend)

    # 告警汇总
    alerts = []
    if stats["convert_failed"]:
        alerts.append({"level": "danger", "title": "文档转换失败",
                       "desc": f"{stats['convert_failed']} 个文件转 PDF 失败，学生端显示“转换失败”",
                       "href": url_for("teacher.files", convert="failed"), "link": "去重试"})
    if stats["pending"]:
        alerts.append({"level": "warn", "title": "待处理文件未绑定",
                       "desc": f"{stats['pending']} 份文件的学生归属未确定（未匹配/重名/多匹配），当前仅教师可见",
                       "href": url_for("teacher.files", status="pending"), "link": "去处理"})
    if stats["sso_fail_today"]:
        alerts.append({"level": "warn", "title": "外部登录失败",
                       "desc": f"今日 {stats['sso_fail_today']} 次外部跳转登录失败",
                       "href": url_for("teacher.sso_logs"), "link": "看日志"})
    if disk.get("used_pct", 0) and disk["used_pct"] >= 85:
        alerts.append({"level": "danger", "title": "磁盘空间不足",
                       "desc": f"数据盘已用 {disk['used_pct']}%，剩余 {disk['free']}",
                       "href": url_for("teacher.recycle"), "link": "清回收站"})

    return render_template(
        "teacher/dashboard.html", active="dashboard", stats=stats, disk=disk,
        unread_students=unread_students, recent_fail=recent_fail, recent_audit=recent_audit,
        failed_files=failed_files, now=now_iso(), trend=trend, chart=chart, alerts=alerts,
    )


def _trend_chart(trend: list[dict]) -> dict:
    """把 14 天数据换算成 SVG 坐标（viewBox 1000×240），服务端算好，前端零依赖。"""
    w, h = 1000, 240
    pad_l, pad_r, pad_t, pad_b = 34, 12, 14, 12  # 左侧留出纵轴刻度文字的槽位
    peak = max([max(t["pub"], t["open"]) for t in trend] + [1])
    # 取整到好看的刻度
    step = 1
    for cand in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000):
        if peak <= cand * 4:
            step = cand
            break
    top = step * max(1, -(-peak // step))
    n = len(trend)
    span = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    def xy(i: int, v: float) -> tuple[float, float]:
        x = pad_l + (span * i / (n - 1) if n > 1 else span / 2)
        y = pad_t + plot_h - (plot_h * v / top)
        return round(x, 1), round(y, 1)

    pub_pts = [xy(i, t["pub"]) for i, t in enumerate(trend)]
    open_pts = [xy(i, t["open"]) for i, t in enumerate(trend)]
    pub_line = " ".join(f"{x},{y}" for x, y in pub_pts)
    open_line = " ".join(f"{x},{y}" for x, y in open_pts)
    pub_area = f"{pad_l},{pad_t + plot_h} " + pub_line + f" {pad_l + span},{pad_t + plot_h}"
    grid = [{"y": round(pad_t + plot_h - plot_h * k / 2, 1), "v": int(top * k / 2)} for k in (0, 1, 2)]
    idxs = [i for i in range(n) if i % 4 == 0 and i <= n - 3] or [0]
    if idxs[-1] != n - 1:
        idxs.append(n - 1)
    ticks = [{"x": pub_pts[i][0], "label": trend[i]["label"]} for i in idxs]
    return {
        "w": w, "h": h, "pub_line": pub_line, "open_line": open_line, "pub_area": pub_area,
        "x0": pad_l, "x1": w - pad_r,
        "last_pub": pub_pts[-1], "last_open": open_pts[-1],
        "grid": grid, "ticks": ticks, "total_pub": sum(t["pub"] for t in trend),
        "total_open": sum(t["open"] for t in trend), "peak": top,
    }


# ---------------- 学生名单 ----------------

@bp.get("/students")
@teacher_required
def students():
    q = (request.args.get("q") or "").strip()
    cls = request.args.get("class") or ""
    sql = "SELECT * FROM students WHERE 1=1"
    args: list = []
    if q:
        sql += " AND (id LIKE ? OR name LIKE ? OR IFNULL(exam_no,'') LIKE ?)"
        args += [f"%{q}%"] * 3
    if cls:
        sql += " AND class_name=?"
        args.append(cls)
    sql += " ORDER BY class_name, id"
    rows = query(sql, args)
    classes = [r["class_name"] for r in query("SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")]
    return render_template(
        "teacher/students.html", active="students", rows=rows, q=q, cls=cls, classes=classes, total=len(rows),
    )


# ---------------- 文件夹 ----------------

@bp.get("/folders")
@teacher_required
def folders():
    tree = build_tree()

    def count_files(nodes):
        for n in nodes:
            n["file_count"] = scalar("SELECT COUNT(*) FROM files WHERE folder_id=? AND status<>'deleted'", (n["id"],), default=0)
            count_files(n["children"])

    # 必须先算好 file_count 再 flatten（flatten 会复制节点，晚算就拿不到计数）
    count_files(tree)
    flat = flatten(tree)
    return render_template("teacher/folders.html", active="folders", tree=tree, flat=flat)


# ---------------- 上传 ----------------

@bp.get("/upload")
@teacher_required
def upload():
    from ..uploads import create_session

    token = create_session(current_app)
    tree = build_tree()
    return render_template(
        "teacher/upload.html", active="upload", token=token, tree=tree, flat=flatten(tree),
        classes=[r["class_name"] for r in query(
            "SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")],
        students=[dict(r) for r in query("SELECT id, name, class_name FROM students WHERE is_active=1 ORDER BY class_name, id")],
        limits={
            "file": human_size(current_app.config["MAX_FILE_BYTES"]),
            "audio": human_size(current_app.config["MAX_AUDIO_BYTES"]),
            "video": human_size(current_app.config["MAX_VIDEO_BYTES"]),
            "zip": human_size(current_app.config["MAX_ZIP_BYTES"]),
            "zip_total": human_size(current_app.config["ZIP_MAX_TOTAL_BYTES"]),
        },
    )


# ---------------- 文件管理 ----------------

@bp.get("/files")
@teacher_required
def files():
    status = request.args.get("status") or "published"
    scope = request.args.get("scope") or ""
    folder = request.args.get("folder") or ""
    convert = request.args.get("convert") or ""
    q = (request.args.get("q") or "").strip()
    try:
        page = max(1, int(request.args.get("page") or 1))
    except ValueError:
        page = 1
    per_page = 50
    try:
        folder_id_int = int(folder) if folder and folder != "root" else None
    except (TypeError, ValueError):
        return render_template("error.html", title="参数不合法", message="文件夹参数必须是数字。"), 400

    where = ["f.kind='file'"]
    args: list = []
    if status == "pending":
        where.append("f.status='published' AND f.scope_type='none'"
                     " AND IFNULL(f.match_status,'') IN ('unmatched','dup_name','multi_match','conflict')")
    elif status and status != "all":
        where.append("f.status=?")
        args.append(status)
    if scope:
        where.append("f.scope_type=?")
        args.append(scope)
    if folder == "root":
        where.append("f.folder_id IS NULL")
    elif folder:
        where.append("f.folder_id=?")
        args.append(folder_id_int)
    if convert == "failed":
        where.append("f.preview_status='failed' AND f.status<>'deleted'")
    if q:
        where.append("(f.title LIKE ? OR IFNULL(f.orig_name,'') LIKE ?)")
        args += [f"%{q}%", f"%{q}%"]
    sql_where = " AND ".join(where)

    total = scalar(f"SELECT COUNT(*) FROM files f WHERE {sql_where}", args, default=0)
    rows = query(
        f"SELECT f.*, s.name AS stu_name, s.class_name AS stu_class FROM files f"
        f" LEFT JOIN students s ON s.id=f.bound_student_id WHERE {sql_where}"
        f" ORDER BY f.sent_at DESC, f.batch_id DESC, f.id LIMIT ? OFFSET ?",
        args + [per_page, (page - 1) * per_page],
    )
    # —— 查看统计合并：每行阅读进度 + 顶部 KPI + 班级汇总，口径与明细 API 一致（按人数、复用 scope_matches）——
    from ..visibility import scope_matches as _scope_matches
    all_students = [dict(r) for r in query(
        "SELECT id, name, class_name FROM students WHERE is_active=1 ORDER BY class_name, id")]
    # 当前页文件的可见目标与打开记录，一次性取出避免 N+1
    page_ids = [dict(r)["id"] for r in rows]
    targets_by_file: dict = {}
    viewed_by_file: dict = {}
    if page_ids:
        marks = ",".join("?" for _ in page_ids)
        for t in query(f"SELECT file_id, target_type, target_id FROM file_scope_targets WHERE file_id IN ({marks})", page_ids):
            targets_by_file.setdefault(t["file_id"], []).append(t)
        for v in query(f"SELECT file_id, student_id FROM file_views WHERE file_id IN ({marks})", page_ids):
            viewed_by_file.setdefault(v["file_id"], set()).add(v["student_id"])

    def read_info(f: dict) -> dict:
        """某文件：可见人数 total、打开人数 opened、打开率 rate（按人数）。"""
        tg = targets_by_file.get(f["id"], [])
        vw = viewed_by_file.get(f["id"], set())
        vis = [s for s in all_students
               if _scope_matches(s, f["scope_type"], f["bound_student_id"], tg)]
        total_v = len(vis)
        opened_v = sum(1 for s in vis if s["id"] in vw)
        return {"total": total_v, "opened": opened_v,
                "rate": round(opened_v / total_v * 100) if total_v else 0}

    # 按「一次上传批次」聚合同批个人报告，供模板在同一张表里折叠显示。
    # 用 itertools.groupby（相邻分组）而非 Jinja groupby，保持 sent_at 时间序不被打乱。
    from itertools import groupby as _groupby
    dict_rows = []
    for r in rows:
        d = dict(r)
        if d.get("batch_id") is None:
            d["batch_id"] = ""
        d["read"] = read_info(d)
        dict_rows.append(d)
    display_groups = []
    for batch, grp in _groupby(dict_rows, key=lambda r: r["batch_id"]):
        items = list(grp)
        is_personal = bool(batch) and len(items) >= 2 and all(
            it["scope_type"] == "single" for it in items)
        display_groups.append({"batch": batch, "items": items, "is_personal": is_personal})

    # 顶部 KPI
    published_n = scalar("SELECT COUNT(*) FROM files WHERE status='published' AND kind='file'", default=0)
    convert_failed = scalar("SELECT COUNT(*) FROM files WHERE preview_status='failed' AND status<>'deleted'", default=0)
    unread_map = bulk_unread_counts()
    unread_students = sum(1 for v in unread_map.values() if v > 0)
    # 平均打开率（按人数）：所有已发布文件里，可见配对中打开过的占比
    all_files = query("SELECT id, scope_type, bound_student_id FROM files WHERE status='published' AND kind='file'")
    all_targets: dict = {}
    for t in query("SELECT file_id, target_type, target_id FROM file_scope_targets"):
        all_targets.setdefault(t["file_id"], []).append(t)
    all_viewed = query("SELECT file_id, student_id FROM file_views")
    viewed_pairs = {(v["file_id"], v["student_id"]) for v in all_viewed}
    pair_total = pair_opened = 0
    for f in all_files:
        for s in all_students:
            if not _scope_matches(s, f["scope_type"], f["bound_student_id"], all_targets.get(f["id"], [])):
                continue
            pair_total += 1
            if (f["id"], s["id"]) in viewed_pairs:
                pair_opened += 1
    avg_rate = round(pair_opened / pair_total * 100) if pair_total else 0

    # 班级汇总（复用 stats.class_summary）
    class_cards = class_summary()
    folder_names = {r["id"]: r["name"] for r in query("SELECT id, name FROM folders")}
    targets_map = {fid: "|".join(t["target_id"] for t in rows_) for fid, rows_ in targets_by_file.items()}
    page_count = max(1, (total + per_page - 1) // per_page)
    return render_template(
        "teacher/files.html", active="files", rows=rows, display_groups=display_groups, status=status, scope=scope,
        folder=folder, convert=convert, q=q, page=page, page_count=page_count, total=total,
        match_label=MATCH_LABEL, targets_map=targets_map,
        flat=flatten(build_tree()), folder_names=folder_names, scope_label=SCOPE_LABEL,
        students=all_students,
        classes=[r["class_name"] for r in query(
            "SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")],
        kpi={"published": published_n, "avg_rate": avg_rate,
             "unread_students": unread_students, "convert_failed": convert_failed},
        class_cards=class_cards,
    )


# ---------------- 成绩下发 ----------------

@bp.get("/grades")
@teacher_required
def grades():
    rows = query("SELECT * FROM grades ORDER BY id DESC")
    counts = {
        r["grade_id"]: {"n": r["n"], "matched": r["matched"] or 0}
        for r in query(
            "SELECT grade_id, COUNT(*) AS n, SUM(CASE WHEN student_id IS NOT NULL THEN 1 ELSE 0 END) AS matched"
            " FROM grade_rows GROUP BY grade_id"
        )
    }
    opened = {r["grade_id"]: r["n"] for r in query("SELECT grade_id, COUNT(DISTINCT student_id) AS n FROM grade_views GROUP BY grade_id")}
    return render_template("teacher/grades.html", active="grades", rows=rows, counts=counts,
                           opened=opened, scope_label=SCOPE_LABEL)


@bp.get("/grades/<int:gid>")
@teacher_required
def grade_view(gid: int):
    """教师查看已发布成绩的全部行；学生端仍只看到本人一行。"""
    from flask import abort

    import json

    g = query_one("SELECT * FROM grades WHERE id=? AND status<>'deleted'", (gid,))
    if g is None:
        abort(404)
    header = json.loads(g["header_json"] or "[]")
    db_rows = query(
        "SELECT r.id, r.student_id, r.row_json, r.match_status, r.raw_name, r.raw_class, r.raw_no,"
        " s.name AS stu_name, s.class_name AS stu_class"
        " FROM grade_rows r LEFT JOIN students s ON s.id=r.student_id"
        " WHERE r.grade_id=? ORDER BY r.id", (gid,))
    items = []
    for r in db_rows:
        items.append({
            "id": r["id"], "student_id": r["student_id"],
            "cells": json.loads(r["row_json"] or "[]"),
            "match_status": r["match_status"], "raw_name": r["raw_name"],
            "raw_class": r["raw_class"], "raw_no": r["raw_no"],
            "stu_name": r["stu_name"], "stu_class": r["stu_class"],
        })
    opened = scalar("SELECT COUNT(DISTINCT student_id) FROM grade_views WHERE grade_id=?", (gid,)) or 0
    return render_template(
        "teacher/grade_view.html", active="grades", g=g, header=header, items=items,
        opened=opened, total=len(items), matched=sum(1 for it in items if it["student_id"]),
        scope_label=SCOPE_LABEL,
    )


@bp.get("/grades/new")
@teacher_required
def grades_new():
    return render_template(
        "teacher/grade_wizard.html", active="grades", flat=flatten(build_tree()), scope_label=SCOPE_LABEL,
        limits={
            "file": human_size(current_app.config["MAX_FILE_BYTES"]),
        },
        classes=[r["class_name"] for r in query(
            "SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")],
        students=[dict(r) for r in query("SELECT id, name, class_name FROM students WHERE is_active=1 ORDER BY class_name, id")],
    )


# ---------------- 纯文本 ----------------

@bp.get("/notes")
@teacher_required
def notes():
    rows = query("SELECT * FROM files WHERE kind='note' AND status<>'deleted' ORDER BY created_at DESC")
    note_ids = [r["id"] for r in rows]
    targets_map: dict = {}
    if note_ids:
        marks = ",".join("?" for _ in note_ids)
        for t in query(
            f"SELECT file_id, target_type, target_id FROM file_scope_targets WHERE file_id IN ({marks})",
            note_ids,
        ):
            targets_map.setdefault(t["file_id"], []).append(t["target_id"])
    targets_map = {k: "|".join(v) for k, v in targets_map.items()}
    return render_template(
        "teacher/notes.html", active="notes", rows=rows, flat=flatten(build_tree()), scope_label=SCOPE_LABEL,
        targets_map=targets_map,
        classes=[r["class_name"] for r in query(
            "SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")],
        students=[dict(r) for r in query("SELECT id, name, class_name FROM students WHERE is_active=1 ORDER BY class_name, id")],
    )


# ---------------- 统计 ----------------

@bp.get("/stats")
@teacher_required
def stats_page():
    tab = request.args.get("tab") or "personal"
    date_from = request.args.get("from") or ""
    date_to = request.args.get("to") or ""
    sid = request.args.get("student") or ""
    cls = request.args.get("class") or ""
    date_err = validate_date_range(date_from, date_to)
    if date_err:
        return render_template("error.html", title="日期不合法", message=date_err), 400
    if tab == "public":
        rows = public_rows(date_from, date_to, sid, cls)
    elif tab == "grades":
        rows = grade_rows(date_from, date_to, sid, cls)
    elif tab == "class":
        rows = class_summary(date_from, date_to, cls)
    else:
        rows = personal_rows(date_from, date_to, sid, cls)
    return render_template(
        "teacher/stats.html", active="stats", tab=tab, rows=rows, date_from=date_from,
        date_to=date_to, sid=sid, cls=cls,
        students=query("SELECT id, name, class_name FROM students ORDER BY class_name, id"),
        classes=[r["class_name"] for r in query("SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")],
    )


# ---------------- 公告 ----------------

@bp.get("/announcement")
@teacher_required
def announcement():
    from .. import ai as ai_mod

    row = query_one("SELECT * FROM announcement WHERE id=1")
    ai_ready = ai_mod.is_ready(current_app.config["DATA_DIR"])
    return render_template("teacher/announcement.html", active="announcement", ann=row,
                           ai_ready=ai_ready)


# ---------------- 功能管控 ----------------

def _source_label(src: str) -> str:
    """把内部来源标识翻译为教师可读文案。"""
    if not src or src == "default":
        return "默认（未设置）"
    if src == "global":
        return "全局默认"
    return src


@bp.get("/controls")
@teacher_required
def controls():
    scope_type = request.args.get("scope") or "global"
    scope_id = request.args.get("scope_id") or ""
    if scope_type == "global":
        scope_id = ""
    overrides = scope_rows(scope_type, scope_id)
    preview_sid = request.args.get("preview_student") or ""
    preview = None
    if preview_sid:
        stu = query_one("SELECT * FROM students WHERE id=?", (preview_sid,))
        if stu:
            vals, sources = effective_settings(stu, with_sources=True)
            preview = {
                "student": stu, "vals": vals,
                "sources": {k: _source_label(v) for k, v in sources.items()},
            }

    meta_groups = [
        (gname, [k for k, v in KEY_META.items() if v["group"] == gname])
        for gname in ["显示与访问", "格式开关", "时间窗口"]
    ]
    classes = [r["class_name"] for r in query("SELECT DISTINCT class_name FROM students WHERE class_name<>'' ORDER BY class_name")]
    return render_template(
        "teacher/controls.html", active="controls", keys=KEY_META, defaults=DEFAULTS, meta_groups=meta_groups,
        scope_type=scope_type, scope_id=scope_id, overrides=overrides,
        students=[dict(r) for r in query("SELECT id, name, class_name FROM students WHERE is_active=1 ORDER BY class_name, id")],
        preview=preview, preview_sid=preview_sid,
    )


# ---------------- 插件管理 ----------------

@bp.get("/plugins")
@teacher_required
def plugins_page():
    """插件管理页：上传安装 / 启停 / 升级 / 回滚 / 卸载 / 日志。"""
    from ..plugins import get_registry

    registry = get_registry()
    known = {r["id"]: dict(r) for r in query("SELECT * FROM plugins")}
    pids = sorted(set(list(known.keys()) + registry.ids()))
    items = []
    from ..plugins.loader import list_versions
    from ..plugins.manifest import PERMISSIONS

    for pid in pids:
        handle = registry.get(pid)
        meta = known.get(pid, {})
        versions = list_versions(current_app, pid)
        perms = (handle.manifest.permissions if handle else [])
        cur_ver = (handle.version if handle else meta.get("version", ""))
        items.append({
            "id": pid,
            "name": (handle.manifest.name if handle else (meta.get("name") or pid)),
            "version": cur_ver,
            "author": (handle.manifest.author if handle else meta.get("author", "")),
            "description": (handle.manifest.description if handle else meta.get("description", "")),
            "enabled": handle is not None,
            "permissions": perms,
            # 中文说明：列表页直接显示英文权限码（students.read、audit.write），
            # 老师看不懂。英文码放在 title 里悬停可见，便于作者核对 manifest。
            "permission_labels": [PERMISSIONS.get(p, p) for p in perms],
            "apis": ([a.name for a in handle.manifest.apis] if handle else []),
            "views": ([v.title for v in handle.manifest.teacher_views + handle.manifest.student_views]
                       if handle else []),
            # 教师端入口（左侧导航与「打开面板」按钮都指向这里）
            # 这里传逗号分隔的纯字符串而不是 JSON：tojson 不会转义双引号，
            # 直接塞进 HTML 属性会把属性截断。
            "teacher_keys": (",".join(v.key for v in handle.manifest.teacher_views)
                             if handle else ""),
            "controls": (len(handle.manifest.controls) if handle else 0),
            "error": meta.get("error", ""),
            "installed_at": meta.get("installed_at", ""),
            "db_status": meta.get("status", ""),
            "versions": versions,
            # 回滚下拉的默认项：上一个版本，而不是当前版本。
            # 默认选中当前版本时点「切回」是空操作（确认框问"切回 v2.0？"而当前就是 2.0）。
            "rollback_default": next((v for v in reversed(versions) if v != cur_ver),
                                     (versions[0] if versions else "")),
            # 能不能回滚：至少要有两个历史版本，且当前不是"异常"状态
            "can_rollback": len(versions) > 1,
            # "重新加载"只给加载失败（status=error）用；正常停用的仍然显示"启用"
            "retryable": handle is None and bool(versions) and meta.get("status") == "error",
        })
    # 真实上限由后端注入：模板里写死"包上限 50MB / 2000 条目 / 单文件 32MB /
    # 解压后 256MB"，管理员改过 config.ini 的 max_package_mb 后页面就在说谎。
    from ..plugins.manifest import (MAX_ENTRIES, MAX_ENTRY_BYTES, MAX_TOTAL_BYTES)

    limits = {
        "package_mb": int(current_app.config.get("PLUGIN_MAX_PACKAGE_BYTES")
                          or 50 * 1024 * 1024) // 1024 // 1024,
        "entries": MAX_ENTRIES,
        "entry_mb": MAX_ENTRY_BYTES // 1024 // 1024,
        "total_mb": MAX_TOTAL_BYTES // 1024 // 1024,
    }
    return render_template("teacher/plugins.html", active="plugins", items=items,
                           plugin_enabled=current_app.config.get("PLUGIN_ENABLED", True),
                           limits=limits)


# ---------------- 教师端插件页面 ----------------

@bp.get("/plug/<pid>/<key>")
@teacher_required
def plugin_view(pid: str, key: str):
    """教师端插件页面：统一在教师端外壳里打开。

    之前各插件页面是彼此独立的整页，老师要自己记住入口在哪、点进去也不知道怎么回来。
    现在所有插件的教师端页面都挂进左侧导航（见 base.html 的「插件面板」分组），
    无论插件把页面写成整页（mode=page）还是片段（mode=inline），
    打开后左侧导航、顶栏都在位，当前入口高亮。
    """
    entry = f"plug_{pid}_{key}"
    pv = next((v for v in _plugin_teacher_views() if v["entry"] == entry), None)
    if pv is None:
        return render_template(
            "error.html", title="插件页面不存在",
            message="该插件未安装、已停用，或没有声明这个页面。",
        ), 404

    script = request.script_root or ""
    pv["url"] = script + f"/plug/{pid}{pv['path']}"
    if pv["mode"] == "inline":
        from ..plugins.fragments import render_view
        pv["fragment"] = render_view(pid, pv["path"])
    return render_template("teacher/plugin_view.html", active=entry, pv=pv)


# ---------------- 回收站 ----------------

@bp.get("/recycle")
@teacher_required
def recycle():
    rows = query(
        "SELECT f.*, s.name AS stu_name FROM files f LEFT JOIN students s ON s.id=f.bound_student_id"
        " WHERE f.status='deleted' AND f.purged=0 ORDER BY f.deleted_at DESC"
    )
    total_size = sum(r["size"] or 0 for r in rows)
    folder_names = {r["id"]: r["name"] for r in query("SELECT id, name FROM folders")}
    return render_template("teacher/recycle.html", active="recycle", rows=rows,
                           total_size=human_size(total_size), folder_names=folder_names)


# ---------------- 外部登录日志 ----------------

@bp.get("/sso-logs")
@teacher_required
def sso_logs():
    reason = request.args.get("reason") or ""
    sql = "SELECT * FROM sso_logs"
    args: list = []
    if reason:
        sql += " WHERE reason=?"
        args.append(reason)
    sql += " ORDER BY id DESC LIMIT 300"
    return render_template("teacher/sso_logs.html", active="sso_logs", rows=query(sql, args), reason=reason)


# ---------------- AI 服务 ----------------

@bp.get("/ai")
@teacher_required
def ai_config():
    """AI 服务接入页：填写 API 地址与 KEY，全局一份供功能与插件共用。"""
    from .. import ai as ai_mod

    cfg = ai_mod.get_public_config(current_app.config["DATA_DIR"])
    return render_template("teacher/ai_config.html", active="ai_config", ai=cfg)


# ---------------- 设置 ----------------

@bp.get("/settings")
@teacher_required
def settings():
    usage = shutil.disk_usage(current_app.config["DATA_DIR"])
    counts = {
        "files": scalar("SELECT COUNT(*) FROM files WHERE status<>'deleted'"),
        "size": scalar("SELECT IFNULL(SUM(size),0) FROM files WHERE status<>'deleted'"),
    }
    audits = query("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 100")
    cfg = current_app.config
    return render_template(
        "teacher/settings.html", active="settings", audits=audits,
        disk={"total": human_size(usage.total), "free": human_size(usage.free)},
        counts=counts, sso_secret=cfg["SSO_SECRET"], config=cfg,
        limits={
            "file": human_size(cfg["MAX_FILE_BYTES"]),
            "audio": human_size(cfg["MAX_AUDIO_BYTES"]),
            "video": human_size(cfg["MAX_VIDEO_BYTES"]),
            "zip": human_size(cfg["MAX_ZIP_BYTES"]),
            "zip_total": human_size(cfg["ZIP_MAX_TOTAL_BYTES"]),
        },
    )


# ---------------- 教师下载 ----------------

@bp.get("/files/<file_id>/download")
@teacher_required
def download(file_id: str):
    from ..api.files_api import _stream_response
    from flask import abort

    row = query_one("SELECT * FROM files WHERE id=?", (file_id,))
    if row is None or not row["storage_path"] or not os.path.exists(row["storage_path"]):
        abort(404)
    from ..utils import mime_of

    return _stream_response(row["storage_path"], mime_of(row["orig_name"] or "x" + (row["ext"] or "")),
                            row["orig_name"] or row["title"], inline=False)


@bp.get("/files/<file_id>/preview")
@teacher_required
def preview(file_id: str):
    """教师在线预览：复用学生端渲染页，但只看不计。

    教师可预览任意文件（含仅教师可见/待处理），不经过学生权限过滤；
    通过 view-data.track=false 让前端不上报 start/beat/stop，
    因此不写 file_views，不影响打开次数与时长统计。
    """
    row = query_one("SELECT * FROM files WHERE id=? AND status<>'deleted'", (file_id,))
    if row is None:
        from flask import abort
        abort(404)
    viewer = {
        "id": row["id"],
        "title": row["title"],
        "fmt_key": row["fmt_key"],
        "kind": row["kind"],
        "preview_status": row["preview_status"],
        "note_body": row["note_body"] or "",
        "ext": row["ext"],
        "sent_at": row["sent_at"],
        "no_track": True,
        "back_url": url_for("teacher.files"),
        "stream_base": url_for("teacher_api.api_teacher_stream", file_id=row["id"]),
    }
    return render_template("student/view.html", v=viewer, eff={}, teacher_preview=True)
