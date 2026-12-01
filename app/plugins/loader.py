"""插件加载器：解压 → 校验 → 导入 → 注册 → 升级 / 回滚 / 卸载。

目录布局（data/plugins/ 下）：
    <pid>/current.txt        当前生效的版本号
    <pid>/versions/<ver>/    各版本代码
    <pid>/data/plugin.db     插件自己的数据库
    <pid>/logs/plugin.log    插件日志
    _staging/<token>/        上传暂存

升级策略：先把新版本装进 versions/ 并尝试加载，**加载成功才切换 current.txt**；
失败则旧版本原封不动继续服务（老师看到的是"升级失败，仍在使用 vX.Y.Z"）。
"""
from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import os
import shutil
import sys
import zipfile
from pathlib import Path

from ..uploads import _decode_zip_name
from ..utils import now_iso
from .manifest import Manifest, ManifestError, load_manifest_file
from .registry import PluginHandle

# 解压安全上限
MAX_ENTRIES = 2000
MAX_TOTAL_BYTES = 256 * 1024 * 1024
IGNORE_NAMES = {"__MACOSX", ".DS_Store", "Thumbs.db"}
MAX_MANIFEST_BYTES = 256 * 1024


class PluginError(Exception):
    """插件安装 / 加载失败。"""


def _real_app(app):
    """把 current_app（LocalProxy）换成真实的应用对象。

    插件被调用时可能处于插件自己的应用上下文里，此时 LocalProxy 会失效，
    所以插件运行层一律持有真实对象。
    """
    getter = getattr(app, "_get_current_object", None)
    if getter is not None:
        try:
            return getter()
        except Exception:
            return app
    return app


# ---------------- 目录 ----------------

def plugin_root(app) -> Path:
    app = _real_app(app)
    root = Path(app.config["PLUGIN_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    return root


def _plugin_dir(app, pid: str) -> Path:
    return plugin_root(app) / pid


def _versions_dir(app, pid: str) -> Path:
    return _plugin_dir(app, pid) / "versions"


def _staging_dir(app) -> Path:
    path = plugin_root(app) / "_staging"
    path.mkdir(parents=True, exist_ok=True)
    return path


def current_version(app, pid: str) -> str | None:
    path = _plugin_dir(app, pid) / "current.txt"
    if path.is_file():
        return path.read_text(encoding="utf-8").strip() or None
    return None


def _set_current(app, pid: str, version: str) -> None:
    path = _plugin_dir(app, pid) / "current.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(version, encoding="utf-8")


def list_versions(app, pid: str) -> list[str]:
    base = _versions_dir(app, pid)
    if not base.is_dir():
        return []
    return sorted([d.name for d in base.iterdir() if d.is_dir()])


# ---------------- 解压 ----------------

def _extract_zip(zip_path: Path, dest: Path) -> list[str]:
    """安全解压：zip-slip 校验、条目数与总大小上限、忽略系统垃圾文件。"""
    warnings: list[str] = []
    dest.mkdir(parents=True, exist_ok=True)
    dest_abs = os.path.abspath(dest)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ENTRIES:
                raise PluginError(f"插件包条目过多（{len(infos)} > {MAX_ENTRIES}）")
            total = sum(i.file_size for i in infos)
            if total > MAX_TOTAL_BYTES:
                raise PluginError(f"插件包解压后超过 {MAX_TOTAL_BYTES // 1024 // 1024}MB")
            for info in infos:
                name = _decode_zip_name(info)
                parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
                if not parts:
                    continue
                if any(p in IGNORE_NAMES for p in parts) or any(p.startswith(".") for p in parts):
                    continue
                if name.startswith("/") or ".." in parts:
                    warnings.append(f"跳过非法路径条目：{name}")
                    continue
                target = os.path.abspath(os.path.join(dest_abs, *parts))
                if os.path.commonpath([dest_abs, target]) != dest_abs:
                    warnings.append(f"跳过越界条目：{name}")
                    continue
                out = Path(target)
                if info.is_dir():
                    out.mkdir(parents=True, exist_ok=True)
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with zf.open(info) as src, open(out, "wb") as dst:
                    while True:
                        chunk = src.read(1024 * 512)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > 32 * 1024 * 1024:
                            raise PluginError(f"插件包内单个文件过大（{name}）")
                        dst.write(chunk)
    except zipfile.BadZipFile as exc:
        raise PluginError(f"不是有效的 ZIP 包：{exc}") from exc
    return warnings


def _find_package_root(base: Path) -> Path:
    """定位包根：含 manifest.json 的目录（允许包多套一层目录）。"""
    if (base / "manifest.json").is_file():
        return base
    for child in sorted(base.iterdir()):
        if child.is_dir() and (child / "manifest.json").is_file():
            return child
    raise PluginError("插件包内找不到 manifest.json")


# ---------------- 依赖校验 ----------------

def _check_requirements(manifest: Manifest) -> list[str]:
    """比对主机已安装的包；不满足时返回问题清单（不执行 pip）。"""
    problems: list[str] = []
    for req in manifest.requirements:
        name, _, spec = req.partition(">")
        name = name.strip()
        op = ">=" if ">=" in req else ("==" if "==" in req else "")
        want = spec.strip() if op else name
        if op == ">=":
            want = req.split(">=", 1)[1].strip()
        try:
            have = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            problems.append(f"缺少依赖 {name}（主机未安装，插件无法使用）")
            continue
        if op and _version_lt(have, want):
            problems.append(f"依赖版本不足：{name} 需要 {'>=' if op == '>=' else '=='} {want}，主机为 {have}")
    return problems


def _version_lt(have: str, want: str) -> bool:
    def parts(v: str):
        out = []
        for chunk in str(v).split("."):
            digits = "".join(c for c in chunk if c.isdigit())
            out.append(int(digits) if digits else 0)
        return out
    a, b = parts(have), parts(want)
    n = max(len(a), len(b))
    a += [0] * (n - len(a))
    b += [0] * (n - len(b))
    return a < b


# ---------------- 加载 ----------------

def _load_module(code_dir: Path, module_name: str, pid: str):
    """按唯一模块名加载插件入口模块，返回 (module, 本插件占用的 sys.modules 条目)。"""
    file = code_dir / (module_name + ".py")
    if not file.is_file():
        raise PluginError(f"入口模块不存在：{module_name}.py")
    unique = f"essay_plug_{pid}_{module_name}"
    before = set(sys.modules.keys())
    sys.path.insert(0, str(code_dir))
    try:
        importlib.invalidate_caches()
        spec = importlib.util.spec_from_file_location(unique, file)
        if spec is None or spec.loader is None:
            raise PluginError(f"入口模块无法加载：{module_name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[unique] = mod
        spec.loader.exec_module(mod)
    except PluginError:
        raise
    except Exception as exc:
        raise PluginError(f"插件代码加载失败：{type(exc).__name__}: {exc}") from exc
    finally:
        try:
            sys.path.remove(str(code_dir))
        except ValueError:
            pass
    owned = {k for k in set(sys.modules.keys()) - before}
    return mod, owned


def load_plugin(app, registry, pid: str, version: str | None = None) -> PluginHandle:
    app = _real_app(app)
    """加载（并注册）某个插件。失败抛 PluginError，调用方负责回滚。"""
    version = version or current_version(app, pid)
    if not version:
        raise PluginError("插件尚未安装或没有可用版本")
    code_dir = _versions_dir(app, pid) / version
    if not code_dir.is_dir():
        raise PluginError(f"版本目录不存在：{version}")

    try:
        manifest = load_manifest_file(code_dir)
    except ManifestError as exc:
        raise PluginError(str(exc)) from exc
    if manifest.id != pid:
        raise PluginError(f"manifest.id（{manifest.id}）与插件目录名（{pid}）不一致")

    from .host_api import PluginContext
    plugin_dir = _plugin_dir(app, pid)
    ctx = PluginContext(app, manifest, registry, plugin_dir)

    module, owned = _load_module(code_dir, manifest.module_name, pid)
    entry = getattr(module, manifest.attr_name, None)
    if entry is None:
        raise PluginError(f"入口 {manifest.entry} 不存在")
    if not callable(entry):
        raise PluginError(f"入口 {manifest.entry} 不是可调用对象")

    try:
        plugin_app = entry(ctx)
    except Exception as exc:
        _purge_modules(owned)
        raise PluginError(f"插件初始化失败：{type(exc).__name__}: {exc}") from exc

    if plugin_app is None or not hasattr(plugin_app, "wsgi_app"):
        _purge_modules(owned)
        raise PluginError("create_app(ctx) 必须返回一个 Flask 应用")

    # 插件应用的基础配置：独立 cookie 名、沿用主站密钥（模板渲染需要）
    plugin_app.secret_key = app.config["SECRET_KEY"]
    plugin_app.config["SESSION_COOKIE_NAME"] = f"essay_plugin_{pid}"
    plugin_app.config["SESSION_COOKIE_PATH"] = f"/plug/{pid}"

    # 每次请求把宿主上下文（身份等）绑到 SDK 上
    from flask import request as flask_request
    plugin_app.before_request(lambda: ctx.bind(flask_request.environ))

    handle = PluginHandle(pid=pid, manifest=manifest, app=plugin_app, ctx=ctx,
                          owned_modules=owned, code_dir=code_dir)
    # 搬运加载期注册的 API（create_app 里调用 expose_api 的那批）
    pending = ctx.pending_apis()
    for name, fn in pending.items():
        handle.apis[name] = fn
    pending.clear()  # 清空：下次升级时由新一批 create_app 重新填
    registry.put(handle)
    return handle


def _purge_modules(names) -> None:
    for name in names:
        sys.modules.pop(name, None)


def unload_plugin(app, registry, pid: str, purge_code: bool = True) -> None:
    """停止使用某插件：移出注册表并清理代码。"""
    handle = registry.remove(pid)
    if handle is not None:
        try:
            handle.ctx.close_db()
        except Exception:
            pass
        if purge_code:
            _purge_modules(handle.owned_modules)
    if purge_code:
        for name in list(sys.modules.keys()):
            if name.startswith(f"essay_plug_{pid}_"):
                sys.modules.pop(name, None)


# ---------------- 安装 / 升级 / 回滚 / 卸载 ----------------

def install(app, registry, zip_path: Path, filename: str = "") -> dict:
    """安装或升级一个插件包（ZIP）。返回安装结果摘要。"""
    app = _real_app(app)
    staging = _staging_dir(app) / f"pkg_{os.getpid()}_{abs(hash(str(zip_path))) & 0xffffff:06x}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    warnings: list[str] = []
    try:
        warnings += _extract_zip(zip_path, staging)
        code_dir = _find_package_root(staging)
        try:
            manifest = load_manifest_file(code_dir)
        except ManifestError as exc:
            raise PluginError(str(exc)) from exc

        problems = _check_requirements(manifest)
        if problems:
            raise PluginError("依赖不满足：" + "；".join(problems))

        pid = manifest.id
        target = _versions_dir(app, pid) / manifest.version
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(code_dir, target)
        # 插件自带的数据与日志目录不放进版本目录，避免升级时丢数据
        for extra in ("data", "logs"):
            dst = _plugin_dir(app, pid) / extra
            dst.mkdir(parents=True, exist_ok=True)

        prev_version = current_version(app, pid)
        prev_handle = registry.get(pid)
        try:
            handle = load_plugin(app, registry, pid, manifest.version)
        except PluginError:
            # 加载失败：回滚到旧版本，旧版本继续服务
            if prev_version:
                try:
                    load_plugin(app, registry, pid, prev_version)
                except PluginError:
                    pass
            raise

        _set_current(app, pid, manifest.version)
        if prev_handle is not None:
            # 旧句柄的代码从内存里清掉（数据目录保留）
            try:
                prev_handle.ctx.close_db()
            except Exception:
                pass
            _purge_modules(prev_handle.owned_modules)
        return {
            "ok": True,
            "manifest": manifest.to_dict(),
            "version": manifest.version,
            "previous_version": prev_version,
            "upgraded": bool(prev_version),
            "warnings": warnings,
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def set_enabled(app, registry, pid: str, enabled: bool) -> dict:
    """启用 / 停用插件。停用不删代码，重新启用即刻生效。"""
    app = _real_app(app)
    if enabled:
        handle = registry.get(pid)
        if handle is None:
            handle = load_plugin(app, registry, pid)
        return {"ok": True, "enabled": True, "version": handle.version}
    unload_plugin(app, registry, pid, purge_code=False)
    return {"ok": True, "enabled": False}


def rollback(app, registry, pid: str, version: str) -> dict:
    """回滚到指定历史版本。"""
    app = _real_app(app)
    if version not in list_versions(app, pid):
        raise PluginError(f"版本不存在：{version}")
    handle = load_plugin(app, registry, pid, version)
    _set_current(app, pid, version)
    return {"ok": True, "version": version, "manifest": handle.manifest.to_dict()}


def uninstall(app, registry, pid: str, purge_data: bool = False) -> dict:
    """卸载插件：移出注册表并删除代码目录（数据可选保留）。"""
    app = _real_app(app)
    unload_plugin(app, registry, pid)
    pdir = _plugin_dir(app, pid)
    if purge_data:
        shutil.rmtree(pdir, ignore_errors=True)
    else:
        # 保留 data/ 与 logs/，只删代码
        shutil.rmtree(_versions_dir(app, pid), ignore_errors=True)
        try:
            (pdir / "current.txt").unlink()
        except OSError:
            pass
    return {"ok": True, "purged_data": purge_data}


def plugin_status(app, registry, pid: str) -> dict:
    """某个插件的运行状态（供教师端展示）。"""
    app = _real_app(app)
    handle = registry.get(pid)
    versions = list_versions(app, pid)
    current = current_version(app, pid)
    info = {
        "id": pid,
        "installed": bool(versions),
        "enabled": handle is not None,
        "current_version": current,
        "versions": versions,
        "loaded_version": handle.version if handle else None,
    }
    if handle:
        info.update(handle.to_dict())
    return info


def save_to_db(app, pid: str, manifest: dict, package_sha256: str, status: str,
               error: str = "") -> None:
    """把插件元数据写入主库 plugins 表（元数据，不含业务数据）。"""
    from ..db import execute

    app = _real_app(app)
    execute(
        "INSERT INTO plugins (id, name, version, author, description, manifest_json,"
        " package_sha256, status, exec_mode, error, installed_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,'inprocess',?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET name=excluded.name, version=excluded.version,"
        " author=excluded.author, description=excluded.description,"
        " manifest_json=excluded.manifest_json, package_sha256=excluded.package_sha256,"
        " status=excluded.status, error=excluded.error, updated_at=excluded.updated_at",
        (pid, manifest.get("name", pid), manifest.get("version", ""), manifest.get("author", ""),
         manifest.get("description", ""), _json(manifest), package_sha256, status, error,
         now_iso(), now_iso()),
    )


def _json(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False)


def restore_from_db(app, registry) -> list[str]:
    """服务启动时把已安装且启用的插件重新加载起来。"""
    from ..db import query

    restored = []
    with app.app_context():
        rows = query("SELECT * FROM plugins WHERE status='enabled' ORDER BY installed_at")
        for row in rows:
            pid = row["id"]
            try:
                load_plugin(app, registry, pid)
                restored.append(pid)
            except Exception as exc:  # 单个插件起不来不影响其它
                save_to_db(app, pid, {}, row["package_sha256"] or "", "error",
                           f"启动加载失败：{exc}")
    return restored
