"""通用工具：时间、ID、大小、路径安全、扩展名与格式映射。"""
from __future__ import annotations

import os
import re
import unicodedata
import uuid
from datetime import datetime, timedelta

TS_FMT = "%Y-%m-%d %H:%M:%S"


def now() -> datetime:
    return datetime.now().replace(microsecond=0)


def now_iso() -> str:
    return now().strftime(TS_FMT)


def iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).strftime(TS_FMT)


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, TS_FMT)
    except ValueError:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None


def new_id() -> str:
    return uuid.uuid4().hex


def human_size(num: int | float | None) -> str:
    num = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


# ---------------- 格式与白名单 ----------------

# fmt_key -> {ext: mime}
FORMAT_MAP: dict[str, dict[str, str]] = {
    "pdf": {".pdf": "application/pdf"},
    "word": {
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    },
    "ppt": {
        ".ppt": "application/vnd.ms-powerpoint",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    },
    "excel": {
        ".xls": "application/vnd.ms-excel",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    },
    "txt": {".txt": "text/plain"},
    "md": {".md": "text/markdown", ".markdown": "text/markdown"},
    "image": {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".avif": "image/avif",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
    },
    "audio": {
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".ogg": "audio/ogg",
        ".aac": "audio/aac",
        ".m4a": "audio/mp4",
    },
    "video": {".mp4": "video/mp4", ".webm": "video/webm"},
}

EXT_TO_FMT: dict[str, str] = {
    ext: fmt for fmt, exts in FORMAT_MAP.items() for ext in exts
}

# 明确拒绝的设备不解码格式（§7）
REJECT_EXT = {
    ".jxl": "当前平板无法解码 JPEG XL（.jxl），请转为 JPG/PNG 后上传。",
    ".heic": "平板不支持 HEIC（.heic），请转为 JPG/PNG 后上传。",
    ".heif": "平板不支持 HEIF（.heif），请转为 JPG/PNG 后上传。",
    ".tif": "不支持 TIFF，请转为 JPG/PNG 后上传。",
    ".tiff": "不支持 TIFF，请转为 JPG/PNG 后上传。",
}

FORMAT_LABEL = {
    "pdf": "PDF",
    "word": "Word",
    "ppt": "PPT",
    "excel": "Excel",
    "txt": "TXT",
    "md": "MD",
    "note": "纯文本",
    "image": "图片",
    "audio": "音频",
    "video": "视频",
}

FMT_SWITCH_KEYS = [
    "fmt_pdf", "fmt_word", "fmt_ppt", "fmt_excel", "fmt_txt",
    "fmt_md", "fmt_note", "fmt_image", "fmt_audio", "fmt_video",
]

# 审计动作码 → 展示文案（设置页「操作审计」用；未列出的码原样显示，便于排查）
ACTION_LABEL = {
    "teacher_login": "教师登录",
    "teacher_logout": "教师退出",
    "teacher_change_password": "教师改密",
    "student_change_password": "学生改密",
    "student_create": "新增学生",
    "student_update": "修改学生",
    "student_delete": "删除学生",
    "student_toggle_active": "启用/停用学生",
    "student_reset_password": "重置学生密码",
    "students_import": "导入学生名单",
    "folder_create": "新建文件夹",
    "folder_update": "重命名文件夹",
    "folder_delete": "删除文件夹",
    "upload_confirm": "确认上传入库",
    "file_update": "修改文件权限",
    "file_withdraw": "撤回文件",
    "file_delete": "删除文件",
    "file_retry_convert": "重试转换",
    "grade_upload": "上传成绩表",
    "grade_row_bind": "成绩行改绑",
    "grade_confirm": "确认发布成绩",
    "grade_withdraw": "撤回成绩",
    "grade_delete": "删除成绩",
    "note_create": "新建纯文本",
    "note_update": "修改纯文本",
    "note_delete": "删除纯文本",
    "announcement_update": "更新公告",
    "settings_update": "修改管控设置",
    "recycle_empty": "清空回收站",
    "stats_export": "导出统计",
    "plugin_install": "安装插件",
    "plugin_upgrade": "升级插件",
    "plugin_downgrade": "降级插件",
    "plugin_reinstall": "同版本重装插件",
    "plugin_enable": "启用插件",
    "plugin_disable": "停用插件",
    "plugin_uninstall": "卸载插件",
    "plugin_rollback": "回滚插件",
    "plugin_log_clear": "清空插件日志",
    "plugin_view": "打开插件面板",
    "ai_config_update": "修改 AI 配置",
    "ai_config_clear": "清空 AI 配置",
    "ai_config_read": "取用 AI 凭据",
    "ai_test": "测试 AI 连接",
}


def audit_detail(detail: str) -> str:
    """把审计 detail 里的内部标识翻译成中文。

    插件相关的 detail 有两种形态：
    - ``plugin:<pid>:<key>=<value>``（管控项改动，如 ``plugin:wrongbook:daily_limit=1``）
    - ``plugin:<pid>:<action>``（插件自己的审计动作，如 ``plugin:demo_plugin:demo_panel``）

    直接显示时老师看到的是一串代码。保留 pid/key/action 原样可核对，只把结构写清楚。
    """
    s = str(detail or "")
    if not s.startswith("plugin:"):
        return s
    head, sep, value = s.partition("=")
    parts = head.split(":")
    if len(parts) >= 3:
        pid, key = parts[1], ":".join(parts[2:])
        if sep:
            return f"插件 {pid} · 管控项 {key} = {value}"
        return f"插件 {pid} · {key}"
    if len(parts) == 2:
        return f"插件 {parts[1]}" + (f" = {value}" if sep else "")
    return s



def ext_of(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower()


def fmt_of(filename: str) -> str | None:
    return EXT_TO_FMT.get(ext_of(filename))


def mime_of(filename: str) -> str:
    fmt = fmt_of(filename)
    if not fmt:
        return "application/octet-stream"
    return FORMAT_MAP[fmt].get(ext_of(filename), "application/octet-stream")


def title_of(filename: str) -> str:
    base = os.path.basename(filename or "")
    stem, _ = os.path.splitext(base)
    return stem.strip() or base


def as_bool(value, default: bool = False) -> bool:
    """把 JSON / 表单里的各种写法统一成 bool。

    ``bool("false") is True`` 是 Python 的经典坑，接口层禁止再直接 ``bool(value)``。
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "是"):
        return True
    if text in ("0", "false", "no", "off", "否", ""):
        return False
    return default


# ---------------- 文件名规范化与匹配辅助 ----------------

_SEP_RE = re.compile(r"[\s_\-—－·.,，、()（）\[\]【】]+")
_FULLWIDTH = {ord(c): ord(c) - 0xFEE0 for c in "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"}


def normalize_name_text(text: str) -> str:
    """NFC + 全角转半角 + 去空格/下划线/连字符（保留中文）。"""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)
    text = text.translate(_FULLWIDTH)
    return _SEP_RE.sub("", text)


def find_student_ids(text: str) -> list[str]:
    """提取 7 位学号（前后不得紧邻数字）。"""
    return re.findall(r"(?<!\d)(\d{7})(?!\d)", text or "")


def safe_join(root: str, *parts: str) -> str:
    """防止路径遍历：拼接后必须仍在 root 内。"""
    root_abs = os.path.abspath(root)
    target = os.path.abspath(os.path.join(root_abs, *parts))
    if os.path.commonpath([root_abs, target]) != root_abs:
        raise ValueError("非法路径")
    return target


def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def days_ago_iso(days: int) -> str:
    return iso(now() - timedelta(days=days))
