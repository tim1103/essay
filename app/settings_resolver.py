"""功能管控解析：只保留全局设置（对所有学生统一生效）。"""
from __future__ import annotations

import json
from collections import OrderedDict

from .db import execute, query
from .utils import FMT_SWITCH_KEYS

# key -> 默认值（§9.1）
DEFAULTS = OrderedDict([
    ("sso_enabled", True),
    ("announcement_show", True),
    ("unread_show", True),
    ("file_list_show", True),
    ("search_show", True),
    ("sort_show", True),
    ("folders_show", True),
    ("favorites_show", True),
    ("grades_show", True),
    ("preview_master", True),
] + [(k, True) for k in FMT_SWITCH_KEYS] + [
    ("view_window_days", 0),
])

# 教师端展示用元数据
KEY_META = OrderedDict()
for _k, _label, _desc in [
    ("announcement_show", "公告行", "关闭后学生端顶部公告行隐藏"),
    ("unread_show", "未读提示行", "关闭后学生端未读提示行隐藏"),
    ("file_list_show", "文件列表", "关闭后首页显示“教师暂未开放”占位页，成绩按各自开关"),
    ("search_show", "搜索框", "关闭后隐藏搜索，只搜文件名/纯文本标题"),
    ("sort_show", "排序控件", "关闭后固定发送日期降序"),
    ("folders_show", "文件夹", "关闭后忽略文件夹，平铺列表"),
    ("favorites_show", "收藏", "关闭后星标与收藏 tab 隐藏"),
    ("grades_show", "成绩", "关闭后成绩 tab 隐藏，成绩 API 返回 403"),
    ("preview_master", "预览总开关", "关闭后全部文件置灰“预览功能已关闭”"),
]:
    KEY_META[_k] = {"label": _label, "desc": _desc, "type": "bool", "group": "显示与访问"}

_FMT_LABEL = {
    "fmt_pdf": "PDF", "fmt_word": "Word", "fmt_ppt": "PPT", "fmt_excel": "Excel",
    "fmt_txt": "TXT", "fmt_md": "Markdown", "fmt_note": "纯文本",
    "fmt_image": "图片", "fmt_audio": "音频", "fmt_video": "视频",
}
for _k, _label in _FMT_LABEL.items():
    KEY_META[_k] = {"label": f"{_label} 格式", "desc": f"关闭后 {_label} 文件置灰“教师未开放此格式”", "type": "bool", "group": "格式开关"}

KEY_META["view_window_days"] = {
    "label": "可查看时间窗口（天）", "desc": "0 = 不限；从发送日期起算，成绩豁免", "type": "days", "group": "时间窗口",
}
KEY_META["sso_enabled"] = {"label": "外部跳转登录", "desc": "关闭后 SSO 入口返回“外部登录已停用”", "type": "bool", "group": "显示与访问"}


def default_settings() -> dict:
    return dict(DEFAULTS)


def _load_rows(scope_type: str, scope_id: str = ""):
    return query("SELECT key, value FROM settings WHERE scope_type=? AND scope_id=?", (scope_type, scope_id))


def _decode(raw, key):
    try:
        val = json.loads(raw)
    except (TypeError, ValueError):
        return DEFAULTS.get(key)
    if isinstance(DEFAULTS.get(key), bool):
        return bool(val)
    if isinstance(DEFAULTS.get(key), int):
        try:
            return int(val)
        except (TypeError, ValueError):
            return DEFAULTS.get(key)
    return val


def effective_settings(student, with_sources: bool = False):
    """返回该生全部开关的生效值（可选生效来源）。只取全局设置。"""
    values = default_settings()
    sources = {k: "default" for k in values}

    for r in _load_rows("global", ""):
        key = r["key"]
        if key not in values:
            continue
        values[key] = _decode(r["value"], key)
        sources[key] = "global"

    return (values, sources) if with_sources else values


def set_setting(scope_type: str, scope_id: str, key: str, value):
    execute(
        "INSERT INTO settings (scope_type, scope_id, key, value) VALUES (?,?,?,?)"
        " ON CONFLICT(scope_type, scope_id, key) DO UPDATE SET value=excluded.value",
        (scope_type, scope_id or "", key, json.dumps(value, ensure_ascii=False)),
    )


def clear_setting(scope_type: str, scope_id: str, key: str):
    execute("DELETE FROM settings WHERE scope_type=? AND scope_id=? AND key=?", (scope_type, scope_id or "", key))


def scope_rows(scope_type: str, scope_id: str) -> dict:
    out = {}
    for r in _load_rows(scope_type, scope_id or ""):
        out[r["key"]] = _decode(r["value"], r["key"])
    return out
