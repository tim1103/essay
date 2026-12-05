"""权限与可见性引擎（§4）——所有端点复用同一套判定。

两层：
  1. 授权可见层（列表里有没有）：status='published' 且 scope 命中该生
  2. 可打开层（置灰与否）：预览总开关 / 格式开关 / N 天窗口；成绩仅受 grades_show
"""
from __future__ import annotations

from datetime import timedelta

from .db import query
from .settings_resolver import effective_settings
from .utils import now, parse_ts

REASON_TEXT = {
    "preview_master": "预览功能已关闭",
    "format": "教师未开放此格式",
    "window": "已超过可查看时间范围",
    "grade_off": "成绩功能已关闭",
    "forbidden": "该内容未向你的账号开放",
    "not_found": "内容不存在或已撤回",
}

SCOPE_LABEL = {
    "none": "无权限（仅教师）",
    "grade": "全年级",
    "class": "全班",
    "multi_class": "部分班级",
    "multi_student": "部分同学",
    "single": "一位同学",
}


def scope_targets(file_id: str, kind: str = "file") -> list:
    if kind == "grade":
        return query("SELECT target_type, target_id FROM grade_scope_targets WHERE grade_id=?", (file_id,))
    return query("SELECT target_type, target_id FROM file_scope_targets WHERE file_id=?", (file_id,))


def scope_matches(student, scope_type: str, bound_student_id: str | None, targets) -> bool:
    if scope_type == "none" or not scope_type:
        return False
    if scope_type == "grade":
        return True
    if scope_type in ("class", "multi_class"):
        classes = {t["target_id"] for t in targets if t["target_type"] == "class"}
        return student["class_name"] in classes
    if scope_type == "group":
        # 小组功能已下线：历史遗留的小组范围一律不再命中
        return False
    if scope_type == "multi_student":
        return student["id"] in {t["target_id"] for t in targets if t["target_type"] == "student"}
    if scope_type == "single":
        # 文件用绑定字段；成绩没有绑定字段，用 scope 目标（student 类）判定
        if bound_student_id:
            return bound_student_id == student["id"]
        return student["id"] in {t["target_id"] for t in targets if t["target_type"] == "student"}
    return False


def fmt_switch_key(fmt_key: str) -> str:
    return "fmt_note" if fmt_key == "note" else f"fmt_{fmt_key}"


def openable(file_row, eff: dict) -> tuple[bool, str | None]:
    """可打开层判定。返回 (能否打开, 原因码)。"""
    if not eff.get("preview_master", True):
        return False, "preview_master"
    if not eff.get(fmt_switch_key(file_row["fmt_key"]), True):
        return False, "format"
    days = int(eff.get("view_window_days") or 0)
    if days > 0:
        sent = parse_ts(file_row["sent_at"])
        # 口径：sent_at >= now - N 天（按时间戳精确比较，不是按自然日）
        if sent is not None and sent < now() - timedelta(days=days):
            return False, "window"
    return True, None


def opened_file_ids(student_id: str) -> set[str]:
    return {r["file_id"] for r in query("SELECT file_id FROM file_views WHERE student_id=?", (student_id,))}


def confirmed_item_ids(student_id: str, kind: str) -> set[str]:
    """消息中心里已确认已读的文件 / 成绩 id（不含真实打开记录）。"""
    return {r["item_id"] for r in query(
        "SELECT item_id FROM item_reads WHERE student_id=? AND kind=?", (student_id, kind))}


def collect_student_items(student, eff: dict | None = None) -> list[dict]:
    """该生授权可见的全部文件 + 纯文本（已含置灰标记）。"""
    eff = eff or effective_settings(student)
    rows = query(
        "SELECT * FROM files WHERE status='published' ORDER BY sent_at DESC, created_at DESC"
    )
    target_cache: dict[str, list] = {}
    viewed = opened_file_ids(student["id"])
    confirmed = confirmed_item_ids(student["id"], "file")
    favorites = {r["file_id"] for r in query("SELECT file_id FROM favorites WHERE student_id=?", (student["id"],))}

    items = []
    for row in rows:
        if row["id"] not in target_cache:
            target_cache[row["id"]] = query(
                "SELECT target_type, target_id FROM file_scope_targets WHERE file_id=?", (row["id"],)
            )
        if not scope_matches(student, row["scope_type"], row["bound_student_id"], target_cache[row["id"]]):
            continue
        can_open, reason = openable(row, eff)
        is_my_report = row["scope_type"] == "single" and row["bound_student_id"] == student["id"]
        items.append({
            "row": row,
            "id": row["id"],
            "kind": row["kind"],
            "title": row["title"],
            "fmt_key": row["fmt_key"],
            "ext": row["ext"],
            "size": row["size"],
            "sent_at": row["sent_at"],
            "folder_id": row["folder_id"],
            "scope_type": row["scope_type"],
            "is_my_report": is_my_report,
            "openable": can_open,
            "reason": reason,
            "reason_text": REASON_TEXT.get(reason or "", ""),
            "unread": can_open and row["id"] not in viewed and row["id"] not in confirmed,
            "favorited": row["id"] in favorites,
            "preview_status": row["preview_status"],
        })
    return items


def grade_scope_matches(student, grade) -> bool:
    targets = query("SELECT target_type, target_id FROM grade_scope_targets WHERE grade_id=?", (grade["id"],))
    return scope_matches(student, grade["scope_type"], None, targets)


def collect_student_grades(student, eff: dict | None = None) -> list[dict]:
    eff = eff or effective_settings(student)
    opened = {r["grade_id"] for r in query("SELECT grade_id, student_id FROM grade_views WHERE student_id=?", (student["id"],))}
    confirmed = confirmed_item_ids(student["id"], "grade")
    items = []
    for g in query("SELECT * FROM grades WHERE status='published' ORDER BY sent_at DESC, id DESC"):
        if not grade_scope_matches(student, g):
            continue
        # 权限 ∩ 数据行：有行才可见（行在范围内但无行 → 看不到）
        has_row = query(
            "SELECT 1 FROM grade_rows WHERE grade_id=? AND student_id=? LIMIT 1", (g["id"], student["id"])
        )
        if not has_row:
            continue
        items.append({
            "row": g,
            "id": g["id"],
            "title": g["title"],
            "sent_at": g["sent_at"],
            "unread": bool(eff.get("grades_show", True)) and g["id"] not in opened and g["id"] not in confirmed,
            "openable": bool(eff.get("grades_show", True)),
        })
    return items


def unread_count(student, eff: dict | None = None) -> int:
    """未读 N = 授权 ∧ 可打开 ∧ 从未成功打开（文件+纯文本+成绩）；置灰不计。"""
    eff = eff or effective_settings(student)
    n = sum(1 for it in collect_student_items(student, eff) if it["unread"])
    if eff.get("grades_show", True):
        n += sum(1 for g in collect_student_grades(student, eff) if g["unread"])
    return n


def get_file_for_student(file_id: str, student) -> tuple[dict | None, dict | None, str | None]:
    row = query("SELECT * FROM files WHERE id=?", (file_id,))
    row = row[0] if row else None
    if row is None or row["status"] != "published":
        return None, None, "not_found"
    items = {it["id"]: it for it in collect_student_items(student)}
    item = items.get(file_id)
    if item is None:
        return row, None, "forbidden"
    if not item["openable"]:
        return row, item, item["reason"] or "forbidden"
    return row, item, None


def bulk_unread_counts() -> dict[str, int]:
    """一次性计算全部学生的未读 N（教师端仪表盘用，避免 N×M 次查询）。"""
    from .db import query

    students = query("SELECT * FROM students WHERE is_active=1")
    files = query("SELECT * FROM files WHERE status='published'")
    targets: dict[str, list] = {}
    for t in query("SELECT * FROM file_scope_targets"):
        targets.setdefault(t["file_id"], []).append(t)
    viewed = {(r["file_id"], r["student_id"]) for r in query("SELECT file_id, student_id FROM file_views")}
    # 与学生侧 collect_student_* 保持同一口径：file_views ∪ item_reads 才算已读
    confirmed_f = {(r["item_id"], r["student_id"]) for r in
                   query("SELECT item_id, student_id FROM item_reads WHERE kind='file'")}
    confirmed_g = {(r["item_id"], r["student_id"]) for r in
                   query("SELECT item_id, student_id FROM item_reads WHERE kind='grade'")}
    grades = query("SELECT * FROM grades WHERE status='published'")
    gtargets: dict[int, list] = {}
    for t in query("SELECT * FROM grade_scope_targets"):
        gtargets.setdefault(t["grade_id"], []).append(t)
    grow = {(r["grade_id"], r["student_id"]) for r in query("SELECT grade_id, student_id FROM grade_rows WHERE student_id IS NOT NULL")}
    gview = {(r["grade_id"], r["student_id"]) for r in query("SELECT grade_id, student_id FROM grade_views")}

    out = {}
    for s in students:
        eff = effective_settings(s)
        n = 0
        for f in files:
            if not scope_matches(s, f["scope_type"], f["bound_student_id"], targets.get(f["id"], [])):
                continue
            can_open, _ = openable(f, eff)
            if can_open and (f["id"], s["id"]) not in viewed and (f["id"], s["id"]) not in confirmed_f:
                n += 1
        if eff.get("grades_show", True):
            for g in grades:
                if not scope_matches(s, g["scope_type"], None, gtargets.get(g["id"], [])):
                    continue
                if (g["id"], s["id"]) in grow and (g["id"], s["id"]) not in gview \
                        and (g["id"], s["id"]) not in confirmed_g:
                    n += 1
        out[s["id"]] = n
    return out
