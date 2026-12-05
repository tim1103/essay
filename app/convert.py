"""LibreOffice 无头转换队列（2 并发 / 单任务 120s / 失败重试 1 次）+ Excel 表格产物。"""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import tempfile
import threading
import traceback
from pathlib import Path

from .db import connect
from .previewers import excel_to_sheets, sheets_to_html
from .utils import ensure_dir, now_iso

_JOB_QUEUE: "queue.Queue[tuple]" = queue.Queue()
_STARTED = False
_LOCK = threading.Lock()
_APP = None


def _log(msg: str):
    print(f"[convert] {msg}", flush=True)


def enqueue(file_id: str, kind: str):
    _JOB_QUEUE.put((file_id, kind))


# 平板浏览器普遍不支持的编码（学生端 H.265 卡顿的根源），需要转成 H.264
NEED_TRANSCODE = {"hevc", "h265", "vp9", "mpeg2video", "mpeg4", "wmv3", "vc1", "h266", "av1"}


def _probe_video_codec(path: str, cfg) -> str:
    """用 ffprobe 探测视频第一路流的编码名；探测失败返回 unknown。"""
    ffprobe = cfg.get("FFPROBE_PATH") or "ffprobe"
    cmd = [ffprobe, "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=codec_name", "-of", "json", path]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except FileNotFoundError:
        return "unknown"
    except Exception:
        return "unknown"
    if proc.returncode != 0:
        return "unknown"
    try:
        import json as _json

        info = _json.loads(proc.stdout.decode("utf-8", "replace"))
        return (info.get("streams") or [{}])[0].get("codec_name", "unknown")
    except Exception:
        return "unknown"


def _transcode_to_h264(src: str, outdir: str, cfg) -> str:
    """把任意视频转成 H.264 + AAC 的 MP4（平板兼容、可硬解）。

    优先 libx264（crf 质量）；若 ffmpeg 未编译该编码器，则回退到 ffmpeg
    自带/硬件的 h264 编码器（不传 crf/preset，使用编码器默认码控）。
    """
    ffmpeg = cfg.get("FFMPEG_PATH") or "ffmpeg"
    timeout = max(900, int(cfg.get("CONVERT_TIMEOUT", 120)) * 10)
    ensure_dir(outdir)
    out = os.path.join(outdir, "h264.mp4")
    last_err = ""
    attempts = [
        ["-c:v", "libx264", "-preset", "medium", "-crf", "23"],
        ["-c:v", "h264"],
    ]
    for vopts in attempts:
        cmd = [ffmpeg, "-y", "-i", src] + vopts + [
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "128k",
            out,
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except FileNotFoundError:
            raise
        except Exception as exc:  # pragma: no cover
            last_err = f"{type(exc).__name__}: {exc}"
            continue
        if proc.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
            return out
        last_err = (proc.stderr or b"").decode("utf-8", "replace")[-400:]
    raise RuntimeError("视频转码失败：" + (last_err or "未知错误"))


def _handle_video(db, row, outdir: str):
    """视频预处理：H.264 直接可用；H.265 等自动转码；失败回退原文件。"""
    codec = _probe_video_codec(row["storage_path"], _APP.config)
    _log(f"视频编码探测 file={os.path.basename(row['storage_path'])} codec={codec}")
    if codec == "h264":
        # 已是兼容编码，无需转码（status=none → 学生端直接播原文件）
        _set_status(db, row["id"], "none")
        return
    try:
        out = _transcode_to_h264(row["storage_path"], outdir, _APP.config)
        _set_status(db, row["id"], "ready", out)
        _log(f"视频转码完成 file={os.path.basename(row['storage_path'])}")
    except FileNotFoundError:
        _log("未找到 ffmpeg，视频无法自动转码，回退原文件播放")
        _set_status(db, row["id"], "none")
    except Exception as exc:
        _log("视频转码失败，回退原文件播放: " + str(exc))
        _set_status(db, row["id"], "none")


def _set_status(db, file_id, status, preview_path=None, error=None):
    db.execute(
        "UPDATE files SET preview_status=?, preview_path=COALESCE(?, preview_path), preview_error=? WHERE id=?",
        (status, preview_path, (error or "")[:800] or None, file_id),
    )
    # 平台事件：转换完成（含视频转码 / 判定无需转换），插件可订阅后做后续处理
    if status in ("ready", "none"):
        try:
            from .plugins.host_api import emit_event

            emit_event("file.converted", {"file_id": file_id, "status": status})
        except Exception:
            pass


def _soffice_to_pdf(src: str, outdir: str, cfg) -> str:
    """转 PDF。

    每个任务用**独立的 LibreOffice 用户配置目录**（-env:UserInstallation）：
    同一配置目录被两个 soffice 进程同时打开时会互相锁死（表现为「转换超时」或
    「soffice.bin already running」）；以 Windows 服务（LocalSystem）运行时更是
    拿不到用户目录，第一次转换就会失败。临时目录用完即删。
    """
    soffice = cfg.get("SOFFICE_PATH") or "soffice"
    timeout = int(cfg.get("CONVERT_TIMEOUT", 120))
    ensure_dir(outdir)
    profile = tempfile.mkdtemp(prefix="lo_profile_")
    profile_uri = Path(profile).resolve().as_uri()
    cmd = [soffice, f"-env:UserInstallation={profile_uri}",
           "--headless", "--norestore", "--nolockcheck", "--nodefault",
           "--convert-to", "pdf", "--outdir", outdir, src]
    last_err = ""
    attempts = int(cfg.get("CONVERT_RETRY", 1)) + 1
    try:
        for i in range(attempts):
            try:
                proc = subprocess.run(
                    cmd, capture_output=True, timeout=timeout,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
                if proc.returncode == 0:
                    stem = os.path.splitext(os.path.basename(src))[0]
                    out = os.path.join(outdir, stem + ".pdf")
                    if os.path.exists(out) and os.path.getsize(out) > 0:
                        return out
                    last_err = "转换产物为空（源文件可能是空的或已损坏）"
                else:
                    last_err = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace")[:400]
            except subprocess.TimeoutExpired:
                last_err = f"转换超时（{timeout}s）"
            except FileNotFoundError:
                last_err = "未找到 LibreOffice（soffice），请检查 config.ini 的 soffice_path"
                break
            except Exception as exc:  # pragma: no cover
                last_err = f"{type(exc).__name__}: {exc}"
            _log(f"第 {i + 1} 次转换失败 file={os.path.basename(src)} err={last_err}")
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    raise RuntimeError(last_err or "转换失败")


def _handle(job):
    file_id, kind = job
    db = connect(_APP.config["DB_PATH"])
    try:
        row = db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if row is None:
            return
        outdir = ensure_dir(os.path.join(_APP.config["PREVIEW_DIR"], file_id))
        if kind == "sheet":
            sheets = excel_to_sheets(row["storage_path"], row["ext"] or ".xlsx")
            out = os.path.join(outdir, "sheet.html")
            with open(out, "w", encoding="utf-8") as f:
                f.write(sheets_to_html(sheets))
            _set_status(db, file_id, "ready", out)
            return
        if kind == "video":
            _handle_video(db, row, outdir)
            return
        out = _soffice_to_pdf(row["storage_path"], outdir, _APP.config)
        _set_status(db, file_id, "ready", out)
    except Exception as exc:
        _log("转换失败: " + traceback.format_exc(limit=3))
        try:
            _set_status(db, file_id, "failed", None, str(exc))
        except Exception:
            pass
    finally:
        db.close()


def _worker():
    while True:
        job = _JOB_QUEUE.get()
        try:
            if job is None:
                return
            _handle(job)
        except Exception:  # pragma: no cover
            _log("worker 异常: " + traceback.format_exc(limit=3))
        finally:
            _JOB_QUEUE.task_done()


def pending_count() -> int:
    return _JOB_QUEUE.qsize()


def requeue_pending(app):
    """启动自检：把上次进程退出时未完成的转换重新排队。"""
    db = connect(app.config["DB_PATH"])
    try:
        rows = db.execute(
            "SELECT id, fmt_key FROM files WHERE status='published' AND preview_status='pending'"
        ).fetchall()
        for r in rows:
            kind = "sheet" if r["fmt_key"] == "excel" else ("video" if r["fmt_key"] == "video" else "pdf")
            enqueue(r["id"], kind)
    finally:
        db.close()


def init_app(app):
    global _STARTED, _APP
    _APP = app
    with _LOCK:
        if _STARTED:
            return
        for _ in range(int(app.config.get("CONVERT_WORKERS", 2))):
            threading.Thread(target=_worker, name="convert-worker", daemon=True).start()
        _STARTED = True
    requeue_pending(app)


def cleanup_preview(file_id: str):
    path = os.path.join(_APP.config["PREVIEW_DIR"], file_id) if _APP else None
    if path and os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
