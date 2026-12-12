"""平台 AI 服务：统一保管 AI 服务商的「API 地址 + KEY」，供平台功能与插件共用。

设计要点：
1. **凭据只有一份**，全局生效：教师端填一次，平台所有功能与所有插件都能取用；
2. **KEY 不落明文**：用 Fernet 加密后存主库，主密钥单独放 data/db/ai_keyring.key
   （0600）。与 config.ini 的 secret_key 解耦 —— 改 secret_key 不会让已配置的
   KEY 解不开，也不把两处密钥绑死在一起。
3. **插件拿到的是原始凭据**（地址 + KEY），由插件自己与 AI 服务商交互
   （宿主不代转请求、不代管协议）；取用需在 manifest 声明权限 `ai.use`，
   每次取用写审计。
4. 平台侧功能用同一份凭据调 `chat()`（OpenAI 兼容的 chat/completions）。

诚实说明威胁模型：这是「内网单机部署」下的 at-rest 保护 —— 主密钥文件与
数据库同处 data 目录、权限 0600，能防的是「只拷走 .sqlite3 文件」「误把
明文 KEY 打进日志或截图」，防不了拿到整台机器 root 的人。它不是 HSM。
"""
from __future__ import annotations

import json
import os
import stat
import urllib.error
import urllib.request
from pathlib import Path

from .db import execute, query
from .utils import now_iso

# 允许的 API 协议：插件拿着地址自己去请求，scheme 必须收紧，
# 否则 file:// 之类会被插件拿来读本地文件。
ALLOWED_SCHEMES = ("http", "https")

DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 300
MAX_MODEL_LEN = 80
MAX_BASE_LEN = 300


# ---------------- 加密主密钥（keyring） ----------------

def keyring_path(data_dir: str) -> Path:
    return Path(data_dir) / "db" / "ai_keyring.key"


def _load_fernet(data_dir: str):
    """取（必要时生成）Fernet 实例。缺 cryptography 时返回 None。"""
    try:
        from cryptography.fernet import Fernet
    except ImportError:  # pragma: no cover - 依赖缺失时的降级路径
        return None

    path = keyring_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".key.tmp")

    def _unlink(p):
        try:
            os.unlink(str(p))
        except OSError:
            pass

    if path.exists():
        # 上次异常退出可能留下 .key.tmp；主密钥已存在时直接清掉，避免永久 500
        _unlink(tmp)
    else:
        try:
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # 残留的临时文件（O_EXCL 在 try 外会让之后每次启动都 500）：删掉重试一次
            _unlink(tmp)
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(Fernet.generate_key())
        except Exception:
            _unlink(tmp)
            raise
        try:
            os.replace(str(tmp), str(path))
        except OSError:
            _unlink(tmp)
            raise
    try:
        os.chmod(str(path), stat.S_IRUSR | stat.S_IWUSR)
    except OSError:  # pragma: no cover - Windows 上 chmod 语义有限
        pass
    try:
        return Fernet(path.read_bytes().strip())
    except Exception:
        return None


def _encrypt_key(data_dir: str, plain: str) -> str:
    fernet = _load_fernet(data_dir)
    if fernet is None:
        raise RuntimeError(
            "缺少 cryptography 依赖，无法安全保存 API KEY。"
            "请先执行：pip install cryptography"
        )
    return fernet.encrypt(plain.encode("utf-8")).decode("ascii")


def _decrypt_key(data_dir: str, blob: str) -> str:
    if not blob:
        return ""
    fernet = _load_fernet(data_dir)
    if fernet is None:
        return ""
    try:
        return fernet.decrypt(blob.encode("ascii")).decode("utf-8")
    except Exception:
        # 密钥换过 / keyring 丢失 / 数据损坏 —— 一律当作「没有 KEY」，
        # 不把解密异常抛到请求层（教师看到的是"未配置"，而不是 500）。
        return ""


# ---------------- 地址规范化 ----------------

def normalize_api_base(raw: str) -> str:
    """校验并规范化 API 地址。

    只放行 http/https（插件会拿着这个地址自己发请求），去掉末尾斜杠，
    限长 300。返回规范化后的地址；不合法时抛 ValueError。
    """
    s = str(raw or "").strip()
    if not s:
        raise ValueError("API 地址不能为空")
    if len(s) > MAX_BASE_LEN:
        raise ValueError(f"API 地址过长（最多 {MAX_BASE_LEN} 字）")
    lowered = s.lower()
    if not lowered.startswith(("http://", "https://")):
        raise ValueError("API 地址必须以 http:// 或 https:// 开头")
    scheme = lowered.split("://", 1)[0]
    if scheme not in ALLOWED_SCHEMES:
        raise ValueError("API 地址协议不受支持")
    if any(ch in s for ch in ("\n", "\r", "\t", " ")):
        raise ValueError("API 地址不能含空白字符")
    # 去掉末尾斜杠，但保留 /v1 这类路径前缀
    return s.rstrip("/")


def mask_key(key: str) -> str:
    """给界面用：只露末尾 4 位。"""
    k = str(key or "")
    if not k:
        return ""
    if len(k) <= 8:
        return "•" * len(k)
    return f"{k[:3]}…{k[-4:]}"


# ---------------- 读取 / 写入 ----------------

def _row(conn=None):
    rows = query("SELECT * FROM ai_settings WHERE id=1", conn=conn)
    return rows[0] if rows else None


def _defaults() -> dict:
    return {
        "api_base": "", "api_key": "", "model": "", "timeout": DEFAULT_TIMEOUT,
        "enabled": False, "updated_at": "", "updated_by": "", "has_key": False,
    }


def get_config(data_dir: str, conn=None) -> dict:
    """读配置（**含明文 KEY**）。仅供服务端内部使用，勿直接回给浏览器。"""
    row = _row(conn)
    if row is None:
        return _defaults()
    key = _decrypt_key(data_dir, row["api_key_enc"])
    return {
        "api_base": row["api_base"] or "",
        "api_key": key,
        "model": row["model"] or "",
        "timeout": int(row["timeout"] or DEFAULT_TIMEOUT),
        "enabled": bool(row["enabled"]),
        "updated_at": row["updated_at"] or "",
        "updated_by": row["updated_by"] or "",
        "has_key": bool(key),
    }


def get_public_config(data_dir: str, conn=None) -> dict:
    """读配置（**不含明文 KEY**）。给教师端界面 / 插件查询用。"""
    cfg = get_config(data_dir, conn)
    key = cfg.pop("api_key", "")
    cfg["key_masked"] = mask_key(key)
    cfg["has_key"] = bool(key)
    return cfg


def save_config(*, api_base: str, api_key: str = "", model: str = "", timeout: int = 0,
                enabled: bool = False, data_dir: str, actor: str = "", conn=None) -> dict:
    """保存配置。

    `api_key` 留空表示「保持原 KEY 不变」（界面不回显明文 KEY，只能覆盖写）。
    """
    base = normalize_api_base(api_base)
    model = str(model or "").strip()[:MAX_MODEL_LEN]
    try:
        tmo = int(timeout or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        tmo = DEFAULT_TIMEOUT
    tmo = max(5, min(MAX_TIMEOUT, tmo))

    row = _row(conn)
    old_enc = (row["api_key_enc"] if row else "") or ""
    if str(api_key or "").strip():
        enc = _encrypt_key(data_dir, str(api_key).strip())
    else:
        enc = old_enc
        if not enc:
            raise ValueError("API KEY 不能为空（首次配置必须填写）")

    payload = (base, enc, model, tmo, 1 if enabled else 0, now_iso(), actor)
    if row is None:
        execute(
            "INSERT INTO ai_settings (id, api_base, api_key_enc, model, timeout, enabled,"
            " updated_at, updated_by) VALUES (1,?,?,?,?,?,?,?)",
            payload, conn=conn)
    else:
        execute(
            "UPDATE ai_settings SET api_base=?, api_key_enc=?, model=?, timeout=?,"
            " enabled=?, updated_at=?, updated_by=? WHERE id=1",
            payload, conn=conn)
    return get_public_config(data_dir, conn)


def clear_config(data_dir: str, conn=None) -> bool:
    """清空配置（关掉总开关并抹掉 KEY）。"""
    execute(
        "UPDATE ai_settings SET api_base='', api_key_enc='', model='', enabled=0,"
        " updated_at=?, updated_by='system' WHERE id=1",
        (now_iso(),), conn=conn)
    return True


def is_ready(data_dir: str, conn=None) -> bool:
    """凭据是否可用（已开启 + 有地址 + 有 KEY）。"""
    cfg = get_config(data_dir, conn)
    return bool(cfg["enabled"] and cfg["api_base"] and cfg["api_key"])


# ---------------- 平台侧调用（OpenAI 兼容 chat/completions） ----------------

def _endpoint(api_base: str) -> str:
    base = api_base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def chat(prompt: str, *, system: str = "", model: str = "", timeout: int = 0,
         data_dir: str = "", conn=None, history: list | None = None) -> dict:
    """调用 AI 服务商（OpenAI 兼容），返回 {ok, text, error, status}。

    平台侧功能用这个；插件按约定自己发请求（拿到的是原始地址 + KEY）。
    """
    if not data_dir:
        from flask import current_app
        data_dir = current_app.config["DATA_DIR"]

    cfg = get_config(data_dir, conn)
    if not cfg["enabled"]:
        return {"ok": False, "error": "AI 功能未启用（请在教师端开启）"}
    if not cfg["api_base"] or not cfg["api_key"]:
        return {"ok": False, "error": "AI 服务未配置（缺少 API 地址或 KEY）"}

    msgs: list = []
    if system:
        msgs.append({"role": "system", "content": str(system)})
    for h in (history or []):
        role = str(h.get("role") or "user")
        if role not in ("system", "user", "assistant"):
            role = "user"
        msgs.append({"role": role, "content": str(h.get("content") or "")})
    msgs.append({"role": "user", "content": str(prompt or "")})

    body = {
        "model": str(model or cfg["model"] or ""),
        "messages": msgs,
    }
    if not body["model"]:
        body.pop("model")
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")

    url = _endpoint(cfg["api_base"])
    tmo = timeout or cfg["timeout"] or DEFAULT_TIMEOUT
    tmo = max(5, min(MAX_TIMEOUT, int(tmo)))

    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {cfg['api_key']}")

    try:
        with urllib.request.urlopen(req, timeout=tmo) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        return {"ok": False, "status": exc.code,
                "error": f"AI 服务返回 {exc.code}：{detail or exc.reason}"}
    except urllib.error.URLError as exc:
        return {"ok": False, "error": f"无法连接 AI 服务：{exc.reason}"}
    except Exception as exc:  # 超时等
        return {"ok": False, "error": f"调用 AI 服务失败：{type(exc).__name__}: {exc}"}

    try:
        data = json.loads(raw)
    except ValueError:
        return {"ok": False, "status": status, "error": "AI 服务返回的不是合法 JSON"}

    text = ""
    try:
        choices = data.get("choices") or []
        if choices:
            msg = choices[0].get("message") or {}
            text = str(msg.get("content") or "")
            if not text:
                text = str(choices[0].get("text") or "")
    except (AttributeError, IndexError, TypeError):
        text = ""

    if not text:
        err = data.get("error")
        if isinstance(err, dict):
            err = err.get("message") or json.dumps(err, ensure_ascii=False)[:300]
        return {"ok": False, "status": status,
                "error": f"AI 服务未返回文本内容：{str(err or '')[:300]}"}
    return {"ok": True, "text": text, "status": status, "model": data.get("model", "")}


def test_connection(data_dir: str = "", conn=None) -> dict:
    """连通性自检：发一个极短的请求，报告成败与耗时。"""
    import time

    t0 = time.time()
    res = chat("ping", system="只回复 OK", data_dir=data_dir, conn=conn)
    res["elapsed"] = round(time.time() - t0, 2)
    return res
