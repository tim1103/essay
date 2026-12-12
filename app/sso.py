"""外部跳转登录（§11.2）：HMAC-SHA256 签名、5 分钟时效、nonce 一次性。"""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
import time
from urllib.parse import urlencode

from .db import execute, query_one, tx
from .utils import now_iso

MAX_SKEW_SECONDS = 300

ERROR_TEXT = {
    "SSO_DISABLED": ("外部登录已停用", "教师已在功能管控中关闭外部跳转登录。"),
    "EXPIRED": ("登录链接已过期", "链接有效期 5 分钟，请从教学平台重新点击进入。"),
    "REPLAY": ("登录链接已使用", "同一链接只能使用一次，请重新点击进入。"),
    "BAD_SIGN": ("登录校验失败", "签名不正确，请联系管理员检查共享密钥。"),
    "UNKNOWN_SID": ("学号不在名单", "请联系教师将你的学号添加到名单。"),
    "DISABLED": ("账号已停用", "请联系教师恢复账号。"),
    "BAD_PARAM": ("登录参数不完整", "请联系教师检查跳转链接格式。"),
}


def canonical_strings(sid: str, name: str, ts: str, nonce: str) -> list[str]:
    """规格书模板顺序 + 字典序，两种均可通过（兼容不同实现方）。"""
    template = f"sid={sid}&name={name}&ts={ts}&nonce={nonce}"
    pairs = sorted([("sid", sid), ("name", name), ("ts", ts), ("nonce", nonce)])
    ordered = "&".join(f"{k}={v}" for k, v in pairs)
    return [template] if ordered == template else [template, ordered]


def compute_sign(secret: str, sid: str, name: str, ts: str, nonce: str, order: int = 0) -> str:
    msg = canonical_strings(sid, name, ts, nonce)[order]
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_sign(secret: str, sid: str, name: str, ts: str, nonce: str, sign: str) -> bool:
    for msg in canonical_strings(sid, name, ts, nonce):
        expected = hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
        try:
            if hmac.compare_digest(expected, (sign or "").lower()):
                return True
        except TypeError:
            # 非 ASCII 的 sign 无法参与 compare_digest，按签名错误处理而不是 500
            return False
    return False


def log(sid: str, name: str, reason: str, detail: str, ip: str, ok: bool):
    execute(
        "INSERT INTO sso_logs (ts, sid, name, reason, detail, ip) VALUES (?,?,?,?,?,?)",
        (now_iso(), sid or "", name or "", reason, detail[:500], ip or ""),
    )


def handle_sso(db, cfg, params: dict, ip: str, enabled: bool):
    """返回 {'ok':bool,'code':str,'student':row,'message':str}"""
    sid = (params.get("sid") or "").strip()
    name = (params.get("name") or "").strip()
    ts = (params.get("ts") or "").strip()
    nonce = (params.get("nonce") or "").strip()
    sign = (params.get("sign") or "").strip()

    if not enabled:
        log(sid, name, "SSO_DISABLED", "功能开关关闭", ip, False)
        return {"ok": False, "code": "SSO_DISABLED"}

    if not (sid and name and ts and nonce and sign):
        log(sid, name, "BAD_PARAM", urlencode(params)[:300], ip, False)
        return {"ok": False, "code": "BAD_PARAM"}

    try:
        ts_int = int(float(ts))
    except (ValueError, TypeError, OverflowError):
        # 非数字 / "inf" / NaN 都可能来自构造请求：格式非法一律按参数错误返回
        log(sid, name, "BAD_PARAM", f"ts={ts}", ip, False)
        return {"ok": False, "code": "BAD_PARAM"}

    if abs(time.time() - ts_int) > MAX_SKEW_SECONDS:
        log(sid, name, "EXPIRED", f"ts={ts_int} now={int(time.time())}", ip, False)
        return {"ok": False, "code": "EXPIRED"}

    if not verify_sign(cfg["SSO_SECRET"], sid, name, ts, nonce, sign):
        log(sid, name, "BAD_SIGN", f"sign={sign[:16]}…", ip, False)
        return {"ok": False, "code": "BAD_SIGN"}

    try:
        with tx(db):
            db.execute("INSERT INTO sso_nonces (nonce, used_at) VALUES (?,?)", (nonce, now_iso()))
    except sqlite3.IntegrityError:
        log(sid, name, "REPLAY", f"nonce={nonce[:12]}…", ip, False)
        return {"ok": False, "code": "REPLAY"}

    student = query_one("SELECT * FROM students WHERE id=?", (sid,), db)
    if student is None:
        log(sid, name, "UNKNOWN_SID", "学号不在名单", ip, False)
        return {"ok": False, "code": "UNKNOWN_SID"}
    if not student["is_active"]:
        log(sid, name, "DISABLED", "账号已停用", ip, False)
        return {"ok": False, "code": "DISABLED"}

    detail = "登录成功"
    if name and student["name"].strip() != name:
        detail = f"姓名不一致（链接姓名={name}，名单={student['name']}），以学号为准放行"
    log(sid, name, "OK", detail, ip, True)
    return {"ok": True, "code": "OK", "student": student, "note": detail}
