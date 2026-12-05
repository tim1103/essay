"""插件加载器：解压 → 校验 → 导入 → 注册 → 升级 / 回滚 / 卸载。

目录布局（data/plugins/ 下）：
    <pid>/current.txt        当前生效的版本号
    <pid>/versions/<ver>/    各版本代码
    <pid>/data/plugin.db     插件自己的数据库
    <pid>/logs/plugin.log    插件日志（5MB × 3 轮转）
    _staging/<token>/        上传暂存

升级策略：先把新版本装进 versions/ 并尝试加载，**加载成功才切换 current.txt**；
失败则旧版本原封不动继续服务（老师看到的是"升级失败，仍在使用 vX.Y.Z"）。
安装失败会清掉本次新建的版本目录，不留"看不见的坏版本"。

模块加载：每个插件都有自己的包命名空间 ``essay_plug_<pid>``，入口以子模块形式
导入（``essay_plug_<pid>.plugin``）。多文件插件用 ``from . import helper``——
这样两个插件有同名模块也不会串味，热升级后也不会拿到旧代码。
"""
from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import os
import re
import shutil
import sys
import threading
import types
import zipfile
from pathlib import Path

from ..uploads import _decode_zip_name
from ..utils import now_iso
from .manifest import (
    MAX_ENTRIES, MAX_ENTRY_BYTES, MAX_PACKAGE_BYTES, MAX_TOTAL_BYTES,
    Manifest, ManifestError, load_manifest_file,
)
from .registry import PluginHandle

# 解压时整段跳过的目录/文件名。__pycache__ 必须在这里：它不以 "." 开头，
# 会被原样解进版本目录；旧 .pyc 与新 .py 不匹配时 Python 会优先用 .pyc，
# 表现为"改了代码没生效"。手册 §2.2 承诺跳过它。
IGNORE_NAMES = {"__MACOSX", ".DS_Store", "Thumbs.db", "__pycache__"}

# 安装 / 启用 / 卸载是"改目录 + 改注册表"的复合操作，单进程部署下一个互斥锁足够；
# 没有它，同 id 并发上传会同时 rmtree/copytree 同一目录。
_OP_LOCK = threading.RLock()


class PluginError(Exception):
    """插件安装 / 加载失败。"""


class DowngradeBlocked(PluginError):
    """上传的版本比当前低，且调用方没给 ``allow_downgrade``。

    单独一个子类，是为了让 API 层能返回**结构化**的 ``code="downgrade_blocked"``。
    以前前端靠 ``err.message.indexOf('允许降级') >= 0`` 判断要不要弹二次确认，
    与后端错误文案硬耦合 —— 后端改一个字，降级保护就静默失效。
    """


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
    """插件目录，附带纵深防御：只允许插件根目录下的**直接子目录**。

    调用方（API）也会校验 pid，但这里必须再挡一道 —— 路径穿越一个漏点就是
    "删掉整个 data 目录"级别的后果，不能只靠上层记得校验。
    """
    root = plugin_root(app).resolve()
    path = (root / str(pid or "")).resolve()
    if path.parent != root:
        raise PluginError(f"非法的插件 id：{pid}")
    return path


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
    tmp = path.with_suffix(".tmp")
    tmp.write_text(version, encoding="utf-8")
    os.replace(tmp, path)


def list_versions(app, pid: str) -> list[str]:
    base = _versions_dir(app, pid)
    if not base.is_dir():
        return []
    # 以 "." 开头的是安装/升级过程中的临时目录，不能出现在"可回滚版本"里
    return sorted([d.name for d in base.iterdir() if d.is_dir() and not d.name.startswith(".")])


# ---------------- 版本比较 ----------------

def _version_key(version: str):
    try:
        from packaging.version import Version  # type: ignore

        return (1, Version(str(version)))
    except Exception:
        parts = []
        for chunk in str(version).split("."):
            digits = "".join(c for c in chunk if c.isdigit())
            parts.append(int(digits) if digits else 0)
        return (0, tuple(parts))


def _version_lt(have: str, want: str) -> bool:
    """have < want ？

    packaging 可用时按 PEP 440 比较（``1.10`` > ``1.9`` 这种才不会错）；
    不可用时退回"按点分段比较数字"的朴素实现。
    """
    a, b = _version_key(have), _version_key(want)
    if a[0] != b[0]:  # 两种实现的结果没有可比性，统一用朴素实现
        def parts(v: str):
            out = []
            for chunk in str(v).split("."):
                digits = "".join(c for c in chunk if c.isdigit())
                out.append(int(digits) if digits else 0)
            return out
        a, b = (0, parts(have)), (0, parts(want))
    try:
        return a[1] < b[1]
    except TypeError:
        return str(a[1]) < str(b[1])


def compare_versions(new: str, old: str | None) -> str:
    """返回 ``new`` / ``downgrade`` / ``same`` / ``initial``。

    **语义相等**（``1.0`` vs ``1.0.0``，PEP 440 下相等）也判 ``same``：以前两个方向
    都判成 ``new``，导致降级保护形同虚设，且 ``versions/`` 下会并存两个等价版本目录，
    教师在回滚下拉里看到两个"不同版本"却内容完全一样。
    """
    if not old:
        return "initial"
    if str(new) == str(old):
        return "same"
    if _version_lt(str(new), str(old)):
        return "downgrade"
    if _version_lt(str(old), str(new)):
        return "new"
    # 互不小于 → 语义相等
    return "same"


# ---------------- 解压 ----------------

def _extract_zip(zip_path: Path, dest: Path, limit_bytes: int | None = None) -> list[str]:
    """安全解压：zip-slip 校验、条目数与总大小上限、忽略系统垃圾文件。"""
    warnings: list[str] = []
    size_limit = limit_bytes or MAX_PACKAGE_BYTES
    try:
        if zip_path.stat().st_size > size_limit:
            raise PluginError(
                f"插件包超过上限（{size_limit // 1024 // 1024}MB），"
                "可在 config.ini 的 [plugin] max_package_mb 调整"
            )
    except OSError as exc:
        raise PluginError(f"读取插件包失败：{exc}") from exc
    dest.mkdir(parents=True, exist_ok=True)
    dest_abs = os.path.abspath(dest)
    # 写入期累计：infolist 里的 file_size 是 ZIP 头里的**声明值**，恶意包可以篡改它
    # （声明 1 字节、实际 32MB），只校验声明值就能被 2000 × 32MB ≈ 64GB 打爆磁盘。
    written_total = 0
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
                        if written > MAX_ENTRY_BYTES:
                            raise PluginError(f"插件包内单个文件过大（{name}）")
                        written_total += len(chunk)
                        if written_total > MAX_TOTAL_BYTES:
                            raise PluginError(
                                f"插件包解压后超过 {MAX_TOTAL_BYTES // 1024 // 1024}MB"
                                f"（实际写入 {written_total // 1024 // 1024}MB，"
                                "ZIP 头声明的大小不可信）")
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

_STDLIB = {name.lower() for name in getattr(sys, "stdlib_module_names", ())}


def _is_stdlib(name: str) -> bool:
    return name.lower() in _STDLIB or name.lower() in {
        "tkinter", "_tkinter", "distutils", "setuptools", "pip", "pkg_resources"}


def _pip_hint(name: str) -> str:
    return (
        f"请把 {name} 装进**运行服务的同一个 Python 解释器**后重启服务："
        f"`python3 -m pip install {name}`（内网离线可用 "
        f"`python3 -m pip install --no-index --find-links=wheels/ {name}`）；"
        "详见 docs/插件开发手册.md §9.2"
    )


def _parse_requirement(raw: str):
    """解析依赖声明，返回 (name, specifier, marker)。

    优先用 ``packaging``（pip 的依赖，几乎必然存在）按 PEP 508 解析，
    这样 ``Flask==3.1``、``flask[async]>=3.0``、``pkg; python_version<'3.8'``
    都能正确处理；没有 packaging 时降级为"只认名字"。
    """
    text = str(raw or "").strip()
    if not text:
        return None, "", ""
    try:
        from packaging.requirements import Requirement  # type: ignore

        req = Requirement(text)
        return req.name, str(req.specifier or ""), str(req.marker or "")
    except ImportError:
        pass
    except Exception:
        # 写法不规范：不去猜，只按"包名"判断是否安装（并给出提示）
        head = re.split(r"[<>=!~;\[\s]", text, 1)[0].strip()
        return head or text, "", ""
    head = re.split(r"[<>=!~;\[\s]", text, 1)[0].strip()
    return head or text, "", ""


def _check_requirements(manifest: Manifest) -> list[str]:
    """比对主机已安装的包；不满足时返回问题清单（**不执行 pip**）。"""
    problems: list[str] = []
    for raw in manifest.requirements:
        name, specifier, marker = _parse_requirement(raw)
        if not name:
            continue
        if marker:
            try:
                from packaging.markers import Marker  # type: ignore

                if not Marker(marker).evaluate():
                    continue
            except Exception:
                pass
        if _is_stdlib(name):
            continue
        try:
            have = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            # 有些包 import 名与发行名不同（Pillow / python-docx），再用 import 试一次
            if _module_importable(name):
                continue
            problems.append(f"缺少依赖 {name}（主机未安装）。{_pip_hint(name)}")
            continue
        except Exception:
            continue
        if specifier:
            try:
                from packaging.specifiers import SpecifierSet  # type: ignore

                if not SpecifierSet(specifier).contains(have, prereleases=True):
                    problems.append(
                        f"依赖版本不满足：{name}{specifier}，主机为 {have}。"
                        f"请升级：`python3 -m pip install -U \"{name}{specifier}\"`")
            except ImportError:
                pass
            except Exception:
                pass
    return problems


def _module_importable(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


# ---------------- 加载 ----------------

def _purge_package(pkg_name: str) -> None:
    for key in list(sys.modules.keys()):
        if key == pkg_name or key.startswith(pkg_name + "."):
            sys.modules.pop(key, None)


def _load_module(code_dir: Path, module_name: str, pid: str):
    """把插件入口加载成 ``essay_plug_<pid>.<module>``。

    返回 ``(module, owned_modules)``；owned_modules 用于卸载/升级时清理。

    - 包命名空间保证两个插件的同名模块不会互相覆盖（旧实现走全局 sys.modules，
      实测 B 插件会拿到 A 的 ``helper``）；
    - 每次加载都重建包对象，热升级后不会残留旧模块（旧实现升级后仍是旧代码）；
    - 包的 ``__path__`` 一直指向版本目录，所以请求期 ``from . import helper``
      仍然有效（旧实现加载完就把目录移出 sys.path，延迟 import 必 500）。
    """
    pkg_name = f"essay_plug_{pid}"
    rel = module_name.replace(".", "/")
    file = code_dir / (rel + ".py")
    if not file.is_file():
        pkg_init = code_dir / rel / "__init__.py"
        if pkg_init.is_file():
            file = pkg_init
        else:
            raise PluginError(f"入口模块不存在：{module_name}.py")

    _purge_package(pkg_name)
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(code_dir)]          # 让 `from . import x` 与子包都能找到
    pkg.__package__ = pkg_name
    pkg.__file__ = str(code_dir / "__init__.py")
    sys.modules[pkg_name] = pkg

    # 旧写法兼容：插件顶层 `import helper`。只在加载期临时把代码目录放进 sys.path，
    # 加载完立刻摘掉，并把落到全局的模块从 sys.modules 清走（避免跨插件串味）。
    before = set(sys.modules.keys())
    sys.path.insert(0, str(code_dir))
    try:
        importlib.invalidate_caches()
        if "." in module_name:
            parent = f"{pkg_name}." + module_name.rsplit(".", 1)[0]
            try:
                importlib.import_module(parent)
            except Exception as exc:
                raise PluginError(f"入口模块的上级包无法导入：{module_name}（{exc}）") from exc
        full = f"{pkg_name}.{module_name}"
        spec = importlib.util.spec_from_file_location(
            full, file,
            submodule_search_locations=[str(file.parent)] if file.name == "__init__.py" else None,
        )
        if spec is None or spec.loader is None:
            raise PluginError(f"入口模块无法加载：{module_name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[full] = mod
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
        stray = _purge_stray_modules(code_dir, before)

    owned = {k for k in sys.modules if k == pkg_name or k.startswith(pkg_name + ".")}
    return mod, owned, stray


def _purge_stray_modules(code_dir: Path, before: set) -> list[str]:
    """清掉加载期因 `import helper` 落到全局命名空间的模块。

    不这么做的话：A 插件的 helper 会留在 sys.modules["helper"]，B 插件再
    `import helper` 直接命中 A 的模块（实测 B 会返回 A 的数据）。
    """
    root = str(code_dir.resolve())
    stray: list[str] = []
    for name in set(sys.modules.keys()) - before:
        if name.startswith("essay_plug_"):
            continue
        mod = sys.modules.get(name)
        origin = getattr(mod, "__file__", None) or ""
        if origin and os.path.abspath(origin).startswith(root):
            sys.modules.pop(name, None)
            stray.append(name)
    return sorted(stray)


def load_plugin(app, registry, pid: str, version: str | None = None) -> PluginHandle:
    """加载（并注册）某个插件。失败抛 PluginError，调用方负责回滚。"""
    app = _real_app(app)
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

    module, owned, stray = _load_module(code_dir, manifest.module_name, pid)
    if stray:
        # 加载期能跑通，但请求期会 ModuleNotFoundError：早点告诉作者改用相对导入
        ctx.log("检测到插件用 `import " + " / ".join(stray) + "` 直接导入了同目录模块；"
                "请改成 `from . import " + stray[0] + "`，否则在请求处理里再 import 会失败"
                "（见开发手册 §9.3）", level="warn")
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

    _check_api_declarations(manifest, ctx.pending_apis())

    handle = PluginHandle(pid=pid, manifest=manifest, app=plugin_app, ctx=ctx,
                          owned_modules=owned, code_dir=code_dir)
    handle.badge = ctx.pending_badge()
    # 搬运加载期注册的 API（create_app 里调用 expose_api 的那批）
    pending = ctx.pending_apis()
    for name, fn in pending.items():
        handle.apis[name] = fn
    pending.clear()  # 清空：下次升级时由新一批 create_app 重新填
    registry.put(handle)
    return handle


def _check_api_declarations(manifest: Manifest, pending: dict) -> None:
    """manifest.apis 与 expose_api 对账：实现了却没声明 → 拒绝加载。

    不报错的后果是插件文档与真实能力长期漂移（作者以为没暴露、实际暴露了）。
    声明了没实现只告警（可能是条件注册），保持宽容。
    """
    declared = {a.name for a in manifest.apis}
    extra = sorted(set(pending) - declared)
    if extra:
        raise PluginError(
            "以下 API 通过 ctx.expose_api() 暴露，但没有在 manifest.apis 里声明："
            + "、".join(extra)
            + "。请补进 manifest.apis（name/desc/params）后重新打包"
        )


def _purge_modules(names) -> None:
    for name in names:
        sys.modules.pop(name, None)


def _plugin_status(app, pid: str) -> str:
    """读主库 plugins.status（enabled / disabled / error）；没记录时返回空串。

    install / rollback 靠它判断"老师是否明确停用过这个插件"，
    避免升级或回滚把停用的插件悄悄启用。
    """
    from ..db import query_one

    try:
        row = query_one("SELECT status FROM plugins WHERE id=?", (pid,))
    except Exception:
        return ""
    return str(row["status"]) if row and row["status"] else ""


def _retire_handle(pid: str, handle) -> None:
    """退役一个即将被替换的 handle：关连接、停线程池、解除事件订阅。

    必须在**加载新版本之前**调用：``_unsubscribe_all(pid)`` 会清掉该 pid 名下的
    全部订阅，放在加载之后会把新版本刚注册的订阅一并清掉（事件就再也不触发了）。

    只做资源回收，**不碰** ``sys.modules``：新旧版本的模块名完全一样
    （``essay_plug_<pid>.*``），清模块会把刚加载好的新模块删掉，
    表现为"升级后请求 500"。
    """
    if handle is None:
        return
    try:
        handle.ctx.close_db()
    except Exception:
        pass
    try:
        handle.ctx.jobs.shutdown()
    except Exception:
        pass
    try:
        from .host_api import _unsubscribe_all

        _unsubscribe_all(pid)
    except Exception:
        pass


def unload_plugin(app, registry, pid: str, purge_code: bool = True) -> None:
    """停止使用某插件：移出注册表并清理代码。"""
    handle = registry.remove(pid)
    _retire_handle(pid, handle)
    if handle is not None and purge_code:
        _purge_modules(handle.owned_modules)
    if purge_code:
        _purge_package(f"essay_plug_{pid}")


# ---------------- 安装 / 升级 / 回滚 / 卸载 ----------------

def _load_from(app, registry, pid: str, version: str, prev_version: str | None):
    """加载指定版本；失败时把旧版本重新装回注册表，保证"升级失败不影响现有服务"。"""
    try:
        return load_plugin(app, registry, pid, version)
    except PluginError:
        if prev_version and prev_version != version:
            try:
                load_plugin(app, registry, pid, prev_version)
            except PluginError:
                pass
        raise


def install(app, registry, zip_path: Path, filename: str = "",
            allow_downgrade: bool = False) -> dict:
    """安装或升级一个插件包（ZIP）。返回安装结果摘要。

    ``allow_downgrade=False`` 时，上传比当前版本低的包会被拒绝（避免老师
    误传旧包、界面还显示"升级成功"）。
    """
    app = _real_app(app)
    with _OP_LOCK:
        limit = int(app.config.get("PLUGIN_MAX_PACKAGE_BYTES") or MAX_PACKAGE_BYTES)
        staging = _staging_dir(app) / f"pkg_{os.getpid()}_{abs(hash(str(zip_path))) & 0xffffff:06x}"
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        warnings: list[str] = []
        created_version_dir = False
        loaded_ok = False
        backup: Path | None = None
        target: Path | None = None
        try:
            warnings += _extract_zip(zip_path, staging, limit_bytes=limit)
            code_dir = _find_package_root(staging)
            try:
                manifest = load_manifest_file(code_dir)
            except ManifestError as exc:
                raise PluginError(str(exc)) from exc

            problems = _check_requirements(manifest)
            if problems:
                raise PluginError("依赖不满足：" + "；".join(problems))

            pid = manifest.id
            prev_version = current_version(app, pid)
            change = compare_versions(manifest.version, prev_version)
            if change == "downgrade" and not allow_downgrade:
                raise DowngradeBlocked(
                    f"当前已安装 v{prev_version}，上传的是更低的 v{manifest.version}。"
                    "如果确实要降级，请勾选「允许降级」后重试"
                )

            target = _versions_dir(app, pid) / manifest.version
            target.parent.mkdir(parents=True, exist_ok=True)
            # 同版本重传：先把运行目录改名挪走，再把新代码放进来。
            # 直接 rmtree 正在使用的目录在 Windows 上会失败并留下新旧混杂的文件。
            if target.exists():
                backup = target.with_name(f".{target.name}.bak-{os.getpid()}")
                shutil.rmtree(backup, ignore_errors=True)
                os.replace(target, backup)
            # 必须在 copytree **之前**置位：copytree 中途失败（磁盘满、权限、被杀）时
            # target 是半成品，必须由下面的 except 清理掉；放在之后会漏清，
            # 坏版本留在 versions/ 里，界面看不见却能出现在"可回滚版本"清单中被点到。
            created_version_dir = True
            shutil.copytree(code_dir, target)

            # 插件自带的数据与日志目录不放进版本目录，避免升级时丢数据
            for extra in ("data", "logs"):
                (_plugin_dir(app, pid) / extra).mkdir(parents=True, exist_ok=True)

            prev_handle = registry.get(pid)
            # 停用中的插件只更新代码与 current.txt，**不加载**：否则升级/覆盖会
            # 把它悄悄启用，老师明确关掉的功能又自己跑起来了。
            was_disabled = _plugin_status(app, pid) == "disabled"
            handle = None
            if was_disabled:
                _retire_handle(pid, prev_handle)
            else:
                # 必须在加载新版本**之前**退役旧 handle：_unsubscribe_all(pid) 会清掉
                # 该 pid 名下全部订阅，放在加载之后会把新版本刚注册的订阅一并清掉。
                _retire_handle(pid, prev_handle)
                try:
                    handle = _load_from(app, registry, pid, manifest.version, prev_version)
                except PluginError:
                    # 新版本起不来：删掉新目录，恢复旧目录，旧版本继续服务
                    shutil.rmtree(target, ignore_errors=True)
                    created_version_dir = False
                    if backup is not None and backup.exists():
                        os.replace(backup, target)
                        backup = None
                    if prev_version:
                        # 同版本覆盖失败时，旧代码可能已被新加载过程清出 sys.modules，
                        # 这里从恢复后的目录重新加载一次，保证注册表里是"能跑的旧版本"。
                        try:
                            load_plugin(app, registry, pid, prev_version)
                        except PluginError:
                            pass
                    raise
            loaded_ok = True

            _set_current(app, pid, manifest.version)
            if not was_disabled:
                _emit("plugin.enabled", {"id": pid, "version": manifest.version})
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
                backup = None
            # 语义相等但写法不同的旧版本目录（1.0.0 vs 1.0）不再需要：留着会让
            # versions/ 下并存两个等价版本，回滚下拉里出现两个"不同版本"却内容一样，
            # 教师无法判断该切哪个。放在加载成功之后删，失败回滚时旧目录还在。
            if change == "same" and prev_version and prev_version != manifest.version:
                stale = _versions_dir(app, pid) / prev_version
                if stale != target and stale.is_dir():
                    shutil.rmtree(stale, ignore_errors=True)
            return {
                "ok": True,
                "manifest": manifest.to_dict(),
                "version": manifest.version,
                "previous_version": prev_version,
                # 兼容旧字段：初次安装与升级都为 True（界面用它显示"由 x 升级"）
                "upgraded": bool(prev_version) and change == "new",
                "change": change,          # initial / new / same / downgrade
                "downgraded": change == "downgrade",
                # 停用中的插件升级后仍是停用态；调用方要按这个值写 plugins.status
                "enabled": not was_disabled,
                "handle": handle,
                "warnings": warnings,
            }
        except Exception as exc:
            # 任何失败（不只是 PluginError）都要清理干净：坏版本留在 versions/ 里，
            # 界面看不见，却能出现在"可回滚版本"清单里被点到。
            # 非 PluginError（磁盘满、权限、copytree 中途被杀）以前完全不走清理，
            # 会留下半成品版本目录。
            # loaded_ok 之后才失败（_set_current / _emit 抛异常）时不能删 target：
            # 新版本已经加载进注册表，删掉代码目录会让运行中的插件延迟 import 失败。
            if not loaded_ok and created_version_dir and target is not None:
                shutil.rmtree(target, ignore_errors=True)
                created_version_dir = False
                if backup is not None and backup.exists():
                    # 同版本覆盖：把挪走的旧代码放回原位，别让插件变成"没有当前版本"
                    os.replace(backup, target)
                    backup = None
                try:
                    parent = target.parent
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                except OSError:
                    pass
            if isinstance(exc, PluginError):
                raise
            # 包装成 PluginError：非 PluginError（磁盘满、权限、copytree 中途被杀）以前
            # 会一路冒到 Flask 变成空白 500 页，老师完全看不到原因。带上异常类型名，
            # 既可读又便于排查；完整 traceback 记进应用日志。
            try:
                app.logger.exception("安装插件时发生非预期异常（已回滚）")
            except Exception:
                pass
            raise PluginError(
                f"安装失败（{type(exc).__name__}）：{exc}") from exc
        finally:
            if backup is not None and backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
            shutil.rmtree(staging, ignore_errors=True)


def set_enabled(app, registry, pid: str, enabled: bool) -> dict:
    """启用 / 停用插件。停用不删代码，重新启用即刻生效。"""
    app = _real_app(app)
    with _OP_LOCK:
        if enabled:
            handle = registry.get(pid)
            if handle is None:
                handle = load_plugin(app, registry, pid)
            _emit("plugin.enabled", {"id": pid, "version": handle.version})
            return {"ok": True, "enabled": True, "version": handle.version,
                    "manifest": handle.manifest.to_dict()}
        unload_plugin(app, registry, pid, purge_code=False)
        _emit("plugin.disabled", {"id": pid})
        return {"ok": True, "enabled": False}


def _emit(event: str, payload: dict) -> None:
    """派发平台事件（失败绝不影响主流程）。"""
    try:
        from .host_api import emit_event

        emit_event(event, payload)
    except Exception:
        pass


def rollback(app, registry, pid: str, version: str) -> dict:
    """回滚到指定历史版本。"""
    app = _real_app(app)
    with _OP_LOCK:
        if version not in list_versions(app, pid):
            raise PluginError(f"版本不存在：{version}")
        prev_version = current_version(app, pid)
        # 停用中的插件只切 current.txt，**不加载**：回滚不该把老师关掉的功能启用。
        was_disabled = _plugin_status(app, pid) == "disabled"
        if was_disabled:
            _retire_handle(pid, registry.get(pid))
            manifest = load_manifest_file(_versions_dir(app, pid) / version)
            _set_current(app, pid, version)
            return {"ok": True, "version": version, "manifest": manifest.to_dict(),
                    "enabled": False}
        # 必须在加载目标版本**之前**退役旧 handle（见 _retire_handle 的说明）
        _retire_handle(pid, registry.get(pid))
        handle = _load_from(app, registry, pid, version, prev_version)
        if handle.version != version:  # 加载失败已回到旧版本
            raise PluginError(f"v{version} 加载失败，仍在使用 v{prev_version}")
        _set_current(app, pid, version)
        _emit("plugin.enabled", {"id": pid, "version": version})
        return {"ok": True, "version": version, "manifest": handle.manifest.to_dict(),
                "enabled": True}


def uninstall(app, registry, pid: str, purge_data: bool = False) -> dict:
    """卸载插件：移出注册表并删除代码目录（数据可选保留）。"""
    app = _real_app(app)
    with _OP_LOCK:
        if not _plugin_dir(app, pid).exists():
            raise PluginError("插件未安装")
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
        "can_rollback": len(versions) > 1,
    }
    if handle:
        info.update(handle.to_dict())
    return info


def save_to_db(app, pid: str, manifest: dict, package_sha256: str, status: str,
               error: str = "") -> None:
    """把插件元数据写入主库 plugins 表（元数据，不含业务数据）。

    关键点：``manifest`` 为空字典时（停用、启动失败等场景**没有**manifest 可写）
    **不能**把已有的 name/version/manifest_json 覆盖成空 —— 否则列表页会变成
    "wrongbook / —"，老师完全认不出是哪个插件。
    """
    from ..db import execute

    app = _real_app(app)
    manifest = manifest or {}
    execute(
        "INSERT INTO plugins (id, name, version, author, description, manifest_json,"
        " package_sha256, status, exec_mode, error, installed_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,'inprocess',?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET"
        "   name = COALESCE(NULLIF(excluded.name,''), plugins.name),"
        "   version = COALESCE(NULLIF(excluded.version,''), plugins.version),"
        "   author = COALESCE(NULLIF(excluded.author,''), plugins.author),"
        "   description = COALESCE(NULLIF(excluded.description,''), plugins.description),"
        "   manifest_json = CASE WHEN excluded.manifest_json IN ('','{}')"
        "                        THEN plugins.manifest_json ELSE excluded.manifest_json END,"
        "   package_sha256 = COALESCE(NULLIF(excluded.package_sha256,''), plugins.package_sha256),"
        "   status = excluded.status, error = excluded.error, updated_at = excluded.updated_at",
        (pid, manifest.get("name", ""), manifest.get("version", ""),
         manifest.get("author", ""), manifest.get("description", ""), _json(manifest),
         package_sha256, status, error, now_iso(), now_iso()),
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
                # 保留原有 manifest 元数据：列表页还要靠它显示插件名
                meta = {}
                try:
                    import json
                    meta = json.loads(row["manifest_json"] or "{}")
                except (TypeError, ValueError):
                    meta = {}
                save_to_db(app, pid, meta, "", "error", f"启动加载失败：{exc}")
    return restored
