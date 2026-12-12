"""上传会话制（§5）：暂存 → 选权限 → 确认上传才入库；退出即丢弃。

暂存文件位于 data/tmp/<token>/，元数据在 data/tmp/<token>/meta.json。
不存在持久“已上传未发布”草稿；TTL 2h 兜底清理。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import zipfile
from datetime import timedelta

from .convert import enqueue
from .db import connect, execute, query, query_one, tx
from .utils import (
    EXT_TO_FMT, REJECT_EXT, ensure_dir, ext_of, fmt_of, human_size, new_id, now,
    now_iso, safe_join, title_of,
)

DEFAULT_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 2000
IGNORE_NAMES = {"__MACOSX", ".DS_Store", "Thumbs.db", "thumbs.db", "desktop.ini"}

# 上传会话 token 一律是 new_id()（uuid4.hex，32 位小写十六进制）。
# 白名单校验是路径拼接前的硬门槛：token=".." 曾导致 rmtree(data/tmp/..) 删掉整个 data/。
_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")


class UploadError(Exception):
    pass


# ---------------- 会话 ----------------

def _session_dir(cfg, token: str) -> str:
    if not _TOKEN_RE.match(token or ""):
        raise UploadError("无效的上传会话")
    # 双保险：结果必须仍在 TMP_DIR 之内
    return safe_join(cfg["TMP_DIR"], token)


def _meta_path(cfg, token: str) -> str:
    return os.path.join(_session_dir(cfg, token), "meta.json")


def create_session(app) -> str:
    token = new_id()
    cfg = app.config
    ensure_dir(_session_dir(cfg, token))
    ttl = int(cfg.get("UPLOAD_SESSION_TTL_HOURS", 2))
    with tx() as db:
        db.execute(
            "INSERT INTO upload_sessions (token, teacher_id, created_at, expires_at) VALUES (?,1,?,?)",
            (token, now_iso(), (now() + timedelta(hours=ttl)).strftime("%Y-%m-%d %H:%M:%S")),
        )
    _write_meta(cfg, token, {"items": [], "dirs": [], "token": token})
    return token


def get_session(app, token: str):
    row = query_one("SELECT * FROM upload_sessions WHERE token=?", (token,))
    if not row:
        return None
    if row["expires_at"] < now_iso() or not os.path.isdir(_session_dir(app.config, token)):
        abort(app, token)
        return None
    return row


def abort(app, token: str):
    # 非法 token 只清库记录，绝不拼路径（防路径穿越删除）
    if _TOKEN_RE.match(token or ""):
        shutil.rmtree(_session_dir(app.config, token), ignore_errors=True)
    execute("DELETE FROM upload_sessions WHERE token=?", (token,))


def _read_meta(cfg, token: str) -> dict:
    path = _meta_path(cfg, token)
    if not os.path.exists(path):
        return {"items": [], "dirs": []}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _write_meta(cfg, token: str, meta: dict):
    tmp = _meta_path(cfg, token) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    os.replace(tmp, _meta_path(cfg, token))


# ---------------- 大小限制 ----------------

def limit_for(fmt: str | None, app) -> int:
    cfg = app.config
    if fmt == "audio":
        return cfg["MAX_AUDIO_BYTES"]
    if fmt == "video":
        return cfg["MAX_VIDEO_BYTES"]
    return cfg["MAX_FILE_BYTES"]


def check_filename(name: str, size: int, app) -> str:
    """校验扩展名与大小；返回 fmt_key。不合格抛出 UploadError。"""
    ext = ext_of(name)
    if ext in REJECT_EXT:
        raise UploadError(REJECT_EXT[ext])
    fmt = EXT_TO_FMT.get(ext)
    if not fmt:
        raise UploadError(f"不支持的格式：{ext or '(无扩展名)'}")
    if size > limit_for(fmt, app):
        raise UploadError(f"文件过大：{name}（上限 {limit_for(fmt, app) // (1024 * 1024)}MB）")
    return fmt


# ---------------- 暂存 ----------------

def stage_direct_file(app, token: str, file_storage, match_fn=None) -> dict:
    cfg = app.config
    name = os.path.basename(file_storage.filename or "unnamed")
    if name.lower().endswith(".zip"):
        return stage_zip(app, token, file_storage, match_fn)

    # 先落盘到临时位置以获取真实大小
    tmp_path = safe_join(_session_dir(cfg, token), "_incoming_" + new_id())
    # 直传文件按格式上限拦（不是 ZIP 上限）；未知扩展名先按 MAX_FILE_BYTES 兜底，
    # 不合格由后面的 check_filename 正式拒绝
    early_limit = limit_for(fmt_of(name), app)
    size = 0
    with open(tmp_path, "wb") as out:
        while True:
            chunk = file_storage.stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > early_limit:
                out.close()
                os.remove(tmp_path)
                raise UploadError(f"文件超出上限（最大 {human_size(early_limit)}）")
            out.write(chunk)

    try:
        fmt = check_filename(name, size, app)
    except UploadError:
        os.remove(tmp_path)
        raise

    item_id = new_id()
    stored = item_id + ext_of(name)
    final = safe_join(_session_dir(cfg, token), stored)
    os.replace(tmp_path, final)

    item = {
        "id": item_id,
        "orig_name": name,
        "title": title_of(name),
        "rel_dir": "",
        "stored": stored,
        "size": size,
        "ext": ext_of(name),
        "fmt_key": fmt,
        "from_zip": None,
    }
    if match_fn:
        item.update(match_fn(name))
    meta = _read_meta(cfg, token)
    meta["items"].append(item)
    _write_meta(cfg, token, meta)
    return item


def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    raw_name = info.filename
    if info.flag_bits & 0x800:
        return raw_name
    try:
        raw = raw_name.encode("cp437")
    except UnicodeEncodeError:
        return raw_name
    for enc in ("gbk", "gb18030", "utf-8", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_name


def stage_zip(app, token: str, file_storage, match_fn=None) -> dict:
    cfg = app.config
    zip_tmp = safe_join(_session_dir(cfg, token), "_zip_" + new_id() + ".zip")
    size = 0
    with open(zip_tmp, "wb") as out:
        while True:
            chunk = file_storage.stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > cfg["MAX_ZIP_BYTES"]:
                out.close()
                os.remove(zip_tmp)
                raise UploadError(f"ZIP 超出上限（最大 {human_size(cfg['MAX_ZIP_BYTES'])}）")
            out.write(chunk)

    items, dirs, skipped = [], [], []
    batch = new_id()[:8]
    try:
        with zipfile.ZipFile(zip_tmp) as zf:
            infos = zf.infolist()
            max_entries = int(cfg.get("ZIP_MAX_ENTRIES") or DEFAULT_MAX_ENTRIES)
            max_total = int(cfg.get("ZIP_MAX_TOTAL_BYTES") or DEFAULT_MAX_TOTAL_BYTES)
            if len(infos) > max_entries:
                raise UploadError(f"ZIP 条目过多（{len(infos)} > {max_entries}），已拒绝")
            total = sum(i.file_size for i in infos)
            if total > max_total:
                raise UploadError(
                    f"ZIP 解压后总大小超过 {max_total // (1024 * 1024)}MB，已拒绝"
                )
            for info in infos:
                name = _decode_zip_name(info)
                parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
                if not parts:
                    continue
                if any(p in IGNORE_NAMES for p in parts) or any(
                        p.startswith(".") and p != ".." for p in parts):
                    continue
                if name.startswith("/") or ".." in parts:
                    skipped.append({"name": name, "reason": "非法路径（zip-slip）"})
                    continue
                if info.is_dir():
                    dirs.append("/".join(parts))
                    continue
                ext = ext_of(parts[-1])
                if ext == ".zip":
                    skipped.append({"name": name, "reason": "嵌套 ZIP 不支持，请解压后重新上传"})
                    continue
                if ext in REJECT_EXT:
                    skipped.append({"name": name, "reason": REJECT_EXT[ext]})
                    continue
                fmt = EXT_TO_FMT.get(ext)
                if not fmt:
                    skipped.append({"name": name, "reason": f"不支持的格式 {ext}"})
                    continue
                if info.file_size > limit_for(fmt, app):
                    skipped.append({"name": name, "reason": "单文件超出格式上限"})
                    continue
                item_id = new_id()
                stored = f"{batch}_{item_id}{ext}"
                target = safe_join(_session_dir(cfg, token), stored)
                with zf.open(info) as src, open(target, "wb") as dst:
                    written = 0
                    while True:
                        chunk = src.read(1024 * 512)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > limit_for(fmt, app):
                            raise UploadError(f"解压超出上限：{parts[-1]}")
                        dst.write(chunk)
                item = {
                    "id": item_id,
                    "orig_name": parts[-1],
                    "title": title_of(parts[-1]),
                    "rel_dir": "/".join(parts[:-1]),
                    "stored": stored,
                    "size": info.file_size,
                    "ext": ext,
                    "fmt_key": fmt,
                    "from_zip": os.path.basename(file_storage.filename or "ZIP"),
                }
                if match_fn:
                    item.update(match_fn(parts[-1]))
                items.append(item)
    finally:
        if os.path.exists(zip_tmp):
            os.remove(zip_tmp)

    meta = _read_meta(cfg, token)
    meta["items"].extend(items)
    meta["dirs"] = sorted(set(meta.get("dirs", [])) | set(dirs))
    _write_meta(cfg, token, meta)
    return {"zip": True, "items": items, "skipped": skipped, "dirs": dirs}


def list_items(app, token: str) -> list[dict]:
    return _read_meta(app.config, token)["items"]


def remove_item(app, token: str, item_id: str):
    cfg = app.config
    meta = _read_meta(cfg, token)
    keep = []
    for it in meta["items"]:
        if it["id"] == item_id:
            path = safe_join(_session_dir(cfg, token), it["stored"])
            if os.path.exists(path):
                os.remove(path)
        else:
            keep.append(it)
    meta["items"] = keep
    _write_meta(cfg, token, meta)


# ---------------- 确认上传 ----------------

def _ensure_folder_chain(db, path_parts: list[str], cache: dict) -> int | None:
    parent = None
    key = ""
    for part in path_parts:
        key = key + "/" + part if key else part
        if key in cache:
            parent = cache[key]
            continue
        row = db.execute(
            "SELECT id FROM folders WHERE name=? AND IFNULL(parent_id,0)=IFNULL(?,0)", (part, parent)
        ).fetchone()
        if row:
            parent = row["id"]
        else:
            cur = db.execute(
                "INSERT INTO folders (parent_id, name, sort, created_at) VALUES (?,?,0,?)",
                (parent, part, now_iso()),
            )
            parent = cur.lastrowid
        cache[key] = parent
    return parent


def _checked_scope(raw) -> dict:
    """校验并规范化权限：类型白名单 + 目标存在性（防非法值/幽灵目标落库）。"""
    from .visibility import scope_target_error

    scope = raw if isinstance(raw, dict) else {}
    stype = str(scope.get("type") or "none")
    ids = [str(i) for i in (scope.get("ids") or []) if str(i).strip()]
    err = scope_target_error(stype, ids)
    if err:
        raise UploadError(err)
    return {"type": stype, "ids": ids}


def confirm(app, token: str, options: dict) -> dict:
    """options: {mode, scope:{type, ids[]}, folder_id, per_item:{id:{scope:{...}, folder_id}}}"""
    cfg = app.config
    meta = _read_meta(cfg, token)
    items = meta.get("items") or []
    if not items:
        raise UploadError("暂存列表为空，请先添加文件")

    default_scope = _checked_scope(options.get("scope") or {"type": "none", "ids": []})
    default_folder = options.get("folder_id")
    per_item = options.get("per_item") or {}
    # 逐文件覆盖的 scope 也必须在写库前校验（库里没有外键，幽灵目标不会自己报错）
    for override in per_item.values():
        if isinstance(override, dict) and override.get("scope"):
            _checked_scope(override["scope"])
    folder_cache: dict = {}
    # 一次 confirm 会话 = 一次上传批次；同批入库的文件共用一个 batch_id，
    # 供教师端把同批个人批改报告聚合为可折叠分组（不新增上传流程）。
    batch_id = new_id()[:10]
    published = 0
    teacher_only = 0
    pending = 0
    created = []
    # 已搬进 FILES_DIR 的 (src, dest)；事务失败时整体搬回暂存区，避免文件蒸发
    moved: list[tuple[str, str]] = []

    try:
        with tx() as db:
            for it in items:
                src = safe_join(_session_dir(cfg, token), it["stored"])
                if not os.path.exists(src):
                    continue
                fid = new_id()
                dest = safe_join(cfg["FILES_DIR"], fid + (it["ext"] or ""))
                shutil.move(src, dest)
                moved.append((src, dest))

                scope = dict(default_scope)
                folder_id = default_folder
                override = per_item.get(it["id"]) or {}
                if override.get("scope"):
                    scope = override["scope"]
                if "folder_id" in override:
                    folder_id = override["folder_id"]

                # 子目录自动映射为多级文件夹（未显式指定文件夹时）
                if it.get("rel_dir") and not folder_id:
                    folder_id = _ensure_folder_chain(db, it["rel_dir"].split("/"), folder_cache)

                status = it.get("match_status") or "unmatched"
                auto_sid = it.get("student_id")
                bound = None
                scope_type = scope.get("type") or "none"
                targets = [str(t) for t in (scope.get("ids") or [])]

                # 「自动识别」模式：识别到人 → 一位同学（§15）；未解决 → 仅教师·待处理（§17）
                # 只有逐文件覆盖（应用到选中）才改变这一默认，避免把学生个人报告误发给全班
                explicit_scope = bool(override.get("scope"))
                if options.get("mode") == "auto" and status == "matched" and not explicit_scope:
                    scope_type, bound, targets = "single", auto_sid, []
                elif options.get("mode") == "auto" and status != "matched" and not explicit_scope:
                    scope_type, bound, targets = "none", None, []
                if scope_type != "single":
                    bound = None
                if scope_type == "single":
                    bound = bound or (targets[0] if targets else None)
                    targets = []

                is_teacher_only = scope_type == "none"
                db.execute(
                    """INSERT INTO files (id, kind, title, orig_name, ext, fmt_key, size, storage_path,
                            preview_path, preview_status, folder_id, scope_type, bound_student_id, status,
                            sent_at, confirmed_at, note_body, match_status, auto_student_id, batch_id,
                            orig_name_snapshot, created_at)
                       VALUES (?,?,?,?,?,?,?,?,NULL,?,?,?,?,'published',?,?,NULL,?,?,?,?,?)""",
                    (
                        fid, "file", it["title"], it["orig_name"], it["ext"], it["fmt_key"], it["size"],
                        dest,
                        "pending" if it["fmt_key"] in ("word", "ppt", "excel", "video") else "none",
                        folder_id, scope_type, bound, now_iso(), now_iso(),
                        status, auto_sid, batch_id, it["orig_name"], now_iso(),
                    ),
                )
                for t in targets:
                    db.execute(
                        "INSERT OR IGNORE INTO file_scope_targets (file_id, target_type, target_id) VALUES (?,?,?)",
                        (fid, "class" if scope_type in ("class", "multi_class") else
                         ("group" if scope_type == "group" else "student"), t),
                    )
                created.append({"id": fid, "fmt_key": it["fmt_key"], "scope_type": scope_type,
                                "title": it["title"]})
                if is_teacher_only:
                    teacher_only += 1
                    if status != "matched":
                        pending += 1
                else:
                    published += 1

            db.execute("DELETE FROM upload_sessions WHERE token=?", (token,))
    except Exception:
        # 补偿：DB 回滚时把已 move 的文件搬回暂存区，避免“既不在库也不在暂存”的蒸发
        for src, dest in reversed(moved):
            try:
                if os.path.exists(dest):
                    shutil.move(dest, src)
            except OSError:
                pass
        raise

    for c in created:
        if c["fmt_key"] in ("word", "ppt"):
            enqueue(c["id"], "pdf")
        elif c["fmt_key"] == "excel":
            enqueue(c["id"], "sheet")
        elif c["fmt_key"] == "video":
            enqueue(c["id"], "video")

    shutil.rmtree(_session_dir(cfg, token), ignore_errors=True)

    # 平台事件：插件可以用 ctx.on("file.uploaded", ...) 订阅（异步、不阻塞上传）
    try:
        from .plugins.host_api import emit_event

        for c in created:
            emit_event("file.uploaded", {
                "file_id": c["id"], "title": c.get("title", ""),
                "fmt_key": c["fmt_key"], "scope_type": c["scope_type"],
            })
    except Exception:
        pass

    return {"published": published, "teacher_only": teacher_only, "pending": pending,
            "teacher_kept": max(0, teacher_only - pending), "total": len(created)}


# ---------------- TTL 清理 ----------------

def sweep_expired(app) -> int:
    removed = 0
    db = connect(app.config["DB_PATH"])
    try:
        rows = db.execute("SELECT token FROM upload_sessions WHERE expires_at < ?", (now_iso(),)).fetchall()
        for r in rows:
            shutil.rmtree(_session_dir(app.config, r["token"]), ignore_errors=True)
            db.execute("DELETE FROM upload_sessions WHERE token=?", (r["token"],))
            removed += 1
        # 兜底：删除没有会话记录的孤立暂存目录（且超过 TTL）
        root = app.config["TMP_DIR"]
        if os.path.isdir(root):
            alive = {r["token"] for r in db.execute("SELECT token FROM upload_sessions").fetchall()}
            cutoff = (now() - timedelta(hours=int(app.config.get("UPLOAD_SESSION_TTL_HOURS", 2)))).timestamp()
            for name in os.listdir(root):
                full = os.path.join(root, name)
                if name in alive or not os.path.isdir(full):
                    continue
                try:
                    if os.path.getmtime(full) < cutoff:
                        shutil.rmtree(full, ignore_errors=True)
                        removed += 1
                except OSError:
                    pass
    finally:
        db.close()
    return removed


def sweep_nonces(app) -> int:
    db = connect(app.config["DB_PATH"])
    try:
        cutoff = (now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        cur = db.execute("DELETE FROM sso_nonces WHERE used_at < ?", (cutoff,))
        return cur.rowcount or 0
    finally:
        db.close()
