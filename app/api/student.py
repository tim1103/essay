"""学生端页面：首页（我的报告/班级资料/收藏/成绩/消息）、预览页、成绩详情。"""
from __future__ import annotations

from flask import Blueprint, redirect, render_template, request, url_for

from ..db import query, query_one
from ..folders import build_tree, path_of
from ..messages import build_message_center, unread_counts
from ..security import current_student, student_required
from ..settings_resolver import effective_settings
from ..visibility import (collect_student_grades, collect_student_items, grade_scope_matches)
from ..utils import now_iso

bp = Blueprint("student", __name__)

TABS = [
    ("overview", "总览"),
    ("mine", "我的报告"),
    ("class", "班级与年级资料"),
    ("grades", "成绩"),
    ("fav", "收藏"),
    ("messages", "消息"),
]


def _plugin_student_views() -> list[dict]:
    """收集插件声明的学生端入口。

    visible_control：视图可见性由插件自己的哪个管控项决定（值为假则入口隐藏），
    管控开关存在插件自己的库里，主站只读值。
    """
    from ..plugins import get_registry

    try:
        registry = get_registry()
    except Exception:
        return []
    out = []
    for handle, view in registry.student_views():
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
            "tab": f"plug_{handle.pid}_{view.key}",
            "title": view.title,
            "path": view.path,
            "mode": view.mode,
        })
    return out


@bp.get("/")
@student_required
def home():
    stu = current_student()
    eff = effective_settings(stu)
    tab = request.args.get("tab") or "overview"
    # 插件入口（inline 模式在主站内渲染；page 模式是独立整页，不走这个 tab 体系）
    plugin_views = _plugin_student_views()
    plugin_tabs = {v["tab"]: v for v in plugin_views if v["mode"] == "inline"}
    # 入口失效（插件被停用 / 管控开关关掉 / 插件已卸载）时不能静默回落到「总览」：
    # 学生从书签或消息链接点进来，只看到页面换了，不知道发生了什么。
    tab_notice = ""
    if tab not in ({t[0] for t in TABS} | {"all"} | set(plugin_tabs)):
        if tab.startswith("plug_"):
            tab_notice = "该功能入口已关闭或不可用，已为你显示「总览」。"
        tab = "overview"
    if tab == "grades" and not eff.get("grades_show", True):
        tab_notice = "成绩功能已关闭，已为你显示「总览」。"
        tab = "overview"
    if tab == "fav" and not eff.get("favorites_show", True):
        tab_notice = "收藏功能已关闭，已为你显示「总览」。"
        tab = "overview"

    q = (request.args.get("q") or "").strip()
    sort = "asc" if request.args.get("sort") == "asc" else "desc"
    unread_only = request.args.get("unread") == "1"
    folder_id = request.args.get("folder")
    folder_id = int(folder_id) if folder_id and folder_id.isdigit() else None
    if not eff.get("folders_show", True):
        folder_id = None

    # 一次性取全量条目（未读计数与列表共用，避免重复查询）
    all_items = collect_student_items(stu, eff)
    list_enabled = bool(eff.get("file_list_show", True))
    items = all_items if list_enabled else []

    grades = []
    if eff.get("grades_show", True):
        grades = collect_student_grades(stu, eff)

    # 未读消息总数 = 新文件 + 新成绩 + 插件推送（消息中心的三类来源）
    # 注意：文件未读即使列表关闭也照算，与原 unread_count 口径一致
    msg_counts = unread_counts(stu, eff, items=all_items, grades=grades)
    total_unread = msg_counts["total"]

    # 分类
    if tab == "mine":
        items = [it for it in items if it["is_my_report"]]
    elif tab == "class":
        items = [it for it in items if not it["is_my_report"]]
    elif tab == "fav":
        items = [it for it in items if it["favorited"]]
    # tab == 'all'：不筛选（未读入口用）

    # 「只看未读」对所有页签生效：模板的 chip 在任何 tab 都可能显示，
    # 只在 all/grades 生效会让 chip 与实际列表不符。
    if unread_only:
        items = [it for it in items if it["unread"]]
        grades = [g for g in grades if g["unread"]]

    if tab == "grades":
        # 成绩 tab 不套用文件搜索词：从文件页带过来的 q 会把成绩列表过滤成空
        items = []
        grades.sort(key=lambda g: g["sent_at"] or "", reverse=(sort == "desc"))
    elif tab == "all":
        if q:
            items = [it for it in items if q.lower() in (it["title"] or "").lower()]
            grades = [g for g in grades if q.lower() in g["title"].lower()]
        items.sort(key=lambda it: (it["sent_at"] or ""), reverse=(sort == "desc"))
        grades.sort(key=lambda g: g["sent_at"] or "", reverse=(sort == "desc"))
    else:
        if q:
            items = [it for it in items if q.lower() in (it["title"] or "").lower()]
        items.sort(key=lambda it: (it["sent_at"] or ""), reverse=(sort == "desc"))
        if tab == "overview":
            # 总览：成绩与文件按同一时间方向排序
            grades.sort(key=lambda g: g["sent_at"] or "", reverse=(sort == "desc"))

    # 文件夹树（仅文件类 tab）
    tree, crumbs, subfolders = [], [], []
    items_total = len(items)
    # “去看看”（只看未读）是跨文件夹的全量入口，不能再按根目录过滤，
    # 否则子文件夹里的未读文件会被这里过滤掉，与红点数字不一致。
    if eff.get("folders_show", True) and tab in ("overview", "mine", "class", "all") and not unread_only:
        counts: dict = {}

        def walk(nodes):
            total = 0
            for n in nodes:
                c = sum(1 for it in items if it["folder_id"] == n["id"])
                sub = walk(n["children"])
                n["count"] = c + sub
                counts[n["id"]] = n["count"]
                total += n["count"]
            return total

        tree = build_tree()
        walk(tree)
        crumbs = path_of(folder_id)
        if folder_id:
            def find(nodes, fid):
                for n in nodes:
                    if n["id"] == fid:
                        return n
                    got = find(n["children"], fid)
                    if got:
                        return got
                return None

            node = find(tree, folder_id)
            if node is None:
                # 失效链接（文件夹已删除）不能静默显示空列表：回落根目录并说明原因
                folder_id = None
                subfolders = tree
                items = [it for it in items if not it["folder_id"]]
                tab_notice = "该文件夹不存在或已被删除，已为你显示全部文件。"
            else:
                subfolders = node["children"]
                items = [it for it in items if it["folder_id"] == folder_id]
        else:
            subfolders = tree
            items = [it for it in items if not it["folder_id"]]

    announcement = None
    if eff.get("announcement_show", True):
        row = query_one("SELECT * FROM announcement WHERE id=1")
        if row and row["enabled"] and row["content"].strip():
            announcement = row["content"].strip()

    # 顶部 tab 徽标：我的报告数量、收藏数量
    tab_counts = {
        "mine": sum(1 for it in all_items if it["is_my_report"]),
        "fav": sum(1 for it in all_items if it["favorited"]),
        "messages": msg_counts["total"],
    }

    # 消息中心：三类消息（新文件 / 新成绩 / 插件推送）聚成一页
    msg_center = None
    if tab == "messages":
        msg_center = build_message_center(stu, eff, items=all_items, grades=grades)
        items, grades = [], []

    # 插件视图：服务端取回 HTML 片段后内联到主页面（不使用 iframe）
    current_plugin = None
    pv = plugin_tabs.get(tab)
    if pv is not None:
        from ..plugins.fragments import render_view

        res = render_view(pv["pid"], pv["path"])
        current_plugin = {
            "pid": pv["pid"], "title": pv["title"],
            "html": res["html"], "ok": res["ok"], "status": res["status"],
        }
        items, grades = [], []

    return render_template(
        "student/home.html",
        tab=tab, tabs=TABS, items=items, grades=grades, total_unread=total_unread,
        msg_counts=msg_counts, msg_center=msg_center,
        ann=announcement, eff=eff, tree=tree, crumbs=crumbs, subfolders=subfolders,
        folder_id=folder_id, q=q, sort=sort, unread_only=unread_only,
        list_enabled=list_enabled, items_total=items_total, tab_counts=tab_counts,
        unread_show=eff.get("unread_show", True), favorites_show=eff.get("favorites_show", True),
        grades_show=eff.get("grades_show", True),
        plugin_views=plugin_views, current_plugin=current_plugin,
        tab_notice=tab_notice,
    )


@bp.get("/view/<file_id>")
@student_required
def view(file_id: str):
    from ..visibility import get_file_for_student

    stu = current_student()
    eff = effective_settings(stu)
    row, item, reason = get_file_for_student(file_id, stu)
    if row is None:
        # 失效/已撤回的预览链接不能静默跳回首页：明确告知原因
        from ..visibility import REASON_TEXT

        return render_template(
            "student/blocked.html", title="内容已失效",
            message=REASON_TEXT.get("not_found"), item=None,
        )
    if reason:
        from ..visibility import REASON_TEXT

        return render_template(
            "student/blocked.html", title="暂不可查看",
            message=REASON_TEXT.get(reason, "该内容暂不可查看"),
            item=item,
        )

    viewer = {
        "id": row["id"],
        "back_url": url_for("student.home", tab=request.args.get("from") or
                            ("mine" if row["scope_type"] == "single" else "overview")),
        "title": row["title"],
        "fmt_key": row["fmt_key"],
        "kind": row["kind"],
        "preview_status": row["preview_status"],
        "note_body": row["note_body"] or "",
        "ext": row["ext"],
        "sent_at": row["sent_at"],
        "stream_base": url_for("files_api.stream", file_id=row["id"]),
    }
    return render_template("student/view.html", v=viewer, eff=eff)


@bp.get("/grades")
@student_required
def grades():
    return redirect(url_for("student.home", tab="grades"))


@bp.get("/grades/<int:gid>")
@student_required
def grade_detail(gid: int):
    stu = current_student()
    eff = effective_settings(stu)
    if not eff.get("grades_show", True):
        return render_template("student/blocked.html", title="成绩暂不可查看", message="成绩功能已关闭", item=None)

    g = query_one("SELECT * FROM grades WHERE id=?", (gid,))
    if g is None or g["status"] != "published":
        return redirect(url_for("student.home", tab="grades"))
    if not grade_scope_matches(stu, g):
        return render_template("student/blocked.html", title="暂不可查看", message="你不在该成绩的发布范围内", item=None)
    row = query_one("SELECT * FROM grade_rows WHERE grade_id=? AND student_id=?", (gid, stu["id"]))
    if row is None:
        return render_template("student/blocked.html", title="暂无成绩", message="本次成绩没有你的记录", item=None)

    import json

    from ..stats import open_grade

    open_grade(gid, stu)  # 以本人行成功渲染为准：只记打开，不计时长

    header = json.loads(g["header_json"] or "[]")
    cells = json.loads(row["row_json"] or "[]")
    # 卡片式：身份列（学号/姓名/班级等）单独展示，其余列按「科目 + 分数」生成卡片。
    identity_keys = {"学号", "姓名", "班级", "考号", "座位号", "编号", "序号", "学生", "名字", "班", "性别"}
    # 只对真·身份列用前缀匹配；「班级」不能用前缀，否则「班级排名」会被误当身份列隐藏
    identity_prefixes = ("学号", "姓名", "考号", "座位号", "编号", "序号")
    identity, cards = [], []
    for h, c in zip(header, cells):
        name = str(h).strip()
        is_identity = name in identity_keys or any(name.startswith(k) for k in identity_prefixes)
        (identity if is_identity else cards).append((name or "—", c))
    return render_template(
        "student/grade_detail.html", g=g, header=header, cells=cells,
        identity=identity, cards=cards, opened_at=now_iso()
    )


@bp.get("/disabled")
def disabled():
    return render_template("student/blocked.html", title="账号已停用", message="你的账号已被教师停用，请联系教师。", item=None)
