"""认证：学生登录、教师登录、改密、退出、SSO 入口。"""
from __future__ import annotations

from flask import (Blueprint, current_app, flash, redirect, render_template, request,
                   session, url_for)

from ..db import get_db, query_one, tx
from ..security import (INITIAL_PASSWORD, audit, current_student, current_teacher,
                        end_session, hash_password, login_blocked, login_failed,
                        login_succeeded, password_rule_ok, start_session, verify_password)
from ..sso import ERROR_TEXT, handle_sso
from ..utils import now_iso

bp = Blueprint("auth", __name__)


def _next_url(default: str) -> str:
    """登录后的站内跳转目标：只接受单个 / 开头的相对路径。"""
    nxt = (request.args.get("next") or request.form.get("next") or "").strip()
    if nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt:
        return nxt
    return default


@bp.get("/login")
def login():
    if current_student():
        return redirect(url_for("student.home"))
    return render_template("student/login.html")


@bp.post("/login")
def login_post():
    sid = (request.form.get("sid") or "").strip()
    password = request.form.get("password") or ""
    if login_blocked("student", sid):
        return render_template("student/login.html", error=f"尝试次数过多，请 {login_blocked('student', sid)} 秒后再试", sid=sid)
    student = query_one("SELECT * FROM students WHERE id=?", (sid,))
    if student is None or not verify_password(password, student["password_hash"]):
        login_failed("student", sid)
        return render_template("student/login.html", error="学号或密码不正确", sid=sid)
    if not student["is_active"]:
        return render_template("student/login.html", error="账号已停用，请联系教师", sid=sid)
    login_succeeded("student", sid)
    start_session("student", student["id"], student["session_epoch"], bool(student["must_change_pw"]))
    session.permanent = True
    if student["must_change_pw"]:
        return redirect(url_for("auth.change_password"))
    return redirect(_next_url(url_for("student.home")))


@bp.get("/teacher/login")
def teacher_login():
    if current_teacher():
        return redirect(url_for("teacher.dashboard"))
    return render_template("teacher/login.html")


@bp.post("/teacher/login")
def teacher_login_post():
    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    if login_blocked("teacher", username):
        return render_template("teacher/login.html", error=f"尝试次数过多，请 {login_blocked('teacher', username)} 秒后再试", username=username)
    row = query_one("SELECT * FROM teacher WHERE username=?", (username,))
    if row is None or not verify_password(password, row["password_hash"]):
        login_failed("teacher", username)
        return render_template("teacher/login.html", error="账号或密码不正确", username=username)
    login_succeeded("teacher", username)
    start_session("teacher", "1", row["session_epoch"], bool(row["must_change_pw"]))
    session.permanent = True
    audit("teacher_login", f"教师 {username} 登录")
    if row["must_change_pw"]:
        return redirect(url_for("auth.change_password"))
    return redirect(_next_url(url_for("teacher.dashboard")))


@bp.get("/change-password")
def change_password():
    role = session.get("role")
    if role == "student" and not current_student():
        return redirect(url_for("auth.login"))
    if role == "teacher" and not current_teacher():
        return redirect(url_for("auth.teacher_login"))
    if role not in ("student", "teacher"):
        return redirect(url_for("auth.login"))
    must = bool(session.get("must_change_pw"))
    return render_template("change_password.html", must=must, role=role)


@bp.post("/change-password")
def change_password_post():
    role = session.get("role")
    student = current_student() if role == "student" else None
    teacher = current_teacher() if role == "teacher" else None
    if not student and not teacher:
        return redirect(url_for("auth.login"))

    cur_pw = request.form.get("current_password") or ""
    new_pw = request.form.get("new_password") or ""
    confirm = request.form.get("confirm_password") or ""
    must = bool(session.get("must_change_pw"))

    # 改密必须验证当前密码（含首登：初始密码 123456）。
    # 会话被劫持时攻击者不能直接改密锁死真用户。
    stored = student["password_hash"] if student else teacher["password_hash"]
    if not verify_password(cur_pw, stored):
        return render_template("change_password.html", must=must, role=role, error="当前密码不正确")

    if new_pw != confirm:
        return render_template("change_password.html", must=must, role=role, error="两次输入的新密码不一致")
    if must or new_pw == INITIAL_PASSWORD:
        ok, msg = password_rule_ok(new_pw)
        if not ok:
            return render_template("change_password.html", must=must, role=role, error=msg)
    elif not new_pw.strip():
        return render_template("change_password.html", must=must, role=role, error="新密码不能为空")

    if verify_password(new_pw, stored):
        return render_template("change_password.html", must=must, role=role, error="新密码不能与当前密码相同")

    with tx() as db:
        if student:
            db.execute(
                "UPDATE students SET password_hash=?, must_change_pw=0, session_epoch=session_epoch+1 WHERE id=?",
                (hash_password(new_pw), student["id"]),
            )
            epoch = db.execute("SELECT session_epoch FROM students WHERE id=?", (student["id"],)).fetchone()[0]
            db.execute(
                "INSERT INTO audit_logs (ts, actor, action, detail, ip) VALUES (?,?,?,?,?)",
                (now_iso(), student["id"], "student_change_password", "学生修改密码", request.remote_addr),
            )
        else:
            db.execute(
                "UPDATE teacher SET password_hash=?, must_change_pw=0, session_epoch=session_epoch+1 WHERE id=1",
                (hash_password(new_pw),),
            )
            epoch = db.execute("SELECT session_epoch FROM teacher WHERE id=1").fetchone()[0]
            uname = db.execute("SELECT username FROM teacher WHERE id=1").fetchone()[0] or "admin"
            db.execute(
                "INSERT INTO audit_logs (ts, actor, action, detail, ip) VALUES (?,?,?,?,?)",
                (now_iso(), uname, "teacher_change_password", "教师修改密码", request.remote_addr),
            )
    # 改密后当前会话继续有效（epoch 已更新）
    session["epoch"] = epoch
    session["must_change_pw"] = False
    return redirect(url_for("student.home") if student else url_for("teacher.dashboard"))


@bp.post("/logout")
def logout():
    role = session.get("role")
    if role == "teacher":
        audit("teacher_logout", "教师退出登录")
    end_session()
    return redirect(url_for("auth.teacher_login") if role == "teacher" else url_for("auth.login"))


@bp.get("/sso/login")
def sso_login():
    db = get_db()
    # sso_enabled 为全局开关（学生级覆盖不影响入口可用性）
    row = query_one("SELECT value FROM settings WHERE scope_type='global' AND scope_id='' AND key='sso_enabled'")
    enabled = True if row is None else (row["value"] == "true")
    result = handle_sso(db, current_app.config, request.args.to_dict(flat=True), request.remote_addr or "", enabled)
    if not result["ok"]:
        title, hint = ERROR_TEXT.get(result["code"], ("登录失败", "请稍后重试。"))
        return render_template("sso_error.html", code=result["code"], title=title, hint=hint), 403

    student = result["student"]
    start_session("student", student["id"], student["session_epoch"], bool(student["must_change_pw"]))
    session.permanent = True
    if student["must_change_pw"]:
        return redirect(url_for("auth.change_password"))
    return redirect(url_for("student.home"))
