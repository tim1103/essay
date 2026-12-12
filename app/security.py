"""认证、密码、CSRF、限速、审计。"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from functools import wraps

from flask import abort, current_app, g, jsonify, redirect, request, session, url_for

from .db import execute, query_one
from .utils import now_iso

# ---------------- 密码 ----------------
try:  # pragma: no cover - 生产环境使用 bcrypt
    import bcrypt

    def hash_password(password: str) -> str:
        return bcrypt.hashpw(password.encode("utf-8")[:72], bcrypt.gensalt(rounds=10)).decode()

    def verify_password(password: str, stored: str) -> bool:
        if not stored:
            return False
        try:
            return bcrypt.checkpw(password.encode("utf-8")[:72], stored.encode())
        except ValueError:
            return False

except ImportError:  # pragma: no cover - 无 bcrypt 时降级 PBKDF2
    def hash_password(password: str) -> str:
        salt = secrets.token_bytes(16)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
        return "pbkdf2$" + salt.hex() + "$" + dk.hex()

    def verify_password(password: str, stored: str) -> bool:
        if not stored or not stored.startswith("pbkdf2$"):
            return False
        _, salt_hex, dk_hex = stored.split("$", 2)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 200_000)
        return hmac.compare_digest(dk.hex(), dk_hex)


INITIAL_PASSWORD = "123456"


def password_rule_ok(new_password: str) -> tuple[bool, str]:
    """新密码仅要求非空，且首次改密不得仍为 123456。"""
    if not new_password or not new_password.strip():
        return False, "新密码不能为空"
    if new_password == INITIAL_PASSWORD:
        return False, "新密码不能仍为 123456"
    return True, ""


# ---------------- 会话 ----------------

def start_session(role: str, subject_id: str, epoch: int, must_change_pw: bool):
    session.clear()
    session["role"] = role
    session["sub"] = subject_id
    session["epoch"] = epoch
    session["must_change_pw"] = bool(must_change_pw)
    session["csrf"] = secrets.token_urlsafe(24)


def end_session():
    session.clear()


def current_student():
    if getattr(g, "_student", None) is not None:
        return g._student
    if session.get("role") != "student":
        return None
    row = query_one("SELECT * FROM students WHERE id=?", (session.get("sub"),))
    if row is None:
        session.clear()
        return None
    if not row["is_active"]:
        # 保留会话标记，让上层能区分“未登录”和“已停用”（返回 /disabled 提示页）
        return None
    if row["session_epoch"] != session.get("epoch"):
        session.clear()
        return None
    g._student = row
    return row


def current_teacher():
    if getattr(g, "_teacher", None) is not None:
        return g._teacher
    if session.get("role") != "teacher":
        return None
    row = query_one("SELECT * FROM teacher WHERE id=1")
    if row is None or row["session_epoch"] != session.get("epoch"):
        session.clear()
        return None
    g._teacher = row
    return row


def wants_json() -> bool:
    if request.path.startswith("/api/") or request.path.startswith("/view/") and request.path.endswith(("/start", "/beat", "/stop")):
        return True
    return request.headers.get("X-Requested-With") == "fetch" or "application/json" in (request.headers.get("Accept") or "")


def student_required(view):
    @wraps(view)
    def wrapper(*a, **kw):
        sub = session.get("sub") if session.get("role") == "student" else None
        stu = current_student()
        if stu is None:
            # 会话仍在但账号已被停用 → 明确告知，而不是静默退回登录页
            if sub:
                row = query_one("SELECT is_active FROM students WHERE id=?", (sub,))
                if row is not None and not row["is_active"]:
                    if wants_json():
                        return jsonify({"error": "disabled", "message": "账号已停用，请联系教师"}), 403
                    return redirect(url_for("student.disabled"))
            if wants_json():
                return jsonify({"error": "unauthenticated", "message": "请重新登录"}), 401
            return redirect(url_for("auth.login", next=request.full_path if request.method == "GET" else None))
        if stu["must_change_pw"] and request.endpoint not in (
            "auth.change_password", "auth.logout", "student.disabled",
        ):
            if wants_json():
                return jsonify({"error": "must_change_pw", "message": "请先修改初始密码"}), 403
            return redirect(url_for("auth.change_password"))
        return view(*a, **kw)

    return wrapper


def teacher_required(view):
    @wraps(view)
    def wrapper(*a, **kw):
        teacher = current_teacher()
        if teacher is None:
            if wants_json():
                return jsonify({"error": "unauthenticated", "message": "请重新登录"}), 401
            return redirect(url_for("auth.teacher_login", next=request.full_path))
        if teacher["must_change_pw"] and request.endpoint not in (
            "auth.change_password", "auth.logout", "auth.teacher_login",
        ):
            if wants_json():
                return jsonify({"error": "must_change_pw", "message": "请先修改初始密码"}), 403
            return redirect(url_for("auth.change_password"))
        return view(*a, **kw)

    return wrapper


# ---------------- CSRF ----------------

def csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        session["csrf"] = token
    return token


def csrf_valid() -> bool:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    if request.endpoint == "auth.sso_login":
        return True
    sent = request.headers.get("X-CSRF-Token") or request.form.get("_csrf")
    if not sent:
        payload = request.get_json(silent=True)
        if isinstance(payload, dict):
            sent = payload.get("_csrf")
    expected = session.get("csrf")
    return bool(sent and expected and _safe_digest(str(sent), str(expected)))


def _safe_digest(a: str, b: str) -> bool:
    """恒时比较任意 Unicode 字符串。

    hmac.compare_digest 对非 ASCII str 会抛 TypeError（只接受 ASCII），
    ``X-CSRF-Token: 中文`` 曾让全站写接口 500。先按 UTF-8 编码再比较。
    """
    try:
        return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
    except (TypeError, AttributeError):
        return False


# ---------------- 登录限速（账号 + IP） ----------------
# 注意：_fails 是进程内字典，只在单进程（默认 start.sh / 单 worker）部署下生效。
# 若改成多 worker / 多实例，限速会按进程各自计数（并非失效，只是阈值被放大 N 倍）；
# 需要严格限速时应改为 SQLite 表或 Redis 共享存储。
_fails: dict[str, list] = {}
_fail_lock = threading.Lock()


def _fail_key(kind: str, ident: str) -> str:
    return f"{kind}:{ident}:{request.remote_addr}"


def login_blocked(kind: str, ident: str) -> int:
    key = _fail_key(kind, ident)
    with _fail_lock:
        rec = _fails.get(key)
        if not rec:
            return 0
        if rec[1] > time.time():
            return int(rec[1] - time.time()) + 1
        return 0


def login_failed(kind: str, ident: str):
    key = _fail_key(kind, ident)
    limit = current_app.config.get("LOGIN_MAX_FAIL", 5)
    lock_s = current_app.config.get("LOGIN_LOCK_SECONDS", 60)
    with _fail_lock:
        rec = _fails.setdefault(key, [0, 0.0])
        rec[0] += 1
        if rec[0] >= limit:
            rec[0] = 0
            rec[1] = time.time() + lock_s


def login_succeeded(kind: str, ident: str):
    with _fail_lock:
        _fails.pop(_fail_key(kind, ident), None)


# ---------------- 审计 ----------------

def audit(action: str, detail: str = "", actor: str | None = None):
    try:
        if actor:
            who = actor
        elif session.get("role") == "teacher":
            # 教师账号只有一个，session 里存的是 id「1」，直接落库会在审计里显示成操作者「1」
            row = query_one("SELECT username FROM teacher WHERE id=1")
            who = (row["username"] if row else "") or "admin"
        else:
            who = session.get("sub") or "system"
        execute(
            "INSERT INTO audit_logs (ts, actor, action, detail, ip) VALUES (?,?,?,?,?)",
            (now_iso(), who, action, detail[:2000], request.remote_addr),
        )
    except Exception:
        pass


def abort_json(code: int, message: str, reason: str | None = None):
    payload = {"error": reason or "error", "message": message}
    if reason:
        payload["reason"] = reason
    return jsonify(payload), code
