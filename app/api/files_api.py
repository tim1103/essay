"""学生端 API：列表、收藏、流式读取（Range）、预览数据、心跳统计、成绩行。"""
from __future__ import annotations

import json
import os
from urllib.parse import quote

from flask import Blueprint, Response, abort, jsonify, request, stream_with_context

from ..db import execute, get_db, query, query_one, tx
from ..messages import (build_message_center, mark_all_read, mark_read, unread_counts)
from ..previewers import decode_bytes, render_markdown
from ..security import abort_json, current_student, student_required
from ..settings_resolver import effective_settings
from ..stats import beat, open_grade, start_view, stop_view
from ..utils import mime_of, now_iso
from ..visibility import (REASON_TEXT, collect_student_grades, collect_student_items,
                          get_file_for_student, grade_scope_matches)
bp = Blueprint("files_api", __name__, url_prefix="/api")

CHUNK = 256 * 1024


# ---------------- 流式读取（Range / inline） ----------------

def _stream_response(path: str, mimetype: str, filename: str, inline: bool = True):
    size = os.path.getsize(path)
    range_header = request.headers.get("Range", "")
    start, end, status = 0, size - 1, 200
    if range_header.startswith("bytes=") and size > 0:
        spec = range_header[6:].split(",")[0].strip()
        if "-" in spec:
            a, b = spec.split("-", 1)
            try:
                if a == "":
                    length = int(b)
                    start = max(0, size - length)
                    end = size - 1
                else:
                    start = int(a)
                    end = int(b) if b else size - 1
            except ValueError:
                return Response("Range Not Satisfiable", status=416, headers={"Content-Range": f"bytes */{size}"})
            if start >= size or start < 0:
                return Response("Range Not Satisfiable", status=416, headers={"Content-Range": f"bytes */{size}"})
            end = min(end, size - 1)
            # RFC 7233：end < start 的区间不合法，必须 416 而不是 206
            if end < start:
                return Response("Range Not Satisfiable", status=416, headers={"Content-Range": f"bytes */{size}"})
            status = 206
    length = max(0, end - start + 1)

    @stream_with_context
    def generate():
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    resp = Response(generate(), status=status, mimetype=mimetype, direct_passthrough=True)
    resp.headers["Content-Length"] = str(length)
    resp.headers["Accept-Ranges"] = "bytes"
    if status == 206:
        resp.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    disp = "inline" if inline else "attachment"
    resp.headers["Content-Disposition"] = f"{disp}; filename*=UTF-8''{quote(filename)}"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


# ---------------- 列表 / 未读 ----------------

@bp.get("/my/items")
@student_required
def my_items():
    stu = current_student()
    eff = effective_settings(stu)
    if not eff.get("file_list_show", True):
        return jsonify({"items": [], "disabled": True, "message": "教师暂未开放"}), 200
    tab = request.args.get("tab") or "mine"
    q = (request.args.get("q") or "").strip().lower()
    sort = "asc" if request.args.get("sort") == "asc" else "desc"
    unread_only = request.args.get("unread") == "1"

    items = collect_student_items(stu, eff)
    if tab == "mine":
        items = [it for it in items if it["is_my_report"]]
    elif tab == "class":
        items = [it for it in items if not it["is_my_report"]]
    elif tab == "fav":
        items = [it for it in items if it["favorited"]]
    if q:
        items = [it for it in items if q in (it["title"] or "").lower()]
    if unread_only:
        items = [it for it in items if it["unread"]]
    items.sort(key=lambda it: it["sent_at"] or "", reverse=(sort == "desc"))

    payload = []
    for it in items:
        payload.append({
            "id": it["id"], "kind": it["kind"], "title": it["title"], "fmt_key": it["fmt_key"],
            "sent_at": it["sent_at"], "folder_id": it["folder_id"], "scope_type": it["scope_type"],
            "openable": it["openable"], "reason": it["reason"], "reason_text": it["reason_text"],
            "unread": it["unread"], "favorited": it["favorited"],
            "is_my_report": it["is_my_report"], "preview_status": it["preview_status"],
        })
    return jsonify({"items": payload, "count": len(payload)})


@bp.get("/my/unread-count")
@student_required
def my_unread():
    stu = current_student()
    eff = effective_settings(stu)
    counts = unread_counts(stu, eff)
    return jsonify({
        "count": counts["total"],
        "file": counts["file"],
        "grade": counts["grade"],
        "plugin": counts["plugin"],
        "show": bool(eff.get("unread_show", True)),
    })


# ---------------- 消息中心 ----------------

@bp.get("/my/messages")
@student_required
def my_messages():
    """消息中心：插件消息 + 新文件 + 新成绩，聚成一页。"""
    stu = current_student()
    eff = effective_settings(stu)
    center = build_message_center(stu, eff)
    return jsonify(center)


@bp.post("/my/messages/<int:message_id>/read")
@student_required
def read_message(message_id: int):
    """把一条插件消息标记为已读（只能标记自己的）。"""
    stu = current_student()
    ok = mark_read(stu["id"], message_id)
    return jsonify({"ok": True, "read": ok})


@bp.post("/my/messages/read-all")
@student_required
def read_all_messages():
    """一键已读：插件消息 + 新文件 + 新成绩，全部标记为已读。

    文件/成绩写 ``item_reads``（确认记录），不影响打开统计。
    """
    stu = current_student()
    eff = effective_settings(stu)
    items = collect_student_items(stu, eff)
    grades = collect_student_grades(stu, eff) if eff.get("grades_show", True) else []
    res = mark_all_read(stu["id"], items=items, grades=grades)
    return jsonify({"ok": True, "count": res["total"], "detail": res})


@bp.get("/favorites")
@student_required
def list_favorites():
    stu = current_student()
    eff = effective_settings(stu)
    items = [it for it in collect_student_items(stu, eff) if it["favorited"]]
    return jsonify({"items": [{"id": it["id"], "title": it["title"], "fmt_key": it["fmt_key"],
                               "sent_at": it["sent_at"], "openable": it["openable"],
                               "reason_text": it["reason_text"]} for it in items]})


@bp.post("/favorites/<file_id>")
@student_required
def add_favorite(file_id: str):
    stu = current_student()
    eff = effective_settings(stu)
    if not eff.get("favorites_show", True):
        return abort_json(403, "收藏功能已关闭")
    row, item, reason = get_file_for_student(file_id, stu)
    if item is None:
        return abort_json(403, "无权收藏该内容")
    if not item.get("openable", True):
        return abort_json(403, "%s，暂时无法收藏" % (item.get("reason_text") or "该内容当前不可打开"))
    with tx() as db:
        db.execute(
            "INSERT OR IGNORE INTO favorites (student_id, file_id, created_at) VALUES (?,?,?)",
            (stu["id"], file_id, now_iso()),
        )
    return jsonify({"ok": True, "favorited": True})


@bp.delete("/favorites/<file_id>")
@student_required
def remove_favorite(file_id: str):
    stu = current_student()
    execute("DELETE FROM favorites WHERE student_id=? AND file_id=?", (stu["id"], file_id))
    return jsonify({"ok": True, "favorited": False})


# ---------------- 预览数据 ----------------

@bp.get("/file/<file_id>/stream")
@student_required
def stream(file_id: str):
    stu = current_student()
    row, item, reason = get_file_for_student(file_id, stu)
    if row is None:
        abort(404)
    if reason:
        return abort_json(403, REASON_TEXT.get(reason, "不可查看"), reason)

    variant = request.args.get("variant", "original")
    path = row["storage_path"]
    filename = row["orig_name"] or row["title"]
    mimetype = mime_of(row["orig_name"] or "x" + (row["ext"] or ""))
    if variant == "preview":
        # preview 变体只服务 Word/PPT 经 LibreOffice 转出的 PDF 产物；
        # 视频转码（.mp4）/Excel 网格（.html）等绝不能贴 application/pdf 标头
        if row["fmt_key"] not in ("word", "ppt"):
            return abort_json(400, "该格式没有 PDF 预览", "unsupported")
        if row["preview_status"] != "ready" or not row["preview_path"] or not os.path.exists(row["preview_path"]):
            return abort_json(409, "预览尚未就绪", "not_ready")
        path = row["preview_path"]
        filename = row["title"] + ".pdf"
        mimetype = "application/pdf"
    # 视频：若已生成 H.264 转码版本，自动改用转码产物（学生平板不再卡顿）
    elif row["fmt_key"] == "video" and row["preview_status"] == "ready" \
            and row["preview_path"] and os.path.exists(row["preview_path"]):
        path = row["preview_path"]
        filename = row["title"] + ".mp4"
        mimetype = "video/mp4"
    if not path or not os.path.exists(path):
        abort(404)
    return _stream_response(path, mimetype, filename, inline=True)


@bp.get("/file/<file_id>/preview-status")
@student_required
def preview_status(file_id: str):
    stu = current_student()
    row, item, reason = get_file_for_student(file_id, stu)
    if row is None:
        return jsonify({"error": "not_found"}), 404
    if reason:
        return abort_json(403, REASON_TEXT.get(reason, "不可查看"), reason)
    return jsonify({
        "status": row["preview_status"],
        "ready": row["preview_status"] in ("ready", "none"),
        "failed": row["preview_status"] == "failed",
    })


@bp.get("/file/<file_id>/text")
@student_required
def text_preview(file_id: str):
    """TXT / Markdown / HTML / 纯文本 的内联渲染数据（服务端净化）。"""
    stu = current_student()
    eff = effective_settings(stu)
    row, item, reason = get_file_for_student(file_id, stu)
    if row is None:
        return jsonify({"error": "not_found"}), 404
    if reason:
        return abort_json(403, REASON_TEXT.get(reason, "不可查看"), reason)

    fmt = row["fmt_key"]
    # 只服务文本类格式；docx/视频等二进制不应被当文本吐出
    if fmt not in ("txt", "md", "note"):
        return abort_json(404, "该格式不支持文本预览", "unsupported")
    if fmt == "note":
        return jsonify({"type": "text", "text": row["note_body"] or ""})

    path = row["storage_path"]
    if not path or not os.path.exists(path):
        return jsonify({"error": "not_found"}), 404
    with open(path, "rb") as f:
        raw = f.read(8 * 1024 * 1024)  # 文本预览上限 8MB
    text, enc = decode_bytes(raw)

    if fmt == "md":
        return jsonify({"type": "html", "html": render_markdown(text), "encoding": enc})
    return jsonify({"type": "text", "text": text, "encoding": enc})


@bp.get("/file/<file_id>/sheet")
@student_required
def sheet_preview(file_id: str):
    stu = current_student()
    row, item, reason = get_file_for_student(file_id, stu)
    if row is None:
        return jsonify({"error": "not_found"}), 404
    if reason:
        return abort_json(403, REASON_TEXT.get(reason, "不可查看"), reason)
    if row["fmt_key"] != "excel":
        return abort_json(400, "该文件不包含可查看的表格", "unsupported")
    if row["preview_status"] == "pending":
        return abort_json(409, "转换中", "pending")
    if row["preview_status"] == "failed" or not row["preview_path"] or not os.path.exists(row["preview_path"]):
        return abort_json(409, "表格转换失败，请联系教师", "failed")
    with open(row["preview_path"], "r", encoding="utf-8") as f:
        return jsonify({"html": f.read()})


# ---------------- 心跳 / 已读 ----------------

@bp.post("/view/start")
@student_required
def view_start():
    stu = current_student()
    data = request.get_json(silent=True) or {}
    file_id = data.get("file_id") or ""
    row, item, reason = get_file_for_student(file_id, stu)
    if row is None or reason:
        return abort_json(403, "不可查看", reason or "forbidden")
    return jsonify(start_view(file_id, stu, data.get("client_token") or ""))


@bp.post("/view/beat")
@student_required
def view_beat():
    stu = current_student()
    data = request.get_json(silent=True) or {}
    return jsonify(beat(data.get("session_id") or "", stu["id"], bool(data.get("visible", True))))


@bp.post("/view/stop")
@student_required
def view_stop():
    stu = current_student()
    data = request.get_json(silent=True) or request.form.to_dict() or {}
    return jsonify(stop_view(data.get("session_id") or "", stu["id"]))


# ---------------- 成绩 ----------------

@bp.get("/grades")
@student_required
def grades_api():
    stu = current_student()
    eff = effective_settings(stu)
    if not eff.get("grades_show", True):
        return abort_json(403, "成绩功能已关闭", "grade_off")
    items = collect_student_grades(stu, eff)
    return jsonify({"items": [{"id": g["id"], "title": g["title"], "sent_at": g["sent_at"],
                               "unread": g["unread"]} for g in items]})


@bp.get("/grade/<int:gid>/my-row")
@student_required
def grade_my_row(gid: int):
    stu = current_student()
    eff = effective_settings(stu)
    if not eff.get("grades_show", True):
        return abort_json(403, "成绩功能已关闭", "grade_off")
    g = query_one("SELECT * FROM grades WHERE id=? AND status='published'", (gid,))
    if g is None:
        return jsonify({"error": "not_found"}), 404
    if not grade_scope_matches(stu, g):
        return abort_json(403, "不在发布范围", "forbidden")
    row = query_one("SELECT * FROM grade_rows WHERE grade_id=? AND student_id=?", (gid, stu["id"]))
    if row is None:
        return abort_json(404, "本次成绩没有你的记录", "no_row")
    # 服务端过滤：响应体中只有本人一行
    return jsonify({
        "title": g["title"],
        "sent_at": g["sent_at"],
        "header": json.loads(g["header_json"] or "[]"),
        "row": json.loads(row["row_json"] or "[]"),
    })


@bp.post("/grade/open")
@student_required
def grade_open():
    stu = current_student()
    data = request.get_json(silent=True) or {}
    gid = data.get("grade_id")
    g = query_one("SELECT * FROM grades WHERE id=? AND status='published'", (gid,))
    if g is None:
        return jsonify({"error": "not_found"}), 404
    if not grade_scope_matches(stu, g):
        return abort_json(403, "不在发布范围", "forbidden")
    if query_one("SELECT 1 FROM grade_rows WHERE grade_id=? AND student_id=?", (gid, stu["id"])) is None:
        return abort_json(404, "本次成绩没有你的记录", "no_row")
    return jsonify(open_grade(gid, stu))
