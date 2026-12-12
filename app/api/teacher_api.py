"""教师端 API：名单/文件夹/上传会话/文件/纯文本/成绩/管控/统计/公告/回收站/日志。"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_file

from .. import convert
from ..db import execute, get_db, query, query_one, scalar, tx
from ..folders import build_tree, descendant_ids, flatten, path_of
from ..matching import MATCH_LABEL, build_roster, match_filename, match_grade_row
from ..previewers import decode_bytes
from ..security import INITIAL_PASSWORD, audit, hash_password, teacher_required
from ..settings_resolver import DEFAULTS, clear_setting, effective_settings, set_setting
from ..stats import (class_summary, class_summary_rows, export_class_csv, export_class_xlsx,
                     export_csv, export_xlsx, grade_rows, personal_rows, public_rows,
                     validate_date_range)
from ..uploads import (UploadError, abort as abort_session, confirm, create_session,
                       list_items, remove_item, stage_direct_file)
from ..utils import (as_bool, ensure_dir, ext_of, fmt_of, human_size, new_id, now_iso,
                     safe_join, title_of)
from ..visibility import SCOPE_LABEL, SCOPE_TYPES, scope_matches, scope_target_error

bp = Blueprint("teacher_api", __name__, url_prefix="/api")


def _body() -> dict:
    return request.get_json(silent=True) or {}


def _err(msg: str, code: int = 400):
    return jsonify({"error": "bad_request", "message": msg}), code


def _ok(**kw):
    return jsonify({"ok": True, **kw})


def _active_students():
    return query("SELECT * FROM students WHERE is_active=1")


def _roster():
    return build_roster(_active_students())


# ======================= 学生名单 =======================

@bp.get("/students")
@teacher_required
def api_students():
    rows = query("SELECT * FROM students ORDER BY class_name, id")
    return jsonify({"items": [{
        "id": r["id"], "name": r["name"], "class_name": r["class_name"], "exam_no": r["exam_no"] or "",
        "is_active": bool(r["is_active"]), "must_change_pw": bool(r["must_change_pw"]),
        "created_at": r["created_at"],
    } for r in rows]})


@bp.post("/students")
@teacher_required
def api_student_create():
    data = _body()
    sid = str(data.get("id") or "").strip()
    name = str(data.get("name") or "").strip()
    cls = str(data.get("class_name") or "").strip()
    exam = str(data.get("exam_no") or "").strip() or None
    if not re.fullmatch(r"\d{7}", sid):
        return _err("学号必须是 7 位数字")
    if not name:
        return _err("姓名不能为空")
    if query_one("SELECT 1 FROM students WHERE id=?", (sid,)):
        return _err("该学号已存在（学号永不复用）")
    with tx() as db:
        db.execute(
            "INSERT INTO students (id, name, class_name, exam_no, password_hash, must_change_pw, is_active,"
            " session_epoch, created_at) VALUES (?,?,?,?,?,1,1,0,?)",
            (sid, name, cls, exam, hash_password(INITIAL_PASSWORD), now_iso()),
        )
    audit("student_create", f"{sid} {name} {cls}")
    return _ok(id=sid)


@bp.patch("/students/<sid>")
@teacher_required
def api_student_update(sid: str):
    data = _body()
    row = query_one("SELECT * FROM students WHERE id=?", (sid,))
    if row is None:
        return _err("学生不存在", 404)
    fields, args = [], []
    for key in ("name", "class_name", "exam_no"):
        if key in data:
            fields.append(f"{key}=?")
            args.append((str(data[key]).strip() or (None if key == "exam_no" else "")))
    if fields:
        with tx() as db:
            db.execute(f"UPDATE students SET {', '.join(fields)} WHERE id=?", args + [sid])
        audit("student_update", f"{sid} {data}")
    return _ok()


@bp.delete("/students/<sid>")
@teacher_required
def api_student_delete(sid: str):
    if query_one("SELECT 1 FROM file_views WHERE student_id=? LIMIT 1", (sid,)) or \
       query_one("SELECT 1 FROM grade_views WHERE student_id=? LIMIT 1", (sid,)):
        return _err("该生已有查看记录，不能删除，请使用“停用”")
    with tx() as db:
        # 该生专属文件改回“仅教师”，成绩行解除绑定，避免留下对谁都不可见的数据
        db.execute(
            "UPDATE files SET scope_type='none', bound_student_id=NULL WHERE bound_student_id=?", (sid,)
        )
        db.execute("DELETE FROM file_scope_targets WHERE target_type='student' AND target_id=?", (sid,))
        db.execute(
            "UPDATE grade_rows SET student_id=NULL, match_status='unmatched' WHERE student_id=?", (sid,)
        )
        db.execute("DELETE FROM students WHERE id=?", (sid,))
        db.execute("DELETE FROM favorites WHERE student_id=?", (sid,))
        db.execute("DELETE FROM group_members WHERE student_id=?", (sid,))
    audit("student_delete", sid)
    return _ok()


@bp.post("/students/<sid>/reset-password")
@teacher_required
def api_student_reset(sid: str):
    if not query_one("SELECT 1 FROM students WHERE id=?", (sid,)):
        return _err("学生不存在", 404)
    with tx() as db:
        db.execute(
            "UPDATE students SET password_hash=?, must_change_pw=1, session_epoch=session_epoch+1 WHERE id=?",
            (hash_password(INITIAL_PASSWORD), sid),
        )
    audit("student_reset_password", sid)
    return _ok(message="密码已重置为 123456，下次登录需强制改密")


@bp.post("/students/<sid>/toggle-active")
@teacher_required
def api_student_toggle(sid: str):
    row = query_one("SELECT * FROM students WHERE id=?", (sid,))
    if row is None:
        return _err("学生不存在", 404)
    new_state = 0 if row["is_active"] else 1
    with tx() as db:
        if new_state:
            db.execute("UPDATE students SET is_active=1 WHERE id=?", (sid,))
        else:
            # 停用立即踢掉全部会话
            db.execute("UPDATE students SET is_active=0, session_epoch=session_epoch+1 WHERE id=?", (sid,))
    audit("student_toggle_active", f"{sid} -> {new_state}")
    return _ok(is_active=bool(new_state))


@bp.get("/students/template")
@teacher_required
def api_student_template():
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "名单"
    ws.append(["学号", "姓名", "班级", "考号（可选）"])
    ws.append(["2023001", "张三", "高一(1)班", "1001"])
    for c in ws[1]:
        c.font = Font(bold=True)
    for col, w in zip("ABCD", (14, 12, 18, 16)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name="学生名单模板.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.post("/students/import")
@teacher_required
def api_student_import():
    f = request.files.get("file")
    if f is None or not f.filename:
        return _err("请选择 Excel 文件")
    if ext_of(f.filename) not in (".xlsx", ".xlsm"):
        return _err("仅支持 .xlsx 名单文件（可用平台模板）")
    try:
        from openpyxl import load_workbook

        wb = load_workbook(f, data_only=True)
        ws = wb.active
    except Exception:
        return _err("文件无法解析，请使用平台提供的模板")

    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return _err("表格为空")
    header = [str(c).strip() if c is not None else "" for c in rows[0]]

    def find_col(*keys):
        for i, h in enumerate(header):
            for k in keys:
                if k in h:
                    return i
        return None

    ci_id = find_col("学号")
    ci_name = find_col("姓名")
    ci_cls = find_col("班级")
    ci_exam = find_col("考号")
    if ci_id is None or ci_name is None:
        return _err("表头需包含“学号”“姓名”（可加“班级”“考号”）")

    def cell(row, idx):
        if idx is None or idx >= len(row) or row[idx] is None:
            return ""
        v = row[idx]
        if isinstance(v, float) and abs(v - int(v)) < 1e-9:
            return str(int(v))
        return str(v).strip()

    created = updated = 0
    errors = []
    with tx() as db:
        for i, row in enumerate(rows[1:], start=2):
            sid = cell(row, ci_id)
            name = cell(row, ci_name)
            if not sid and not name:
                continue
            if not re.fullmatch(r"\d{7}", sid):
                errors.append({"row": i, "msg": f"学号“{sid}”不是 7 位数字"})
                continue
            if not name:
                errors.append({"row": i, "msg": "姓名为空"})
                continue
            cls = cell(row, ci_cls)
            exam = cell(row, ci_exam) or None
            exists = db.execute("SELECT 1 FROM students WHERE id=?", (sid,)).fetchone()
            if exists:
                # 重复学号：更新姓名/班级/考号，不覆盖已改密码
                db.execute("UPDATE students SET name=?, class_name=?, exam_no=? WHERE id=?", (name, cls, exam, sid))
                updated += 1
            else:
                db.execute(
                    "INSERT INTO students (id, name, class_name, exam_no, password_hash, must_change_pw,"
                    " is_active, session_epoch, created_at) VALUES (?,?,?,?,?,1,1,0,?)",
                    (sid, name, cls, exam, hash_password(INITIAL_PASSWORD), now_iso()),
                )
                created += 1
    audit("students_import", f"新增 {created}，更新 {updated}，错误 {len(errors)}")
    return _ok(created=created, updated=updated, errors=errors[:50])


# ======================= 文件夹 =======================

@bp.get("/folders")
@teacher_required
def api_folders():
    return jsonify({"tree": build_tree(), "flat": flatten(build_tree())})


@bp.post("/folders")
@teacher_required
def api_folder_create():
    data = _body()
    name = str(data.get("name") or "").strip()
    if not name:
        return _err("文件夹名称不能为空")
    parent_id = data.get("parent_id")
    try:
        parent_int = int(parent_id) if parent_id not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        return _err("父文件夹不合法")
    if parent_int is not None and not query_one("SELECT 1 FROM folders WHERE id=?", (parent_int,)):
        return _err("父文件夹不存在")
    with tx() as db:
        cur = db.execute(
            "INSERT INTO folders (parent_id, name, sort, created_at) VALUES (?,?,0,?)",
            (parent_int, name, now_iso()),
        )
        fid = cur.lastrowid
    audit("folder_create", name)
    return _ok(id=fid)


@bp.patch("/folders/<int:fid>")
@teacher_required
def api_folder_update(fid: int):
    data = _body()
    # 校验必须在事务之前：tx() 对正常 return 会 COMMIT，
    # 若校验失败却从 with 块里 return，会造成「改名已提交 + 报错 400」的半提交
    if "parent_id" in data:
        pid = data["parent_id"]
        try:
            pid_int = int(pid) if pid else None
        except (TypeError, ValueError):
            return _err("父文件夹不合法")
        if pid_int and pid_int in descendant_ids(fid):
            return _err("不能移动到自己的子文件夹")
    with tx() as db:
        if "name" in data:
            db.execute("UPDATE folders SET name=? WHERE id=?", (str(data["name"]).strip(), fid))
        if "parent_id" in data:
            db.execute("UPDATE folders SET parent_id=? WHERE id=?", (pid_int, fid))
    audit("folder_update", str(fid))
    return _ok()


@bp.delete("/folders/<int:fid>")
@teacher_required
def api_folder_delete(fid: int):
    ids = descendant_ids(fid)
    placeholders = ",".join("?" * len(ids))
    count = scalar(f"SELECT COUNT(*) FROM files WHERE folder_id IN ({placeholders}) AND status<>'deleted'",
                   list(ids), default=0)
    names = {r["id"]: r["name"] for r in query(f"SELECT id, name FROM folders WHERE id IN ({placeholders})", list(ids))}
    with tx() as db:
        for fid_ in ids:
            db.execute(
                "UPDATE files SET status='deleted', deleted_at=?, folder_snapshot=? "
                "WHERE folder_id=? AND status<>'deleted'",
                (now_iso(), names.get(fid_, ""), fid_),
            )
        db.execute(f"DELETE FROM folders WHERE id IN ({placeholders})", list(ids))
    audit("folder_delete", f"{fid} 级联 {count} 个文件进回收站")
    return _ok(files=count)


# ======================= 上传会话 =======================

@bp.post("/upload-session/create")
@teacher_required
def api_upload_create():
    token = create_session(current_app)
    return _ok(token=token)


@bp.post("/upload-session/add")
@teacher_required
def api_upload_add():
    token = request.form.get("token") or ""
    if not token or query_one("SELECT 1 FROM upload_sessions WHERE token=?", (token,)) is None:
        return _err("上传会话已失效，请刷新上传页")
    files = request.files.getlist("files") or ([request.files["file"]] if "file" in request.files else [])
    if not files:
        return _err("没有收到文件")

    mode = request.form.get("mode") or "auto"
    roster = _roster()

    def matcher(name):
        if mode != "auto":
            return {"match_status": "unmatched", "student_id": None, "match_note": "公共资料"}
        m = match_filename(name, roster)
        stu = query_one("SELECT name FROM students WHERE id=?", (m["student_id"],)) if m["student_id"] else None
        return {"match_status": m["status"], "student_id": m["student_id"], "match_note": m["note"],
                "student_name": stu["name"] if stu else ""}

    added, skipped = [], []
    for f in files:
        try:
            item = stage_direct_file(current_app, token, f, matcher)
            if isinstance(item, dict) and item.get("zip"):
                added.extend(item["items"])
                skipped.extend(item["skipped"])
            else:
                added.append(item)
        except UploadError as exc:
            skipped.append({"name": f.filename, "reason": str(exc)})
        except Exception as exc:  # pragma: no cover
            skipped.append({"name": f.filename, "reason": f"上传失败：{exc}"})

    # 0 字节文件没有任何可预览内容：直接拦下而不是静默入库
    for item in [i for i in added if not i.get("size")]:
        try:
            remove_item(current_app, token, item["id"])
        except Exception:
            pass
        added.remove(item)
        skipped.append({"name": item["orig_name"], "reason": "文件为空（0 字节）"})

    return _ok(items=[_public_item(i) for i in added], skipped=skipped,
               total=len(list_items(current_app, token)))


def _public_item(it: dict) -> dict:
    return {
        "id": it["id"], "orig_name": it["orig_name"], "title": it["title"],
        "rel_dir": it.get("rel_dir") or "", "size": it["size"], "size_text": human_size(it["size"]),
        "ext": it["ext"], "fmt_key": it["fmt_key"], "from_zip": it.get("from_zip"),
        "match_status": it.get("match_status") or "unmatched",
        "match_label": MATCH_LABEL.get(it.get("match_status") or "unmatched"),
        "student_id": it.get("student_id"),
        "student_name": it.get("student_name") or "",
        "match_note": it.get("match_note") or "",
    }


@bp.get("/upload-session/<token>/items")
@teacher_required
def api_upload_items(token: str):
    if query_one("SELECT 1 FROM upload_sessions WHERE token=?", (token,)) is None:
        return _err("上传会话已失效，请刷新上传页")
    try:
        items = list_items(current_app, token)
    except UploadError as exc:
        return _err(str(exc))
    return _ok(items=[_public_item(i) for i in items], total=len(items))


@bp.post("/upload-session/parse")
@teacher_required
def api_upload_parse():
    from ..uploads import _read_meta, _write_meta

    data = _body()
    token = data.get("token") or ""
    if query_one("SELECT 1 FROM upload_sessions WHERE token=?", (token,)) is None:
        return _err("上传会话已失效")
    mode = data.get("mode") or "auto"
    roster = _roster()
    meta = _read_meta(current_app.config, token)
    for it in meta["items"]:
        if mode != "auto":
            it.update({"match_status": "unmatched", "student_id": None, "match_note": "公共资料", "student_name": ""})
            continue
        m = match_filename(it["orig_name"], roster)
        stu = query_one("SELECT name FROM students WHERE id=?", (m["student_id"],)) if m["student_id"] else None
        it.update({"match_status": m["status"], "student_id": m["student_id"],
                   "match_note": m["note"], "student_name": stu["name"] if stu else ""})
    _write_meta(current_app.config, token, meta)
    return _ok(items=[_public_item(i) for i in meta["items"]])


@bp.delete("/upload-session/<token>/item/<item_id>")
@teacher_required
def api_upload_remove(token: str, item_id: str):
    if query_one("SELECT 1 FROM upload_sessions WHERE token=?", (token,)) is None:
        return _err("上传会话已失效，请刷新上传页")
    try:
        remove_item(current_app, token, item_id)
    except UploadError as exc:
        return _err(str(exc))
    return _ok(total=len(list_items(current_app, token)))


@bp.post("/upload-session/abort")
@teacher_required
def api_upload_abort():
    data = request.get_json(silent=True) or request.form.to_dict() or {}
    token = data.get("token") or ""
    if token:
        try:
            abort_session(current_app, token)
        except UploadError as exc:
            return _err(str(exc))
    return _ok()


@bp.post("/upload-session/confirm")
@teacher_required
def api_upload_confirm():
    data = _body()
    token = data.get("token") or ""
    if query_one("SELECT 1 FROM upload_sessions WHERE token=?", (token,)) is None:
        return _err("上传会话已失效，请刷新上传页重试")
    try:
        result = confirm(current_app, token, {
            "mode": data.get("mode") or "auto",
            "scope": data.get("scope") or {"type": "none", "ids": []},
            "folder_id": data.get("folder_id") or None,
            "per_item": data.get("per_item") or {},
        })
    except UploadError as exc:
        return _err(str(exc))
    audit("upload_confirm", f"{result['total']} 个文件：发布 {result['published']}，仅教师 {result['teacher_only']}")
    return _ok(**result,
               message=f"已发布 {result['published']} 份，仅教师保留 {result['teacher_only']} 份"
                       f"（其中待处理 {result['pending']} 份）")


# ======================= 文件 =======================

def _normalized_scope(raw) -> tuple[dict, str | None]:
    """把请求里的 scope 规范成 {type, ids}，并做白名单 / 存在性校验。"""
    sc = raw if isinstance(raw, dict) else {}
    stype = str(sc.get("type") or "none")
    ids = [str(i) for i in (sc.get("ids") or []) if str(i).strip()]
    err = scope_target_error(stype, ids)
    return {"type": stype, "ids": ids}, err


NOTE_MAX_CHARS = 20000


def _folder_error(folder_id) -> str | None:
    """folder_id 必须指向真实存在的文件夹；空值表示不放入文件夹。"""
    if folder_id in (None, "", 0, "0"):
        return None
    try:
        fid = int(str(folder_id).strip())
    except (TypeError, ValueError):
        return "文件夹不存在"
    if not query_one("SELECT 1 FROM folders WHERE id=?", (fid,)):
        return "文件夹不存在"
    return None


def _apply_scope(db, owner_id: str, scope: dict, kind: str = "file"):
    table = "file_scope_targets" if kind == "file" else "grade_scope_targets"
    idcol = "file_id" if kind == "file" else "grade_id"
    stype = scope.get("type") or "none"
    ids = [str(i) for i in (scope.get("ids") or []) if str(i).strip()]
    ttype = {"class": "class", "multi_class": "class",
             "multi_student": "student", "single": "student"}.get(stype)
    desired = set(ids) if ttype else set()
    # 增量 diff：只删不在新集合里的、只插新增的。提交空 targets 时不会清空原有定向。
    placeholders = ",".join("?" * len(desired)) if desired else ""
    if ttype and desired:
        db.execute(
            f"DELETE FROM {table} WHERE {idcol}=? AND target_type=? AND target_id NOT IN ({placeholders})",
            (owner_id, ttype, *desired),
        )
        for tid in desired:
            db.execute(f"INSERT OR IGNORE INTO {table} ({idcol}, target_type, target_id) VALUES (?,?,?)",
                       (owner_id, ttype, tid))
        db.execute(f"DELETE FROM {table} WHERE {idcol}=? AND target_type<>?", (owner_id, ttype))
    else:
        db.execute(f"DELETE FROM {table} WHERE {idcol}=?", (owner_id,))
    return stype, ids


@bp.patch("/files/<fid>")
@teacher_required
def api_file_patch(fid: str):
    data = _body()
    row = query_one("SELECT * FROM files WHERE id=?", (fid,))
    if row is None:
        return _err("文件不存在", 404)
    if row["status"] in ("withdrawn", "deleted"):
        return _err("已撤回或已删除的内容不能编辑")
    note = []
    # —— 先校验，后写库：避免在事务中途 return 造成“权限目标已删、scope 未改”的脏状态 ——
    scope, scope_err = None, None
    if "scope" in data and data["scope"] is not None:
        raw_scope = data["scope"]
        if isinstance(raw_scope, dict):
            raw_scope = dict(raw_scope)
            if (raw_scope.get("type") == "single" and not (raw_scope.get("ids") or [])
                    and data.get("bind_student_id")):
                raw_scope["ids"] = [str(data["bind_student_id"])]
        scope, scope_err = _normalized_scope(raw_scope)
        if scope_err:
            return _err(scope_err)
    if data.get("bind_student_id") and not query_one(
        "SELECT 1 FROM students WHERE id=?", (str(data["bind_student_id"]),)
    ):
        return _err("学生不存在")
    if "folder_id" in data:
        folder_err = _folder_error(data["folder_id"])
        if folder_err:
            return _err(folder_err)
    if "note_body" in data and len(str(data["note_body"])) > NOTE_MAX_CHARS:
        return _err(f"正文过长（最多 {NOTE_MAX_CHARS} 字）")

    with tx() as db:
        if scope is not None:
            stype, ids = _apply_scope(db, fid, scope)
            bound = None
            if stype == "single":
                bound = ids[0] if ids else str(data.get("bind_student_id"))
            db.execute("UPDATE files SET scope_type=?, bound_student_id=? WHERE id=?", (stype, bound, fid))
            note.append(f"权限改为 {SCOPE_LABEL.get(stype, stype)}")
            if stype != "single" and row["bound_student_id"]:
                note.append("已清除绑定")
        if data.get("bind_student_id"):
            sid = str(data["bind_student_id"])
            db.execute(
                "UPDATE files SET scope_type='single', bound_student_id=?, match_status='manual_rebound' WHERE id=?",
                (sid, fid),
            )
            db.execute("DELETE FROM file_scope_targets WHERE file_id=?", (fid,))
            note.append(f"改绑到 {sid}")
        if "folder_id" in data:
            fid_folder = data["folder_id"]
            db.execute("UPDATE files SET folder_id=? WHERE id=?",
                       (int(fid_folder) if fid_folder not in (None, "", 0, "0") else None, fid))
            note.append("更换文件夹")
        if "title" in data and row["kind"] == "note":
            db.execute("UPDATE files SET title=? WHERE id=?", (str(data["title"]).strip(), fid))
        if row["kind"] == "note" and "note_body" in data:
            db.execute("UPDATE files SET note_body=? WHERE id=?", (str(data["note_body"]), fid))
    audit("file_update", f"{fid} {'；'.join(note)}")
    return _ok(message="；".join(note) or "已保存")


@bp.post("/files/<fid>/withdraw")
@teacher_required
def api_file_withdraw(fid: str):
    row = query_one("SELECT * FROM files WHERE id=?", (fid,))
    if row is None:
        return _err("文件不存在", 404)
    if row["status"] == "withdrawn":
        return _err("该文件已撤回")
    if row["status"] == "deleted":
        return _err("该文件已删除，不能撤回")
    with tx() as db:
        db.execute("UPDATE files SET status='withdrawn' WHERE id=?", (fid,))
    audit("file_withdraw", f"{fid} {row['title']}")
    return _ok(message="已撤回，学生不可见（不可再次发布）")


@bp.post("/files/<fid>/delete")
@teacher_required
def api_file_delete(fid: str):
    row = query_one("SELECT * FROM files WHERE id=?", (fid,))
    if row is None:
        return _err("文件不存在", 404)
    if row["status"] == "deleted":
        return _err("该文件已在回收站")
    folder_name = None
    if row["folder_id"]:
        f = query_one("SELECT name FROM folders WHERE id=?", (row["folder_id"],))
        folder_name = f["name"] if f else None
    with tx() as db:
        db.execute(
            "UPDATE files SET status='deleted', deleted_at=?, folder_snapshot=? WHERE id=?",
            (now_iso(), folder_name or row["folder_snapshot"], fid),
        )
    audit("file_delete", f"{fid} {row['title']}")
    return _ok(message="已移入回收站（不可还原，统计保留）")


@bp.post("/files/<fid>/retry-convert")
@teacher_required
def api_file_retry(fid: str):
    row = query_one("SELECT * FROM files WHERE id=?", (fid,))
    if row is None:
        return _err("文件不存在", 404)
    if row["fmt_key"] not in ("word", "ppt", "excel", "video"):
        return _err("该格式无需转换")
    with tx() as db:
        db.execute("UPDATE files SET preview_status='pending', preview_error=NULL WHERE id=?", (fid,))
    kind = "sheet" if row["fmt_key"] == "excel" else ("video" if row["fmt_key"] == "video" else "pdf")
    convert.enqueue(fid, kind)
    audit("file_retry_convert", fid)
    return _ok(message="已重新加入转换队列")


# ======================= 纯文本 =======================

@bp.post("/notes")
@teacher_required
def api_note_create():
    data = _body()
    title = str(data.get("title") or "").strip()
    body = str(data.get("body") or "")
    if not title:
        return _err("请填写标题")
    if not body.strip():
        return _err("请填写正文")
    if len(body) > NOTE_MAX_CHARS:
        return _err(f"正文过长（最多 {NOTE_MAX_CHARS} 字）")
    scope, scope_err = _normalized_scope(data.get("scope") or {"type": "none", "ids": []})
    if scope_err:
        return _err(scope_err)
    folder_err = _folder_error(data.get("folder_id"))
    if folder_err:
        return _err(folder_err)
    fid = new_id()
    with tx() as db:
        stype, ids = _apply_scope(db, fid, scope)
        bound = ids[0] if stype == "single" and ids else None
        db.execute(
            "INSERT INTO files (id, kind, title, orig_name, ext, fmt_key, size, storage_path, preview_path,"
            " preview_status, folder_id, scope_type, bound_student_id, status, sent_at, confirmed_at, note_body,"
            " match_status, orig_name_snapshot, created_at) VALUES (?,?,?,NULL,NULL,'note',0,NULL,NULL,'none',?,?,?,'published',?,?,?,NULL,NULL,?)",
            (fid, "note", title, data.get("folder_id") or None, stype, bound, now_iso(), now_iso(), body, now_iso()),
        )
    audit("note_create", f"{title}")
    return _ok(id=fid)


@bp.patch("/notes/<fid>")
@teacher_required
def api_note_update(fid: str):
    row = query_one("SELECT * FROM files WHERE id=? AND kind='note'", (fid,))
    if row is None:
        return _err("纯文本不存在", 404)
    if row["status"] != "published":
        return _err("已撤回或已删除的纯文本不能编辑，请重新发布")
    data = _body()
    scope = None
    if data.get("scope"):
        scope, scope_err = _normalized_scope(data["scope"])
        if scope_err:
            return _err(scope_err)
    if "body" in data and len(str(data["body"])) > NOTE_MAX_CHARS:
        return _err(f"正文过长（最多 {NOTE_MAX_CHARS} 字）")
    if "folder_id" in data:
        folder_err = _folder_error(data["folder_id"])
        if folder_err:
            return _err(folder_err)
    with tx() as db:
        if "title" in data:
            db.execute("UPDATE files SET title=? WHERE id=?", (str(data["title"]).strip(), fid))
        if "body" in data:
            db.execute("UPDATE files SET note_body=? WHERE id=?", (str(data["body"]), fid))
        if scope is not None:
            stype, ids = _apply_scope(db, fid, scope)
            bound = ids[0] if stype == "single" and ids else None
            db.execute("UPDATE files SET scope_type=?, bound_student_id=? WHERE id=?", (stype, bound, fid))
        if "folder_id" in data:
            db.execute("UPDATE files SET folder_id=? WHERE id=?", (data["folder_id"] or None, fid))
    audit("note_update", fid)
    return _ok()


@bp.delete("/notes/<fid>")
@teacher_required
def api_note_delete(fid: str):
    with tx() as db:
        db.execute("UPDATE files SET status='deleted', deleted_at=? WHERE id=? AND kind='note'", (now_iso(), fid))
    audit("note_delete", fid)
    return _ok()


# ======================= 成绩 =======================

def _sheet_names(path: str, ext: str) -> list[str]:
    if ext == ".xls":
        import xlrd

        return xlrd.open_workbook(path).sheet_names()
    from openpyxl import load_workbook

    return load_workbook(path, read_only=True, data_only=True).sheetnames


def _read_sheet(path: str, ext: str, sheet_name: str) -> list[list]:
    if ext == ".xls":
        import xlrd

        book = xlrd.open_workbook(path)
        sh = book.sheet_by_name(sheet_name)
        out = []
        for r in range(sh.nrows):
            row = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                v = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        v = datetime(*xlrd.xldate_as_tuple(v, book.datemode)).strftime("%Y-%m-%d")
                    except Exception:
                        pass
                row.append(v)
            out.append(row)
        return out

    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    ws = wb[sheet_name]
    return [[c.value for c in row] for row in ws.iter_rows()]


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if abs(v - int(v)) < 1e-9 else f"{v:.10g}"
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    return str(v).strip()


@bp.post("/grades/upload")
@teacher_required
def api_grade_upload():
    f = request.files.get("file")
    if f is None or not f.filename:
        return _err("请选择 Excel 文件")
    ext = ext_of(f.filename)
    if ext not in (".xlsx", ".xls", ".xlsm"):
        return _err("仅支持 xls / xlsx 成绩表")
    gid_dir = ensure_dir(os.path.join(current_app.config["FILES_DIR"], "grades"))
    tmp = os.path.join(gid_dir, "upload_" + new_id() + ext)
    f.save(tmp)
    if os.path.getsize(tmp) > current_app.config["MAX_FILE_BYTES"]:
        os.remove(tmp)
        return _err(f"文件超过 {human_size(current_app.config['MAX_FILE_BYTES'])}")
    try:
        sheets = _sheet_names(tmp, ext)
    except ImportError:
        os.remove(tmp)
        return _err("服务器未安装 xlrd，暂不能读取 .xls；请另存为 .xlsx 后上传")
    except Exception:
        os.remove(tmp)
        return _err("文件无法解析，请确认是 Excel 成绩表")
    if not sheets:
        os.remove(tmp)
        return _err("工作表为空")

    title = title_of(f.filename)
    with tx() as db:
        cur = db.execute(
            "INSERT INTO grades (title, orig_name, storage_path, sheet_name, header_rows, scope_type, status,"
            " sent_at, header_json, ident_columns_json, created_at) VALUES (?,?,?,?,1,'none','draft',NULL,'[]','{}',?)",
            (title, f.filename, tmp, sheets[0], now_iso()),
        )
        gid = cur.lastrowid
    audit("grade_upload", f"{title} ({gid})")
    return _ok(grade_id=gid, title=title, sheets=sheets, path_ext=ext)


@bp.get("/grades/<int:gid>/sheets")
@teacher_required
def api_grade_sheets(gid: int):
    g = query_one("SELECT * FROM grades WHERE id=?", (gid,))
    if g is None:
        return _err("成绩记录不存在", 404)
    try:
        sheets = _sheet_names(g["storage_path"], ext_of(g["orig_name"] or ""))
    except Exception as exc:
        return _err(f"读取失败：{exc}")
    return _ok(id=g["id"], title=g["title"], sheets=sheets, sheet_name=g["sheet_name"],
               header_rows=g["header_rows"], status=g["status"])


def _build_header(rows: list[list], header_rows: int) -> tuple[list[str], int]:
    """返回 (表头文本列表, 数据起始行索引)。两行表头自动拼接为“科目·题号”。"""
    if not rows:
        return [], 0
    ncols = max(len(r) for r in rows[:header_rows])
    if header_rows == 1:
        header = [_cell_text(rows[0][i]) if i < len(rows[0]) else "" for i in range(ncols)]
        return header, 1
    top = [_cell_text(rows[0][i]) if i < len(rows[0]) else "" for i in range(ncols)]
    sub = [_cell_text(rows[1][i]) if i < len(rows[1]) else "" for i in range(ncols)]
    # 水平合并：左侧填充
    for i in range(1, ncols):
        if not top[i]:
            top[i] = top[i - 1]
    header = []
    for i in range(ncols):
        if top[i] and sub[i] and top[i] != sub[i]:
            header.append(f"{top[i]}·{sub[i]}")
        else:
            header.append(top[i] or sub[i])
    return header, 2


@bp.post("/grades/parse")
@teacher_required
def api_grade_parse():
    data = _body()
    gid = data.get("grade_id")
    g = query_one("SELECT * FROM grades WHERE id=?", (gid,))
    if g is None:
        return _err("成绩记录不存在", 404)
    if g["status"] != "draft":
        return _err("只有草稿状态的成绩可以重新解析")
    sheet = data.get("sheet") or g["sheet_name"]
    try:
        header_rows = int(data.get("header_rows") or 1)
    except (TypeError, ValueError):
        return _err("表头行数只能是 1 或 2")
    if header_rows not in (1, 2):
        return _err("表头行数只能是 1 或 2")

    ext = ext_of(g["orig_name"] or "")
    try:
        rows = _read_sheet(g["storage_path"], ext, sheet)
    except Exception as exc:
        return _err(f"读取工作表失败：{exc}")

    header, start = _build_header(rows, header_rows)
    ncols = len(header)

    # 标识列自动识别
    ident = {}
    for i, h in enumerate(header):
        if "学号" in h:
            ident.setdefault("no", i)
        elif "考号" in h:
            ident.setdefault("exam", i)
        elif "姓名" in h:
            ident.setdefault("name", i)
        elif "班级" in h:
            ident.setdefault("class", i)
    for k, v in (data.get("ident_columns") or {}).items():
        if v is not None and v != "":
            ident[k] = int(v)

    roster = _roster()
    parsed = []
    for idx, row in enumerate(rows[start:], start=start + 1):
        cells = [_cell_text(row[i]) if i < len(row) else "" for i in range(ncols)]
        if not any(cells):
            continue
        raw = {
            "no": cells[ident["no"]] if "no" in ident and ident["no"] < ncols else "",
            "exam": cells[ident["exam"]] if "exam" in ident and ident["exam"] < ncols else "",
            "name": cells[ident["name"]] if "name" in ident and ident["name"] < ncols else "",
            "class": cells[ident["class"]] if "class" in ident and ident["class"] < ncols else "",
        }
        m = match_grade_row(raw, roster)
        parsed.append({"cells": cells, "raw": raw, "match": m, "excel_row": idx})

    with tx() as db:
        # 重新解析不得冲掉教师的手工改绑：按 (学号, 姓名) 回填 manual_rebound 行的绑定
        manual = {
            (str(r["raw_no"] or ""), str(r["raw_name"] or "")): (r["student_id"], r["match_status"])
            for r in query(
                "SELECT raw_no, raw_name, student_id, match_status FROM grade_rows"
                " WHERE grade_id=? AND match_status='manual_rebound' AND student_id IS NOT NULL",
                (gid,),
            )
        }
        db.execute("DELETE FROM grade_rows WHERE grade_id=?", (gid,))
        for p in parsed:
            sid = p["match"]["student_id"]
            status = p["match"]["status"]
            kept = manual.get((str(p["raw"]["no"] or ""), str(p["raw"]["name"] or "")))
            if kept and kept[0]:
                sid, status = kept[0], "manual_rebound"
            db.execute(
                "INSERT INTO grade_rows (grade_id, student_id, row_json, match_status, raw_name, raw_class, raw_no)"
                " VALUES (?,?,?,?,?,?,?)",
                (gid, sid, json.dumps(p["cells"], ensure_ascii=False),
                 status, p["raw"]["name"], p["raw"]["class"], p["raw"]["no"]),
            )
        db.execute(
            "UPDATE grades SET sheet_name=?, header_rows=?, header_json=?, ident_columns_json=? WHERE id=?",
            (sheet, header_rows, json.dumps(header, ensure_ascii=False),
             json.dumps(ident, ensure_ascii=False), gid),
        )

    # 回读行 ID，便于逐行改绑
    stored = query("SELECT * FROM grade_rows WHERE grade_id=? ORDER BY id", (gid,))
    items = [{
        "id": s["id"], "cells": json.loads(s["row_json"]), "match_status": s["match_status"],
        "match_label": MATCH_LABEL.get(s["match_status"], s["match_status"]),
        "student_id": s["student_id"],
        "note": parsed[i]["match"]["note"] if i < len(parsed) else "",
    } for i, s in enumerate(stored)]

    matched = sum(1 for s in stored if s["student_id"])
    return _ok(header=header, rows=items, matched=matched, total=len(stored), ident=ident, sheet=sheet)


@bp.patch("/grade-rows/<int:rid>/bind")
@teacher_required
def api_grade_row_bind(rid: int):
    data = _body()
    sid = str(data.get("student_id") or "")
    row = query_one("SELECT * FROM grade_rows WHERE id=?", (rid,))
    if row is None:
        return _err("行不存在", 404)
    g = query_one("SELECT status FROM grades WHERE id=?", (row["grade_id"],))
    if g is None or g["status"] != "draft":
        return _err("只有草稿状态的成绩可以改绑")
    if not sid:
        return _err("请选择学生")
    if not query_one("SELECT 1 FROM students WHERE id=?", (sid,)):
        return _err("学生不存在")
    dup = query_one(
        "SELECT id FROM grade_rows WHERE grade_id=? AND student_id=? AND id<>?", (row["grade_id"], sid, rid)
    )
    if dup:
        return _err("该学生已被另一行绑定，请先解除后再改绑")
    with tx() as db:
        db.execute("UPDATE grade_rows SET student_id=?, match_status='manual_rebound' WHERE id=?", (sid, rid))
    audit("grade_row_bind", f"{rid} -> {sid}")
    return _ok()


@bp.post("/grades/<int:gid>/confirm")
@teacher_required
def api_grade_confirm(gid: int):
    """成绩发布：按已匹配行自动绑定学生，不再让教师选择全局权限。

    每一行成绩本就带学生身份，权限应由匹配结果决定，而非教师再选一次
    （选“全班可见”会把张三的成绩发给全班）。因此：
      - 权限固定为 multi_student，目标 = 所有已匹配行的 student_id；
      - 学生能进入成绩列表靠 scope 命中，能看到内容还须有本人行，双重约束；
      - 未匹配 / 同名冲突 / 改绑失败的行没有 student_id，自动跳过、不发布。
    """
    g = query_one("SELECT * FROM grades WHERE id=?", (gid,))
    if g is None:
        return _err("成绩记录不存在", 404)
    if g["status"] == "deleted":
        return _err("该成绩已删除，不能发布")
    if g["status"] != "draft":
        return _err("只有草稿状态的成绩可以发布")
    matched_rows = query(
        "SELECT student_id FROM grade_rows WHERE grade_id=? AND student_id IS NOT NULL AND student_id<>''",
        (gid,),
    )
    matched = len(matched_rows)
    if not matched:
        return _err("没有匹配到任何学生，无法发布")
    # 去重后的学生即本次发布的权限目标；_apply_scope 会先清旧目标再写入。
    student_ids = sorted({str(r["student_id"]) for r in matched_rows})
    scope = {"type": "multi_student", "ids": student_ids}
    with tx() as db:
        stype, ids = _apply_scope(db, gid, scope, kind="grade")
        db.execute("UPDATE grades SET scope_type=?, status='published', sent_at=? WHERE id=?",
                   (stype, now_iso(), gid))
    # 真实可见人数 = 权限范围 ∩ 有数据行（与前端展示口径一致）
    visible = _visible_grade_students(gid, stype)
    try:
        from ..plugins.host_api import emit_event

        emit_event("grade.published", {"grade_id": gid, "title": g["title"],
                                       "students": student_ids})
    except Exception:
        pass
    audit("grade_confirm", f"{g['title']} 发布 {matched} 行，按行绑定 {len(student_ids)} 名学生，可见 {visible} 人")
    msg = f"已发布：{visible} 名学生可查看本人成绩（共 {matched} 行，未匹配行已跳过）"
    return _ok(message=msg, matched=matched, visible=visible, bound=len(student_ids))


def _visible_grade_students(gid: int, stype: str) -> int:
    """按当前权限与数据行求真实可见学生数。"""
    from ..visibility import scope_matches

    g = query_one("SELECT * FROM grades WHERE id=?", (gid,))
    if g is None:
        return 0
    targets = query("SELECT target_type, target_id FROM grade_scope_targets WHERE grade_id=?", (gid,))
    rows = query("SELECT student_id FROM grade_rows WHERE grade_id=? AND student_id IS NOT NULL", (gid,))
    ids = {r["student_id"] for r in rows}
    n = 0
    for sid in ids:
        stu = query_one("SELECT * FROM students WHERE id=?", (sid,))
        if stu is None:
            continue
        if scope_matches(stu, stype, None, targets):
            n += 1
    return n


@bp.post("/grades/<int:gid>/withdraw")
@teacher_required
def api_grade_withdraw(gid: int):
    g = query_one("SELECT * FROM grades WHERE id=?", (gid,))
    if g is None:
        return _err("成绩记录不存在", 404)
    if g["status"] != "published":
        return _err("只有已发布的成绩可以撤回")
    with tx() as db:
        db.execute("UPDATE grades SET status='withdrawn' WHERE id=?", (gid,))
    audit("grade_withdraw", str(gid))
    return _ok(message="已撤回")


@bp.post("/grades/<int:gid>/delete")
@teacher_required
def api_grade_delete(gid: int):
    row = query_one("SELECT storage_path, status FROM grades WHERE id=?", (gid,))
    if row is None:
        return _err("成绩记录不存在", 404)
    if row["status"] == "deleted":
        return _err("该成绩已删除")
    with tx() as db:
        # 源 Excel 同步物理删除；已发布/已撤回的成绩行保留供统计
        db.execute("UPDATE grades SET status='deleted', storage_path=NULL WHERE id=?", (gid,))
    if row and row["storage_path"] and os.path.exists(row["storage_path"]):
        try:
            os.remove(row["storage_path"])
        except OSError:
            pass
    audit("grade_delete", str(gid))
    return _ok(message="已永久删除源成绩表（不可恢复，统计记录保留）")


# ======================= 功能管控 =======================

@bp.get("/settings")
@teacher_required
def api_settings_get():
    scope = request.args.get("scope") or "global"
    scope_id = request.args.get("scope_id") or ""
    rows = query("SELECT * FROM settings WHERE scope_type=? AND scope_id=?", (scope, scope_id))
    return jsonify({r["key"]: json.loads(r["value"]) for r in rows})


@bp.put("/settings")
@teacher_required
def api_settings_put():
    data = _body()
    scope_type = data.get("scope") or "global"
    scope_id = str(data.get("scope_id") or "")
    if scope_type == "global":
        scope_id = ""
    if scope_type != "global":
        return _err("功能管控只支持全局范围")
    scope_id = ""
    values = data.get("values") or {}
    changed = []
    with tx() as db:
        for key, val in values.items():
            if key not in DEFAULTS:
                continue
            if val is None:
                clear_setting(scope_type, scope_id, key)
                changed.append(f"{key}=继承")
                continue
            if isinstance(DEFAULTS[key], bool):
                # 禁止 bool(val)：字符串 "false"/"0" 会被当成 True
                val = as_bool(val)
            else:
                try:
                    val = max(0, int(val))
                except (TypeError, ValueError):
                    continue
            set_setting(scope_type, scope_id, key, val)
            changed.append(f"{key}={val}")
    audit("settings_update", f"{scope_type}:{scope_id} " + "，".join(changed[:12]))
    return _ok(changed=len(changed))


@bp.get("/settings/effective")
@teacher_required
def api_settings_effective():
    sid = request.args.get("student") or ""
    stu = query_one("SELECT * FROM students WHERE id=?", (sid,))
    if stu is None:
        return _err("学生不存在", 404)
    vals, sources = effective_settings(stu, with_sources=True)
    return jsonify({"student": {"id": stu["id"], "name": stu["name"], "class_name": stu["class_name"]},
                    "values": vals, "sources": sources})


# ======================= 文件明细（教师抽屉） =======================

@bp.get("/files/<fid>/detail")
@teacher_required
def api_file_detail(fid: str):
    """某文件的逐学生打开明细，按“人数”统计（打开过=有 file_views 记录）。

    可见学生集合复用 visibility.scope_matches，与学生端可见性引擎完全一致，
    避免“教师端明细里出现学生端看不到的人”这类口径冲突。
    """
    f = query_one("SELECT * FROM files WHERE id=?", (fid,))
    if f is None or f["status"] == "deleted":
        return _err("文件不存在", 404)
    targets = query("SELECT target_type, target_id FROM file_scope_targets WHERE file_id=?", (fid,))
    students = query("SELECT id, name, class_name FROM students WHERE is_active=1 ORDER BY class_name, id")
    viewed = {r["student_id"]: r for r in query("SELECT * FROM file_views WHERE file_id=?", (fid,))}

    detail = []
    for s in students:
        if not scope_matches(s, f["scope_type"], f["bound_student_id"], targets):
            continue
        v = viewed.get(s["id"])
        detail.append({
            "id": s["id"], "name": s["name"], "class_name": s["class_name"],
            "opened": v is not None,
            "count": (v["open_count"] if v else 0) or 0,
            "seconds": (v["total_seconds"] if v else 0) or 0,
            "last_open": (v["last_open"] if v else "") or "",
        })
    total = len(detail)
    opened_n = sum(1 for d in detail if d["opened"])
    return jsonify({
        "title": f["title"],
        "scope_type": f["scope_type"],
        "bound_student_id": f["bound_student_id"],
        "total": total, "opened": opened_n, "unopened": total - opened_n,
        "rate": (round(opened_n / total * 100) if total else 0),  # 按人数，不按打开次数
        "items": detail,
    })


# ======================= 统计 =======================

@bp.get("/stats/personal")
@teacher_required
def api_stats_personal():
    date_err = validate_date_range(request.args.get("from", ""), request.args.get("to", ""))
    if date_err:
        return _err(date_err)
    return jsonify({"items": personal_rows(request.args.get("from", ""), request.args.get("to", ""),
                                           request.args.get("student", ""), request.args.get("class", ""))})


@bp.get("/stats/public")
@teacher_required
def api_stats_public():
    date_err = validate_date_range(request.args.get("from", ""), request.args.get("to", ""))
    if date_err:
        return _err(date_err)
    return jsonify({"items": public_rows(request.args.get("from", ""), request.args.get("to", ""),
                                         request.args.get("student", ""), request.args.get("class", ""))})


@bp.get("/stats/grades")
@teacher_required
def api_stats_grades():
    date_err = validate_date_range(request.args.get("from", ""), request.args.get("to", ""))
    if date_err:
        return _err(date_err)
    return jsonify({"items": grade_rows(request.args.get("from", ""), request.args.get("to", ""),
                                        request.args.get("student", ""), request.args.get("class", ""))})


@bp.get("/stats/class-summary")
@teacher_required
def api_stats_class():
    date_err = validate_date_range(request.args.get("from", ""), request.args.get("to", ""))
    if date_err:
        return _err(date_err)
    return jsonify({"items": class_summary(request.args.get("from", ""), request.args.get("to", ""),
                                           request.args.get("class", ""))})


@bp.get("/stats/export")
@teacher_required
def api_stats_export():
    tab = request.args.get("tab") or "personal"
    fmt = request.args.get("fmt") or "csv"
    date_from = request.args.get("from", "")
    date_to = request.args.get("to", "")
    sid = request.args.get("student", "")
    cls = request.args.get("class", "")
    date_err = validate_date_range(date_from, date_to)
    if date_err:
        return _err(date_err)
    if tab == "class":
        summary = class_summary(date_from, date_to, cls)
        rows, name = class_summary_rows(summary), "班级汇总"
        class_summary_data = summary
    elif tab == "public":
        rows, name = public_rows(date_from, date_to, sid, cls), "公共资料统计"
    elif tab == "grades":
        rows, name = grade_rows(date_from, date_to, sid, cls), "成绩统计"
    else:
        rows, name = personal_rows(date_from, date_to, sid, cls), "个人报告统计"

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    audit("stats_export", f"{tab} {fmt} {len(rows)} 行")
    if fmt == "xlsx":
        data = export_class_xlsx(class_summary_data, name) if tab == "class" else export_xlsx(rows, name[:28] or "统计")
        return Response(
            data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={tab}_{stamp}.xlsx"},
        )
    data = export_class_csv(class_summary_data) if tab == "class" else export_csv(rows)
    return Response(
        data, mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={tab}_{stamp}.csv"},
    )


# ======================= 公告 / 回收站 / 日志 =======================

@bp.get("/announcement")
@teacher_required
def api_announcement_get():
    row = query_one("SELECT * FROM announcement WHERE id=1")
    return jsonify({"content": row["content"] if row else "", "enabled": bool(row["enabled"]) if row else True})


@bp.put("/announcement")
@teacher_required
def api_announcement_put():
    data = _body()
    content = str(data.get("content") or "").strip()
    if len(content) > 2000:
        return _err("公告过长（最多 2000 字）")
    enabled = 1 if data.get("enabled", True) else 0
    with tx() as db:
        db.execute("UPDATE announcement SET content=?, enabled=?, updated_at=? WHERE id=1",
                   (content, enabled, now_iso()))
    audit("announcement_update", f"enabled={enabled}")
    return _ok()


@bp.get("/recycle-bin")
@teacher_required
def api_recycle():
    rows = query("SELECT id, title, orig_name, size, deleted_at, folder_id FROM files WHERE status='deleted' AND purged=0")
    return jsonify({"items": [dict(r) for r in rows], "total": len(rows),
                    "size": human_size(sum(r["size"] or 0 for r in rows))})


@bp.post("/recycle-bin/empty")
@teacher_required
def api_recycle_empty():
    rows = query("SELECT * FROM files WHERE status='deleted' AND purged=0")
    freed = 0
    for r in rows:
        if r["storage_path"] and os.path.exists(r["storage_path"]):
            try:
                freed += os.path.getsize(r["storage_path"])
                os.remove(r["storage_path"])
            except OSError:
                pass
        convert.cleanup_preview(r["id"])
    # 成绩源 Excel：已删除成绩的源文件一并清理（成绩行保留供统计）
    for g in query("SELECT id, storage_path FROM grades WHERE status='deleted'"):
        if g["storage_path"] and os.path.exists(g["storage_path"]):
            try:
                freed += os.path.getsize(g["storage_path"])
                os.remove(g["storage_path"])
            except OSError:
                pass
    with tx() as db:
        db.execute("UPDATE files SET purged=1, storage_path=NULL, preview_path=NULL WHERE status='deleted' AND purged=0")
        db.execute("UPDATE grades SET storage_path=NULL WHERE status='deleted' AND storage_path IS NOT NULL")
        db.execute(
            "DELETE FROM item_reads WHERE kind='file' AND item_id IN"
            " (SELECT id FROM files WHERE status='deleted')"
        )
    audit("recycle_empty", f"物理删除 {len(rows)} 个文件，释放 {human_size(freed)}")
    return _ok(count=len(rows), freed=human_size(freed))


@bp.get("/sso-logs")
@teacher_required
def api_sso_logs():
    rows = query("SELECT * FROM sso_logs ORDER BY id DESC LIMIT 300")
    return jsonify({"items": [dict(r) for r in rows]})


@bp.get("/audit-logs")
@teacher_required
def api_audit_logs():
    rows = query("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 300")
    return jsonify({"items": [dict(r) for r in rows]})


@bp.get("/files/<file_id>/stream")
@teacher_required
def api_teacher_stream(file_id: str):
    """教师预览取流：不经过学生可见性过滤（教师可预览任意文件），只看不计。

    pdf.js 官方 viewer 以 iframe 方式加载，需要一个同源、带教师会话的流地址；
    学生端仍走 files_api.stream 的学生权限校验，两者互不影响。
    """
    from flask import abort

    from .files_api import _stream_response
    from ..utils import mime_of

    row = query_one("SELECT * FROM files WHERE id=? AND status<>'deleted'", (file_id,))
    if row is None:
        abort(404)
    variant = request.args.get("variant", "original")
    path = row["storage_path"]
    filename = row["orig_name"] or row["title"]
    mimetype = mime_of(row["orig_name"] or "x" + (row["ext"] or ""))
    # Word / PPT 先转 PDF；只有转换成功才提供预览流
    if variant == "preview":
        if row["preview_status"] != "ready" or not row["preview_path"] or not os.path.exists(row["preview_path"]):
            return jsonify({"error": "not_ready"}), 409
        path = row["preview_path"]
        filename = row["title"] + ".pdf"
        mimetype = "application/pdf"
    if not path or not os.path.exists(path):
        abort(404)
    return _stream_response(path, mimetype, filename, inline=True)


# ======================= 插件管理 =======================
# 插件的业务数据一律在插件自己的库里；主库只存元数据（plugins 表）。

def _plugin_registry():
    from ..plugins import get_registry

    return get_registry()


def _plugin_dir_of(pid: str) -> str:
    return os.path.join(current_app.config["PLUGIN_DIR"], pid)


def _valid_pid(pid: str) -> bool:
    """校验插件 id。

    这一层校验是 P0 级：`POST /api/plugins/..%2Funinstall` 曾能把 purge_data
    传成 true 删掉整个 `data/` 目录（库 + 原文件 + 预览全没）。路由参数里带
    `%2F` 时 Flask 会把它解成 `/`，所以必须显式校验格式，不能只信路由匹配。
    """
    from ..plugins.manifest import PLUGIN_ID_RE

    return bool(PLUGIN_ID_RE.match(pid or ""))


def _bad_pid():
    return _err("非法的插件 id（需小写字母开头，3~32 位小写字母/数字/下划线）", 400)


@bp.get("/plugins")
@teacher_required
def api_plugins_list():
    """已安装插件清单（含启用状态、可用版本、运行统计）。"""
    from ..plugins.loader import plugin_status

    registry = _plugin_registry()
    known = {r["id"]: dict(r) for r in query("SELECT * FROM plugins")}
    pids = sorted(set(list(known.keys()) + registry.ids()))
    out = []
    for pid in pids:
        info = plugin_status(current_app, registry, pid)
        meta = known.get(pid, {})
        info["db_status"] = meta.get("status", "")
        info["error"] = meta.get("error", "")
        info["installed_at"] = meta.get("installed_at", "")
        out.append(info)
    return jsonify({"plugins": out})


@bp.post("/plugins/install")
@teacher_required
def api_plugins_install():
    """上传插件包并安装 / 升级（无需重启，即刻生效）。"""
    import hashlib

    from ..plugins.loader import (DowngradeBlocked, PluginError, install, save_to_db)

    upload = request.files.get("file")
    if upload is None or not (upload.filename or "").strip():
        return _err("请选择插件包（.zip）")
    if not upload.filename.lower().endswith(".zip"):
        return _err("插件包必须是 .zip 压缩包")

    allow_downgrade = str(request.form.get("allow_downgrade") or "").lower() in ("1", "true", "on", "yes")
    limit = current_app.config.get("PLUGIN_MAX_PACKAGE_BYTES") or 50 * 1024 * 1024
    tmp_dir = ensure_dir(current_app.config["TMP_DIR"])
    token = new_id()[:12]
    tmp_path = os.path.join(tmp_dir, f"plugin_{token}.zip")
    digest = hashlib.sha256()
    size = 0
    try:
        with open(tmp_path, "wb") as out:
            while True:
                chunk = upload.stream.read(1024 * 512)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    return _err(f"插件包超过上限（{limit // 1024 // 1024}MB）")
                digest.update(chunk)
                out.write(chunk)
        try:
            result = install(current_app, _plugin_registry(), Path(tmp_path),
                             upload.filename, allow_downgrade=allow_downgrade)
        except DowngradeBlocked as exc:
            audit("plugin_install", f"失败：{exc}")
            # 结构化 code：前端按码判断要不要弹二次确认，不依赖错误文案里的字眼。
            return jsonify({"error": "downgrade_blocked", "code": "downgrade_blocked",
                            "message": str(exc)}), 400
        except PluginError as exc:
            audit("plugin_install", f"失败：{exc}")
            return _err(str(exc), 400)
        manifest = result["manifest"]
        # 停用中的插件升级后仍是停用态：不能无条件写 enabled，否则老师明确关掉的
        # 功能会在升级后自己跑起来。
        still_enabled = bool(result.get("enabled", True))
        save_to_db(current_app, manifest["id"], manifest, digest.hexdigest(),
                   "enabled" if still_enabled else "disabled")
        action = {"new": "plugin_upgrade", "downgrade": "plugin_downgrade",
                  "same": "plugin_reinstall"}.get(result.get("change"), "plugin_install")
        audit(action, f"{manifest['id']} v{manifest['version']}"
                      + ("" if still_enabled else "（保持停用）"))
        return _ok(manifest=manifest, version=manifest.get("version", ""),
                   warnings=result.get("warnings", []),
                   upgraded=result.get("upgraded", False),
                   change=result.get("change", ""),
                   downgraded=result.get("downgraded", False),
                   enabled=still_enabled,
                   previous_version=result.get("previous_version"))
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


@bp.post("/plugins/inspect")
@teacher_required
def api_plugins_inspect():
    """只解包校验，不安装、不落盘：作者上传前的自检。

    上传 → 400 → 猜哪里错 的循环太慢；这个接口一次把 manifest、依赖、
    入口文件、静态资源都查一遍。
    """
    import shutil
    import tempfile

    from ..plugins.loader import (PluginError, _check_requirements, _extract_zip,
                                  _find_package_root)
    from ..plugins.manifest import ManifestError, load_manifest_file

    upload = request.files.get("file")
    if upload is None or not (upload.filename or "").strip():
        return _err("请选择插件包（.zip）")
    limit = current_app.config.get("PLUGIN_MAX_PACKAGE_BYTES") or 50 * 1024 * 1024
    tmp_dir = ensure_dir(current_app.config["TMP_DIR"])
    token = new_id()[:12]
    tmp_path = os.path.join(tmp_dir, f"inspect_{token}.zip")
    work = tempfile.mkdtemp(prefix="plug_inspect_", dir=tmp_dir)
    try:
        size = 0
        with open(tmp_path, "wb") as out:
            while True:
                chunk = upload.stream.read(1024 * 512)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    return _err(f"插件包超过上限（{limit // 1024 // 1024}MB）")
                out.write(chunk)
        try:
            warnings = _extract_zip(Path(tmp_path), Path(work), limit_bytes=limit)
            code_dir = _find_package_root(Path(work))
            manifest = load_manifest_file(code_dir)
        except (PluginError, ManifestError) as exc:
            return _ok(ok=False, problems=[str(exc)], warnings=[])
        problems = list(_check_requirements(manifest))
        # 入口模块的判定必须与 loader._load_module 完全一致：它先找 <module>.py，
        # 找不到再找 <module>/__init__.py（包形式入口）。预检只查前者时，
        # 包形式入口会被误报「入口模块不存在」，真装却 HTTP 200 —— 作者会以为
        # 包坏了，白白排查一轮。
        rel = manifest.module_name.replace(".", "/")
        if not ((code_dir / (rel + ".py")).is_file()
                or (code_dir / rel / "__init__.py").is_file()):
            problems.append(f"入口模块不存在：{manifest.module_name}.py"
                            f"（也找不到 {manifest.module_name.replace('.', '/')}/__init__.py）")
        for view in manifest.teacher_views + manifest.student_views:
            if (view.path or "/") == "/":
                warnings.append(f"视图「{view.key}」的 path 是根路径，插件需要有对应的 / 路由")
        return _ok(ok=not problems, problems=problems, warnings=warnings,
                   manifest=manifest.to_dict(),
                   entries=sum(1 for _ in code_dir.rglob("*") if _.is_file()))
    finally:
        shutil.rmtree(work, ignore_errors=True)
        try:
            os.remove(tmp_path)
        except OSError:
            pass


@bp.post("/plugins/<pid>/enable")
@teacher_required
def api_plugin_enable(pid: str):
    if not _valid_pid(pid):
        return _bad_pid()
    from ..plugins.loader import PluginError, plugin_status, save_to_db, set_enabled

    # 未安装的插件不允许落「启用」行：幽灵行会被 loader 当成「教师停用过」，
    # 之后真正安装同 id 插件时会被永久停用。
    if not plugin_status(current_app, _plugin_registry(), pid).get("installed"):
        return _err("插件未安装", 400)
    try:
        result = set_enabled(current_app, _plugin_registry(), pid, True)
    except PluginError as exc:
        # 加载失败的插件要能把真实原因落库，老师才知道"为什么启用不了"
        save_to_db(current_app, pid, {}, "", "error", str(exc))
        return _err(str(exc), 400)
    # 用真实 manifest 回写：以前这里导入了 save_to_db 却没调用，
    # 结果 status 一直是 disabled —— 重启后插件直接消失。
    save_to_db(current_app, pid, result.get("manifest") or {}, "", "enabled")
    audit("plugin_enable", pid)
    return _ok(enabled=True, version=result.get("version"))


@bp.post("/plugins/<pid>/disable")
@teacher_required
def api_plugin_disable(pid: str):
    if not _valid_pid(pid):
        return _bad_pid()
    from ..plugins.loader import PluginError, plugin_status, set_enabled, save_to_db

    if not plugin_status(current_app, _plugin_registry(), pid).get("installed"):
        return _err("插件未安装", 400)
    try:
        result = set_enabled(current_app, _plugin_registry(), pid, False)
    except PluginError as exc:
        return _err(str(exc), 400)
    # manifest 传空：save_to_db 用 COALESCE 保留已有的 name/version/manifest_json，
    # 不会再出现"停用后插件被改名成 id、版本变 —"。
    save_to_db(current_app, pid, {}, "", "disabled")
    audit("plugin_disable", pid)
    return _ok(**result)


@bp.post("/plugins/<pid>/rollback")
@teacher_required
def api_plugin_rollback(pid: str):
    if not _valid_pid(pid):
        return _bad_pid()
    from ..plugins.loader import PluginError, rollback, save_to_db

    version = str((_body().get("version") or "").strip())
    if not version:
        return _err("缺少 version")
    try:
        result = rollback(current_app, _plugin_registry(), pid, version)
    except PluginError as exc:
        return _err(str(exc), 400)
    # 停用中的插件回滚后仍是停用态（见 loader.rollback）
    still_enabled = bool(result.get("enabled", True))
    save_to_db(current_app, pid, result.get("manifest") or {}, "",
               "enabled" if still_enabled else "disabled")
    audit("plugin_rollback", f"{pid} → {version}"
                             + ("" if still_enabled else "（保持停用）"))
    return _ok(version=version, manifest=result.get("manifest"), enabled=still_enabled)


@bp.post("/plugins/<pid>/uninstall")
@teacher_required
def api_plugin_uninstall(pid: str):
    if not _valid_pid(pid):
        return _bad_pid()
    from ..plugins.loader import PluginError, uninstall

    body = _body()
    purge = bool(body.get("purge_data"))
    # 二次确认：必须把插件 id 原样打一遍（前端会要求输入），避免误点
    confirm = str(body.get("confirm") or "").strip()
    if confirm != pid:
        return _err(f"请输入插件 id「{pid}」以确认卸载", 400)
    try:
        result = uninstall(current_app, _plugin_registry(), pid, purge_data=purge)
    except PluginError as exc:
        # 幽灵行（目录已不在 / 从未安装）也要能删掉，否则这条记录永远清不掉
        if str(exc) == "插件未安装" and query_one("SELECT 1 FROM plugins WHERE id=?", (pid,)):
            execute("DELETE FROM plugins WHERE id=?", (pid,))
            audit("plugin_uninstall", f"{pid}（清理残留记录）")
            return _ok(ok=True, cleaned=True, message="已清理残留的插件记录")
        return _err(str(exc), 400)
    execute("DELETE FROM plugins WHERE id=?", (pid,))
    audit("plugin_uninstall", f"{pid}（{'连同数据' if purge else '保留数据'}）")
    return _ok(**result)


@bp.get("/plugins/<pid>/log")
@teacher_required
def api_plugin_log(pid: str):
    """查看插件日志尾部。"""
    if not _valid_pid(pid):
        return _bad_pid()
    path = os.path.join(_plugin_dir_of(pid), "logs", "plugin.log")
    if not os.path.isfile(path):
        return jsonify({"lines": []})
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()[-200:]
    return jsonify({"lines": [ln.rstrip("\n") for ln in lines]})


@bp.delete("/plugins/<pid>/log")
@teacher_required
def api_plugin_log_clear(pid: str):
    """清空插件日志（日志会轮转到 .1/.2/.3，清空是"全部清掉"）。"""
    if not _valid_pid(pid):
        return _bad_pid()
    base = os.path.join(_plugin_dir_of(pid), "logs")
    removed = 0
    if os.path.isdir(base):
        for name in os.listdir(base):
            if name.startswith("plugin.log"):
                try:
                    os.remove(os.path.join(base, name))
                    removed += 1
                except OSError:
                    pass
    # 文件被 unlink 后，插件 logger 的 handler 还握着已删除文件的句柄，
    # 不重建的话新日志写不进磁盘（教师清空日志后看到的一直是空）。
    try:
        from pathlib import Path as _Path

        from ..plugins.host_api import reset_plugin_logger

        reset_plugin_logger(pid, _Path(base) / "plugin.log")
    except Exception:
        pass
    audit("plugin_log_clear", pid)
    return _ok(removed=removed)


@bp.get("/plugins/<pid>/doctor")
@teacher_required
def api_plugin_doctor(pid: str):
    """插件体检：依赖、路由、数据库、权限、最近日志，一次看全。"""
    if not _valid_pid(pid):
        return _bad_pid()
    from ..plugins.loader import (PluginError, _check_requirements, current_version,
                                  list_versions, plugin_status)
    from ..plugins.manifest import ManifestError, load_manifest_file

    registry = _plugin_registry()
    status = plugin_status(current_app, registry, pid)
    if not status.get("installed"):
        return _err("插件未安装", 404)
    version = status.get("loaded_version") or current_version(current_app, pid)
    report = {"id": pid, "version": version, "enabled": status.get("enabled"),
              "versions": list_versions(current_app, pid), "problems": []}
    code_dir = Path(_plugin_dir_of(pid)) / "versions" / str(version or "")
    manifest = None
    try:
        manifest = load_manifest_file(code_dir)
    except ManifestError as exc:
        report["problems"].append(f"manifest 读取失败：{exc}")
    if manifest is not None:
        report["problems"].extend(_check_requirements(manifest))
        report["permissions"] = list(manifest.permissions)
        report["declared_apis"] = [a.name for a in manifest.apis]
    handle = registry.get(pid)
    if handle is not None:
        report["routes"] = sorted(
            {str(r.rule) for r in handle.app.url_map.iter_rules() if r.endpoint != "static"})
        report["exposed_apis"] = sorted(handle.apis.keys())
        report["calls"] = handle.calls
        report["errors"] = handle.errors
        report["avg_ms"] = handle.to_dict().get("avg_ms")
        missing = sorted(set(report.get("declared_apis") or []) - set(handle.apis.keys()))
        if missing:
            report["problems"].append("声明了但未实现（可能按条件注册）：" + "、".join(missing))
        db_file = Path(_plugin_dir_of(pid)) / "data" / "plugin.db"
        report["db_bytes"] = db_file.stat().st_size if db_file.is_file() else 0
    log_path = Path(_plugin_dir_of(pid)) / "logs" / "plugin.log"
    if log_path.is_file():
        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
            report["log_tail"] = [ln.rstrip("\n") for ln in fh.readlines()[-20:]]
    return jsonify(report)


@bp.get("/plugins/messages")
@teacher_required
def api_plugin_messages():
    """插件推送消息记录（按批次聚合；供教师端核对推送与阅读情况）。"""
    from ..messages import recent_pushes

    raw_limit = request.args.get("limit")
    if raw_limit not in (None, ""):
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            return _err("limit 必须是整数")
        limit = max(1, min(200, limit))
    else:
        limit = 50
    rows = recent_pushes(limit=limit)
    return jsonify({"messages": rows})


# ---- 插件管控项（教师端「功能管控」页用） ----

def _mask_secret(value) -> str:
    return "••••••" if str(value or "") else ""


@bp.get("/plugins/controls")
@teacher_required
def api_plugin_controls():
    """插件声明的管控项及当前值（值存插件自己的库）。"""
    registry = _plugin_registry()
    out = []
    for handle, ctrl in registry.controls():
        try:
            value = handle.ctx.settings.get(ctrl.key, ctrl.default)
        except Exception:
            value = ctrl.default
        # is_set 看"键是否存在"，不是"值是否非空"：清空（删键）后值回落到
        # manifest 默认值（可能是 True / 20 这种非空值），用"值非空"判会让
        # secret 的「清空」按钮在清空后仍然显示。
        try:
            is_set = handle.ctx.settings.has(ctrl.key)
        except Exception:
            is_set = value not in (None, "")
        out.append({
            "pid": handle.pid, "plugin": handle.name,
            "key": ctrl.key, "label": ctrl.label, "desc": ctrl.desc,
            "type": ctrl.type, "default": _mask_secret(ctrl.default) if ctrl.type == "secret" else ctrl.default,
            "value": _mask_secret(value) if ctrl.type == "secret" else value,
            "is_set": is_set,
            "min": ctrl.min, "max": ctrl.max,
            "rows": ctrl.rows, "max_len": ctrl.max_len, "options": ctrl.options,
        })
    return jsonify({"controls": out})


@bp.put("/plugins/controls")
@teacher_required
def api_plugin_controls_set():
    """修改插件管控项的取值（写入插件自己的库）。"""
    body = _body()
    pid = str(body.get("pid") or "").strip()
    key = str(body.get("key") or "").strip()
    if not pid or not key:
        return _err("缺少 pid 或 key")
    if not _valid_pid(pid):
        return _bad_pid()
    handle = _plugin_registry().get(pid)
    if handle is None:
        return _err("插件未安装或已停用", 404)
    ctrl = next((c for c in handle.manifest.controls if c.key == key), None)
    if ctrl is None:
        return _err("该插件没有这个管控项", 404)
    value = body.get("value")
    if body.get("clear"):
        # 删键而不是写空串：写空串后 get(key, <manifest default>) 会一直返回空串，
        # manifest 声明的默认值永远回不来（教师以为"恢复默认"，实际是空值）。
        handle.ctx.settings.delete(key)
        shown = _mask_secret(ctrl.default) if ctrl.type == "secret" else ctrl.default
        audit("settings_update", f"plugin:{pid}:{key}=<已清空，回落默认>")
        return _ok(pid=pid, key=key, value=shown, cleared=True, is_set=False)
    if ctrl.type == "bool":
        # 禁止 bool(value)：字符串 "false"/"0" 会被当成 True
        value = as_bool(value)
    elif ctrl.type == "int":
        try:
            value = max(ctrl.min, min(ctrl.max, int(value)))
        except (TypeError, ValueError):
            return _err("取值必须是整数")
    elif ctrl.type == "select":
        value = str(value)
        if value not in {o["value"] for o in ctrl.options}:
            return _err("取值不在可选范围内")
    elif ctrl.type == "secret":
        value = str(value or "")
        if not value:
            return _ok(pid=pid, key=key, value="", unchanged=True)
        value = value[:ctrl.max_len]
    else:  # text / textarea
        value = str(value)[:ctrl.max_len]
    handle.ctx.settings.set(key, value)
    shown = "<已设置>" if ctrl.type == "secret" else value
    audit("settings_update", f"plugin:{pid}:{key}={shown}")
    return _ok(pid=pid, key=key,
               value=_mask_secret(value) if ctrl.type == "secret" else value)


# ======================= AI 服务配置 =======================

@bp.get("/ai/config")
@teacher_required
def api_ai_config_get():
    """读取 AI 配置（**不回显明文 KEY**，只给掩码）。"""
    from .. import ai as ai_mod

    data_dir = current_app.config["DATA_DIR"]
    cfg = ai_mod.get_public_config(data_dir)
    return jsonify(cfg)


@bp.put("/ai/config")
@teacher_required
def api_ai_config_put():
    """保存 AI 配置。KEY 留空表示保持原值不变。"""
    from .. import ai as ai_mod

    body = _body()
    data_dir = current_app.config["DATA_DIR"]
    try:
        cfg = ai_mod.save_config(
            api_base=str(body.get("api_base") or "").strip(),
            api_key=str(body.get("api_key") or ""),
            model=str(body.get("model") or "").strip(),
            timeout=int(body.get("timeout") or 0),
            enabled=as_bool(body.get("enabled")),
            data_dir=data_dir,
            actor=str(body.get("actor") or "teacher"),
        )
    except ValueError as exc:
        return _err(str(exc))
    except RuntimeError as exc:
        return _err(str(exc), 500)
    audit("ai_config_update",
          f"api_base={cfg.get('api_base', '')} enabled={cfg.get('enabled')}"
          f"{'（已更新 KEY）' if str(body.get('api_key') or '').strip() else ''}")
    return _ok(config=cfg)


@bp.delete("/ai/config")
@teacher_required
def api_ai_config_clear():
    """清空 AI 配置并关闭总开关。"""
    from .. import ai as ai_mod

    ai_mod.clear_config(current_app.config["DATA_DIR"])
    audit("ai_config_clear", "已清空 AI 配置")
    return _ok()


@bp.post("/ai/test")
@teacher_required
def api_ai_test():
    """连通性自检：用当前配置发一个极短请求。"""
    from .. import ai as ai_mod

    res = ai_mod.test_connection(current_app.config["DATA_DIR"])
    audit("ai_test", f"ok={res.get('ok')} {res.get('error', '')[:120]}")
    return jsonify(res)


@bp.post("/ai/draft")
@teacher_required
def api_ai_draft():
    """平台侧功能直接用 AI 服务生成公告初稿。"""
    from .. import ai as ai_mod

    body = _body()
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return _err("请填写想通知的内容")
    if len(prompt) > 500:
        return _err("输入过长（最多 500 字）")

    res = ai_mod.chat(
        prompt,
        system=("你是班主任助手。请写一条面向学生的简短通知："
                "口语化、说清时间地点与要求，不超过 120 字，只输出通知正文。"),
        data_dir=current_app.config["DATA_DIR"],
    )
    if not res.get("ok"):
        return _err(res.get("error") or "AI 服务调用失败")
    return _ok(text=res.get("text") or "")
