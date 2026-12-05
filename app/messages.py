"""平台消息中心（宿主消息总线）。

消息分三类：

1. **plugin** —— 插件通过 ``ctx.notify.push()`` 投递的提示消息。
   逐条落库（一人一行），带已读时间。
2. **file** —— 学生尚未打开的新文件。
3. **grade** —— 学生尚未查看的新成绩。

设计取舍：

* 插件的**业务数据**仍然只在插件自己的库里；主库存的只是「投递记录」，
  与审计日志同类 —— 消息中心要跨插件统一聚合、统计未读，必须由宿主托管。
* 插件消息按学号落行，收件人一眼可见，未读统计与逐条已读都是简单 SQL，
  不需要额外的「收件范围表」。
* 文件/成绩未读**不落库**：它们的已读事实由 file_views / grade_views 决定，
  派生计算才不会和真实打开记录打架。
"""
from __future__ import annotations

import re

from .db import get_db
from .utils import new_id, now_iso

# 消息级别
LEVELS = ("info", "warn", "urgent")

# 站内跳转地址白名单：必须是以 / 开头的相对路径
_BAD_LINK_RE = re.compile(r"[\x00-\x1f\x7f]")


def normalize_link(link: str | None) -> str:
    """校验站内跳转地址。

    只放行「以单个 / 开头的相对路径」：拒绝 //host（协议相对外链）、
    拒绝含控制字符的串、拒绝绝对 URL —— 避免插件把学生引到站外或搞出
    开放重定向。

    另外拒绝**路径段**里的 ``..``：浏览器会把 ``/plug/x/../../teacher/files``
    规范化成 ``/teacher/files``，调用方的前缀白名单（``startswith('/plug/x/')``）
    就被绕过了 —— 手册承诺的"防把学生带去教师端页面"会失效。
    只查 path 部分：``?a=..`` 这类 query 里的点号是合法的。
    """
    s = str(link or "").strip()
    if not s:
        return ""
    if not s.startswith("/") or s.startswith("//"):
        return ""
    # 浏览器把 "\/" 规范成 "//"，`/\evil.com` 会变成协议相对外链 —— 一并拒绝
    if "\\" in s:
        return ""
    if _BAD_LINK_RE.search(s):
        return ""
    path = s.split("?", 1)[0].split("#", 1)[0]
    if any(seg == ".." for seg in path.split("/")):
        return ""
    return s[:500]


def _conn(conn=None):
    return conn if conn is not None else get_db()


# ---------------- 投递 ----------------

def push_notice(*, source: str, source_id: str = "", source_name: str = "",
                title: str, body: str = "", link: str = "", level: str = "info",
                student_ids=(), conn=None) -> str | None:
    """投递一条消息给若干学生，返回批次号（没有收件人时返回 None）。"""
    ids = [str(s).strip() for s in (student_ids or ()) if str(s).strip()]
    if not ids:
        return None
    # 去重但保持顺序
    seen, targets = set(), []
    for sid in ids:
        if sid in seen:
            continue
        seen.add(sid)
        targets.append(sid)

    level = level if level in LEVELS else "info"
    link = normalize_link(link)
    push_id = new_id()[:12]
    ts = now_iso()
    rows = [
        (push_id, sid, source, source_id, source_name, str(title)[:200],
         str(body or "")[:2000], link, level, ts)
        for sid in targets
    ]
    _conn(conn).executemany(
        "INSERT INTO messages (push_id, student_id, source, source_id, source_name,"
        " title, body, link, level, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    return push_id


# ---------------- 读取 / 已读 ----------------

def plugin_messages(student_id: str, limit: int = 100, conn=None,
                    source_id: str | None = None) -> list[dict]:
    """该生收到的插件消息（新的在前）。

    ``source_id`` 用于只看**某个插件**推的消息；不传则返回全部插件的消息。
    """
    if source_id:
        rows = _conn(conn).execute(
            "SELECT * FROM messages WHERE student_id=? AND source='plugin' AND source_id=?"
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            (student_id, str(source_id), int(limit)),
        ).fetchall()
    else:
        rows = _conn(conn).execute(
            "SELECT * FROM messages WHERE student_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (student_id, int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


def plugin_unread_count(student_id: str, conn=None, source_id: str | None = None) -> int:
    """该生的未读消息数；给 ``source_id`` 时只统计该插件推的消息。

    早期实现不区分来源（统计全平台），而 ``ctx.notify.list_for`` 却按本插件过滤，
    同一个 SDK 对象两个口径 —— 插件显示"3 条未读"点进去只有 1 条。
    """
    if source_id:
        row = _conn(conn).execute(
            "SELECT COUNT(*) AS c FROM messages WHERE student_id=? AND source='plugin'"
            " AND source_id=? AND read_at IS NULL",
            (student_id, str(source_id)),
        ).fetchone()
    else:
        row = _conn(conn).execute(
            "SELECT COUNT(*) AS c FROM messages WHERE student_id=? AND read_at IS NULL",
            (student_id,),
        ).fetchone()
    return int(row["c"]) if row else 0


def mark_read(student_id: str, message_id: int, conn=None) -> bool:
    """把一条消息标记为已读（只能标记自己的）。"""
    cur = _conn(conn).execute(
        "UPDATE messages SET read_at=? WHERE id=? AND student_id=? AND read_at IS NULL",
        (now_iso(), int(message_id), student_id),
    )
    return bool(cur.rowcount)


def mark_all_read(student_id: str, items=None, grades=None, conn=None) -> dict:
    """一键已读：把三类未读消息全部标记为已读。

    * plugin —— 直接更新 ``messages.read_at``（存储型未读）
    * file / grade —— 写入 ``item_reads``（确认型未读），**不动** file_views /
      grade_views，避免污染"打开次数 / 停留时长"等统计口径。

    返回 ``{"plugin": n, "file": n, "grade": n, "total": n}``。
    """
    from .settings_resolver import effective_settings
    from .visibility import collect_student_grades, collect_student_items

    c = _conn(conn)
    stamp = now_iso()
    cur = c.execute(
        "UPDATE messages SET read_at=? WHERE student_id=? AND read_at IS NULL",
        (stamp, student_id),
    )
    plugin_n = int(cur.rowcount or 0)

    file_n = grade_n = 0
    if items is None or grades is None:
        eff = effective_settings(_student_row(student_id))
        if items is None:
            items = collect_student_items(_student_row(student_id), eff)
        if grades is None:
            grades = collect_student_grades(_student_row(student_id), eff)

    for it in items:
        if not it.get("unread"):
            continue
        c.execute(
            "INSERT OR IGNORE INTO item_reads (student_id, kind, item_id, read_at)"
            " VALUES (?, 'file', ?, ?)", (student_id, it["id"], stamp))
        file_n += 1
    for g in grades:
        if not g.get("unread"):
            continue
        c.execute(
            "INSERT OR IGNORE INTO item_reads (student_id, kind, item_id, read_at)"
            " VALUES (?, 'grade', ?, ?)", (student_id, str(g["id"]), stamp))
        grade_n += 1
    return {"plugin": plugin_n, "file": file_n, "grade": grade_n,
            "total": plugin_n + file_n + grade_n}


def _student_row(student_id: str) -> dict:
    """按学号取学生行（供需要 student 结构的下游函数使用）。"""
    from .db import query
    row = query("SELECT * FROM students WHERE id=?", (student_id,))
    if not row:
        raise ValueError("学生不存在")
    return dict(row[0])


# ---------------- 聚合视图（消息中心） ----------------

def unread_counts(student, eff: dict | None = None, items=None, grades=None) -> dict:
    """三类消息的未读条数 + 合计。

    file / grade 是**派生**未读（从未成功打开过），plugin 是投递记录里的未读。
    ``items`` / ``grades`` 可传入已算好的列表，避免重复查询。
    """
    from .settings_resolver import effective_settings
    from .visibility import collect_student_grades, collect_student_items

    eff = eff if eff is not None else effective_settings(student)
    if items is None:
        items = collect_student_items(student, eff)
    file_n = sum(1 for it in items if it["unread"])
    grade_n = 0
    if eff.get("grades_show", True):
        if grades is None:
            grades = collect_student_grades(student, eff)
        grade_n = sum(1 for g in grades if g["unread"])
    plugin_n = plugin_unread_count(student["id"])
    return {
        "file": file_n,
        "grade": grade_n,
        "plugin": plugin_n,
        "total": file_n + grade_n + plugin_n,
    }


def build_message_center(student, eff: dict | None = None, limit: int = 100,
                         items=None, grades=None) -> dict:
    """消息中心的完整数据：分区列表 + 各类未读数。"""
    from .settings_resolver import effective_settings
    from .visibility import collect_student_grades, collect_student_items

    eff = eff if eff is not None else effective_settings(student)
    sid = student["id"]

    if items is None:
        items = collect_student_items(student, eff)
    file_unread = [it for it in items if it["unread"]]
    file_unread.sort(key=lambda it: (it["sent_at"] or ""), reverse=True)

    grades_unread = []
    if eff.get("grades_show", True):
        if grades is None:
            grades = collect_student_grades(student, eff)
        grades_unread = [g for g in grades if g["unread"]]
        grades_unread.sort(key=lambda g: (g["sent_at"] or ""), reverse=True)

    plugs = plugin_messages(student_id=sid, limit=limit)
    plug_unread = [p for p in plugs if not p["read_at"]]

    sections = [
        {
            "key": "plugin",
            "label": "插件消息",
            "icon": "bell",
            "count": len(plug_unread),
            "entries": [
                {
                    "id": p["id"],
                    "title": p["title"],
                    "body": p["body"],
                    "link": p["link"],
                    "level": p["level"],
                    "source": p["source_name"] or p["source_id"] or "插件",
                    "time": p["created_at"],
                    "unread": not p["read_at"],
                }
                for p in plugs
            ],
        },
        {
            "key": "file",
            "label": "新文件",
            "icon": "doc",
            "count": len(file_unread),
            "entries": [
                {
                    "id": it["id"],
                    "title": it["title"],
                    "body": ("我的报告" if it["is_my_report"] else "班级资料"),
                    "fmt_key": it["fmt_key"],
                    "time": it["sent_at"],
                    "unread": True,
                }
                for it in file_unread
            ],
        },
        {
            "key": "grade",
            "label": "新成绩",
            "icon": "chart",
            "count": len(grades_unread),
            "entries": [
                {
                    "id": g["id"],
                    "title": g["title"],
                    "body": "成绩单",
                    "time": g["sent_at"],
                    "unread": True,
                }
                for g in grades_unread
            ],
        },
    ]
    return {
        "sections": sections,
        "counts": {
            "file": len(file_unread),
            "grade": len(grades_unread),
            "plugin": len(plug_unread),
            "total": len(file_unread) + len(grades_unread) + len(plug_unread),
        },
    }


def recent_pushes(limit: int = 50, conn=None) -> list[dict]:
    """教师端用：最近的插件推送记录（按批次聚合）。"""
    rows = _conn(conn).execute(
        "SELECT push_id, source, source_id, source_name, title, body, link, level,"
        " MIN(created_at) AS created_at, COUNT(*) AS recipients,"
        " SUM(CASE WHEN read_at IS NULL THEN 1 ELSE 0 END) AS unread"
        " FROM messages GROUP BY push_id ORDER BY created_at DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in rows]
