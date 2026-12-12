"""配置装载：config.ini 优先，缺失项使用默认值。"""
from __future__ import annotations

import configparser
import json
import os
import secrets
import stat

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MB = 1024 * 1024
GB = 1024 * MB


def _bool(v, default=False) -> bool:
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on", "是")


def _int(v, default: int) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def normalize_base_path(value) -> str:
    """把用户填的子路径规范成 "" 或 "/battle" 这种形式。

    接受 "battle"、"/battle"、"/battle/"、" /Battle " 等写法；空值与 "/" 都视为根路径。
    """
    p = str(value or "").strip()
    if not p or p == "/":
        return ""
    if not p.startswith("/"):
        p = "/" + p
    p = "/" + p.strip("/")
    return "" if p == "/" else p


def _persistent_secret(data_dir: str, key: str, nbytes: int) -> str:
    """读取或生成持久化密钥（data/secret.key，0600）。

    以前未配置 secret_key / sso_secret 时每次启动都随机生成，重启后全部会话
    与已发出的 SSO 链接立即失效。首次生成后落盘，之后的启动复用同一份。
    """
    path = os.path.join(data_dir, "secret.key")
    data: dict = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    value = data.get(key)
    if isinstance(value, str) and value:
        return value

    value = secrets.token_urlsafe(nbytes)
    data[key] = value
    try:
        os.makedirs(data_dir, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
    except OSError:
        pass
    return value


def load_config(ini_path: str | None = None) -> dict:
    ini_path = ini_path or os.environ.get("ESSAY_CONFIG") or os.path.join(BASE_DIR, "config.ini")
    cp = configparser.ConfigParser()
    if os.path.exists(ini_path):
        cp.read(ini_path, encoding="utf-8")

    def get(section: str, key: str, default=None):
        return cp.get(section, key, fallback=default)

    data_dir = get("storage", "data_dir", os.path.join(BASE_DIR, "data"))
    data_dir = os.path.abspath(os.path.expanduser(data_dir))

    secret = get("security", "secret_key", "")
    # 占位串（config.ini.example 里的 change-me* ）绝不能当真密钥启用
    if not secret or secret.startswith("change-me"):
        secret = _persistent_secret(data_dir, "secret_key", 32)

    sso_secret = get("security", "sso_secret", "") or ""
    if not sso_secret or sso_secret.startswith("change-me"):
        sso_secret = _persistent_secret(data_dir, "sso_secret", 24)

    cfg = {
        "BASE_DIR": BASE_DIR,
        "CONFIG_PATH": ini_path,
        "DATA_DIR": data_dir,
        "FILES_DIR": os.path.join(data_dir, "files"),
        "PREVIEW_DIR": os.path.join(data_dir, "preview"),
        "TMP_DIR": os.path.join(data_dir, "tmp"),
        "DB_DIR": os.path.join(data_dir, "db"),
        "LOG_DIR": os.path.join(BASE_DIR, "logs"),
        "DB_PATH": os.path.join(data_dir, "db", "platform.sqlite3"),

        "SECRET_KEY": secret,
        "SSO_SECRET": sso_secret,
        "SESSION_DAYS": _int(get("security", "session_days", 30), 30),
        "LOGIN_MAX_FAIL": _int(get("security", "login_max_fail", 5), 5),
        "LOGIN_LOCK_SECONDS": _int(get("security", "login_lock_seconds", 60), 60),

        "HOST": get("server", "host", "0.0.0.0"),
        "PORT": _int(get("server", "port", 8000), 8000),
        "BASE_PATH": normalize_base_path(get("server", "base_path", "")),

        "MAX_FILE_BYTES": _int(get("limits", "max_file_mb", 50), 50) * MB,
        "MAX_AUDIO_BYTES": _int(get("limits", "max_audio_mb", 500), 500) * MB,
        "MAX_VIDEO_BYTES": _int(get("limits", "max_video_mb", 1024), 1024) * MB,
        "MAX_ZIP_BYTES": _int(get("limits", "max_zip_mb", 1024), 1024) * MB,
        "ZIP_MAX_TOTAL_BYTES": _int(get("limits", "zip_max_total_mb", 2048), 2048) * MB,
        "ZIP_MAX_ENTRIES": _int(get("limits", "zip_max_entries", 2000), 2000),

        "UPLOAD_SESSION_TTL_HOURS": _int(get("upload", "session_ttl_hours", 2), 2),

        "SOFFICE_PATH": get("convert", "soffice_path", "soffice"),
        "FFMPEG_PATH": get("convert", "ffmpeg_path", "ffmpeg"),
        "FFPROBE_PATH": get("convert", "ffprobe_path", "ffprobe"),
        "CONVERT_WORKERS": _int(get("convert", "workers", 2), 2),
        "CONVERT_TIMEOUT": _int(get("convert", "timeout_seconds", 120), 120),
        "CONVERT_RETRY": _int(get("convert", "retry", 1), 1),

        # 请求体上限要覆盖最大的那类单文件/ZIP，否则更大的 max_video_mb 会永远 413
        "MAX_CONTENT_LENGTH": max(
            _int(get("limits", "max_file_mb", 50), 50),
            _int(get("limits", "max_audio_mb", 500), 500),
            _int(get("limits", "max_video_mb", 1024), 1024),
            _int(get("limits", "max_zip_mb", 1024), 1024),
        ) * MB + 16 * MB,
        "JSON_AS_ASCII": False,

        # ---- 插件 ----
        "PLUGIN_DIR": os.path.join(data_dir, "plugins"),
        "PLUGIN_ENABLED": _bool(get("plugin", "enabled", True), True),
        "PLUGIN_MAX_PACKAGE_MB": _int(get("plugin", "max_package_mb", 50), 50),
        "PLUGIN_MAX_PACKAGE_BYTES": _int(get("plugin", "max_package_mb", 50), 50) * MB,
        # 插件请求体上限（超过直接 413，不再"吞掉 body 变 400"）
        "PLUGIN_MAX_BODY_BYTES": _int(get("plugin", "max_body_mb", 8), 8) * MB,
        # 插件排障模式：ctx.debug() 返回请求快照
        "PLUGIN_DEBUG": _bool(get("plugin", "debug", False), False),
    }
    os.makedirs(cfg["DB_DIR"], exist_ok=True)
    return cfg
