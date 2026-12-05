"""插件包元数据：manifest.json 的解析与校验。

约定：manifest 里的字段全部由插件作者书写，宿主只做校验，不做解释。
校验失败一律抛 ManifestError，调用方负责转成用户可读的提示。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# 插件 id：小写字母开头，3~32 位 [a-z0-9_]
PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,31}$")
# 版本：1.0 / 1.0.2
VERSION_RE = re.compile(r"^\d+(\.\d+){0,2}$")
# 入口：module:function
ENTRY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*:[A-Za-z_][A-Za-z0-9_]*$")

# 权限码白名单：与 host_api 里实际开放的能力一一对应
PERMISSIONS = {
    "students.read": "读取学生名单",
    "settings.read": "读取平台管控生效值",
    "settings.write": "修改平台平台管控开关",
    "audit.write": "写平台审计日志",
    "files.read": "读取平台文件元信息",
    "notify.push": "向学生推送消息通知",
    "ai.use": "读取平台 AI 服务地址与 KEY",
}

# 管控项类型
CONTROL_TYPES = ("bool", "int", "text")

# 插件视图的呈现方式
VIEW_MODES = ("inline", "page")


class ManifestError(Exception):
    """manifest 不合法（缺字段、类型错、越权声明等）。"""


@dataclass
class ControlSpec:
    """插件声明的一个管控开关。"""

    key: str
    label: str
    desc: str = ""
    type: str = "bool"
    default: object = True
    min: int = 0
    max: int = 100000

    def to_dict(self) -> dict:
        return {
            "key": self.key, "label": self.label, "desc": self.desc,
            "type": self.type, "default": self.default,
            "min": self.min, "max": self.max,
        }


@dataclass
class ViewSpec:
    """插件在教师端 / 学生端的一个入口。"""

    key: str
    title: str
    path: str = "/"
    # inline = 片段注入到主页面；page = 独立整页（顶层导航）
    mode: str = "inline"
    hidden: bool = False
    order: int = 100
    # 可见性由哪个管控项决定（填管控项 key）；留空表示始终可见
    visible_control: str = ""

    def to_dict(self) -> dict:
        return {
            "key": self.key, "title": self.title, "path": self.path,
            "mode": self.mode, "hidden": self.hidden, "order": self.order,
            "visible_control": self.visible_control,
        }


@dataclass
class ApiSpec:
    """插件对外暴露的一个 API。"""

    name: str
    desc: str = ""
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"name": self.name, "desc": self.desc, "params": self.params}


@dataclass
class Manifest:
    """一个插件包的完整声明。"""

    id: str
    name: str
    version: str
    entry: str
    author: str = ""
    description: str = ""
    permissions: list = field(default_factory=list)
    apis: list = field(default_factory=list)
    teacher_views: list = field(default_factory=list)
    student_views: list = field(default_factory=list)
    controls: list = field(default_factory=list)
    requirements: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def module_name(self) -> str:
        return self.entry.split(":", 1)[0]

    @property
    def attr_name(self) -> str:
        return self.entry.split(":", 1)[1]

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "version": self.version,
            "author": self.author, "description": self.description,
            "entry": self.entry, "permissions": list(self.permissions),
            "apis": [a.to_dict() for a in self.apis],
            "teacher_views": [v.to_dict() for v in self.teacher_views],
            "student_views": [v.to_dict() for v in self.student_views],
            "controls": [c.to_dict() for c in self.controls],
            "requirements": list(self.requirements),
        }


def _as_list(value, field_name: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ManifestError(f"manifest.{field_name} 必须是数组")
    return value


def _parse_controls(raw_list: list, where: str) -> list:
    out = []
    seen = set()
    for item in raw_list:
        if not isinstance(item, dict):
            raise ManifestError(f"{where} 的每一项必须是对象")
        key = str(item.get("key") or "").strip()
        label = str(item.get("label") or "").strip()
        if not key:
            raise ManifestError(f"{where} 缺少 key")
        if not label:
            raise ManifestError(f"{where}「{key}」缺少 label")
        if key in seen:
            raise ManifestError(f"{where} key 重复：{key}")
        seen.add(key)
        ctype = str(item.get("type") or "bool").strip()
        if ctype not in CONTROL_TYPES:
            raise ManifestError(f"{where}「{key}」type 必须是 {', '.join(CONTROL_TYPES)}")
        default = item.get("default", True if ctype == "bool" else (0 if ctype == "int" else ""))
        if ctype == "bool":
            default = bool(default)
        elif ctype == "int":
            try:
                default = int(default)
            except (TypeError, ValueError):
                raise ManifestError(f"{where}「{key}」default 必须是整数")
        else:
            default = str(default)
        out.append(ControlSpec(
            key=key, label=label, desc=str(item.get("desc") or ""),
            type=ctype, default=default,
            min=int(item.get("min", 0)), max=int(item.get("max", 100000)),
        ))
    return out


def _parse_views(raw_list: list, where: str) -> list:
    out = []
    seen = set()
    for item in raw_list:
        if not isinstance(item, dict):
            raise ManifestError(f"{where} 的每一项必须是对象")
        key = str(item.get("key") or "").strip()
        title = str(item.get("title") or "").strip()
        if not key:
            raise ManifestError(f"{where} 缺少 key")
        if not title:
            raise ManifestError(f"{where}「{key}」缺少 title")
        if key in seen:
            raise ManifestError(f"{where} key 重复：{key}")
        seen.add(key)
        mode = str(item.get("mode") or "inline").strip()
        if mode not in VIEW_MODES:
            raise ManifestError(f"{where}「{key}」mode 必须是 {', '.join(VIEW_MODES)}")
        path = str(item.get("path") or "/").strip()
        if not path.startswith("/"):
            path = "/" + path
        out.append(ViewSpec(
            key=key, title=title, path=path, mode=mode,
            hidden=bool(item.get("hidden", False)),
            order=int(item.get("order", 100)),
            visible_control=str(item.get("visible_control") or "").strip(),
        ))
    out.sort(key=lambda v: (v.order, v.key))
    return out


def _parse_apis(raw_list: list) -> list:
    out = []
    seen = set()
    for item in raw_list:
        if not isinstance(item, dict):
            raise ManifestError("manifest.apis 的每一项必须是对象")
        name = str(item.get("name") or "").strip()
        if not name:
            raise ManifestError("manifest.apis 缺少 name")
        if name in seen:
            raise ManifestError(f"manifest.apis name 重复：{name}")
        seen.add(name)
        params = item.get("params") or {}
        if not isinstance(params, dict):
            raise ManifestError(f"manifest.apis「{name}」params 必须是对象")
        out.append(ApiSpec(name=name, desc=str(item.get("desc") or ""), params=params))
    return out


def parse_manifest(data: dict) -> Manifest:
    """把 manifest.json 的字典解析成 Manifest；不合法时抛 ManifestError。"""
    if not isinstance(data, dict):
        raise ManifestError("manifest.json 内容必须是 JSON 对象")

    pid = str(data.get("id") or "").strip()
    if not PLUGIN_ID_RE.match(pid):
        raise ManifestError("id 非法：需以小写字母开头，仅含小写字母、数字、下划线，长度 3~32")
    name = str(data.get("name") or "").strip()
    if not name:
        raise ManifestError("缺少 name")
    if len(name) > 40:
        raise ManifestError("name 过长（最多 40 字）")
    version = str(data.get("version") or "").strip()
    if not VERSION_RE.match(version):
        raise ManifestError("version 非法：形如 1.0 或 1.0.2")
    entry = str(data.get("entry") or "").strip()
    if not ENTRY_RE.match(entry):
        raise ManifestError("entry 非法：形如 plugin:create_app")

    perms = [str(p).strip() for p in _as_list(data.get("permissions"), "permissions") if str(p).strip()]
    unknown = [p for p in perms if p not in PERMISSIONS]
    if unknown:
        raise ManifestError(
            "未知的权限声明：" + "、".join(unknown)
            + "；可用权限：" + "、".join(sorted(PERMISSIONS))
        )

    requirements = [str(r).strip() for r in _as_list(data.get("requirements"), "requirements") if str(r).strip()]

    return Manifest(
        id=pid,
        name=name,
        version=version,
        entry=entry,
        author=str(data.get("author") or "")[:60],
        description=str(data.get("description") or "")[:400],
        permissions=perms,
        apis=_parse_apis(_as_list(data.get("apis"), "apis")),
        teacher_views=_parse_views(_as_list(data.get("teacher_views"), "teacher_views"), "teacher_views"),
        student_views=_parse_views(_as_list(data.get("student_views"), "student_views"), "student_views"),
        controls=_parse_controls(_as_list(data.get("controls"), "controls"), "controls"),
        requirements=requirements,
        raw=data,
    )


def load_manifest_file(code_dir: Path) -> Manifest:
    """从插件代码目录读取 manifest.json。"""
    path = code_dir / "manifest.json"
    if not path.is_file():
        raise ManifestError("插件包内缺少 manifest.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"manifest.json 解析失败：{exc}") from exc
    return parse_manifest(data)
