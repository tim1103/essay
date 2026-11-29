"""外部跳转登录（SSO）签名示例 —— Python / Java / PHP 服务端实现。

平台校验规则（与《实施规格书》§11.2 一致）：
    GET /sso/login?sid=<7位学号>&name=<姓名>&ts=<unix秒>&nonce=<32位随机>&sign=<HMAC_SHA256 十六进制小写>
    签名串（按模板顺序，也兼容 key 字典序）：
        sid={sid}&name={name}&ts={ts}&nonce={nonce}
    sign = hex(HMAC_SHA256(secret, 签名串))          # 原始值，URL 编码前
    ts 与服务器时间差 ≤ 300 秒；nonce 一次性（用后即焚）。

注意：浏览器在 HTTP 环境下无法使用 crypto.subtle，因此签名必须由外部系统的**服务端**生成。

用法：
    python scripts/sign_example.py 2023001 张三
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sys
import time
from urllib.parse import quote

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)


def load_secret() -> str:
    from app import create_app

    app = create_app(os.environ.get("ESSAY_CONFIG"))
    return app.config["SSO_SECRET"], app.config["PORT"]


def make_sign(secret: str, sid: str, name: str, ts: str, nonce: str) -> str:
    msg = f"sid={sid}&name={name}&ts={ts}&nonce={nonce}"
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


PYTHON_SNIPPET = '''# ---------- Python（标准库，无第三方依赖） ----------
import hashlib, hmac, secrets, time
from urllib.parse import urlencode

SECRET = "<与平台一致的 sso_secret>"
BASE_URL = "http://192.168.1.10:8000"

def build_sso_url(sid: str, name: str) -> str:
    ts = str(int(time.time()))
    nonce = secrets.token_hex(16)                 # 32 位随机串
    msg = f"sid={sid}&name={name}&ts={ts}&nonce={nonce}"
    sign = hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()
    return f"{BASE_URL}/sso/login?" + urlencode(
        {"sid": sid, "name": name, "ts": ts, "nonce": nonce, "sign": sign}
    )
'''

JAVA_SNIPPET = '''// ---------- Java（javax.crypto.Mac） ----------
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.time.Instant;

public class SsoSign {
    private static final String SECRET = "<与平台一致的 sso_secret>";
    private static final String BASE_URL = "http://192.168.1.10:8000";

    public static String buildUrl(String sid, String name) throws Exception {
        String ts = String.valueOf(Instant.now().getEpochSecond());
        byte[] rnd = new byte[16];
        new SecureRandom().nextBytes(rnd);
        StringBuilder nonce = new StringBuilder();
        for (byte b : rnd) nonce.append(String.format("%02x", b));

        String msg = "sid=" + sid + "&name=" + name + "&ts=" + ts + "&nonce=" + nonce;
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(SECRET.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
        StringBuilder sign = new StringBuilder();
        for (byte b : mac.doFinal(msg.getBytes(StandardCharsets.UTF_8))) {
            sign.append(String.format("%02x", b));
        }
        return BASE_URL + "/sso/login?sid=" + sid
             + "&name=" + URLEncoder.encode(name, "UTF-8")
             + "&ts=" + ts + "&nonce=" + nonce + "&sign=" + sign;
    }
}
'''

PHP_SNIPPET = '''<?php
// ---------- PHP（hash_hmac） ----------
$secret   = '<与平台一致的 sso_secret>';
$baseUrl  = 'http://192.168.1.10:8000';
$sid      = '2023001';
$name     = '张三';
$ts       = (string)time();
$nonce    = bin2hex(random_bytes(16));            // 32 位
$msg      = "sid={$sid}&name={$name}&ts={$ts}&nonce={$nonce}";
$sign     = hash_hmac('sha256', $msg, $secret);

$url = $baseUrl . '/sso/login?' . http_build_query([
    'sid' => $sid, 'name' => $name, 'ts' => $ts, 'nonce' => $nonce, 'sign' => $sign,
]);
header('Location: ' . $url);
'''


def main():
    secret, port = load_secret()
    sid = sys.argv[1] if len(sys.argv) > 1 else "2023001"
    name = sys.argv[2] if len(sys.argv) > 2 else "张三"
    ts = str(int(time.time()))
    nonce = secrets.token_hex(16)
    sign = make_sign(secret, sid, name, ts, nonce)
    url = (f"http://127.0.0.1:{port}/sso/login?sid={sid}&name={quote(name)}"
           f"&ts={ts}&nonce={nonce}&sign={sign}")

    print("=" * 70)
    print("可直接点击的 SSO 测试链接（5 分钟内有效，仅可使用一次）")
    print("=" * 70)
    print(url)
    print()
    print("签名串：", f"sid={sid}&name={name}&ts={ts}&nonce={nonce}")
    print("签名值：", sign)
    print()
    print(PYTHON_SNIPPET)
    print(JAVA_SNIPPET)
    print(PHP_SNIPPET)


if __name__ == "__main__":
    main()
