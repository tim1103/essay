"""假 AI 服务端：模拟 OpenAI 兼容的 /chat/completions，用于本地端到端验证。

用法：
    python3 scripts/fake_ai.py 8899
然后把平台的 API 地址填成 http://127.0.0.1:8899/v1
"""
from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}

        auth = self.headers.get("Authorization") or ""
        last = body.get("messages", [])[-1].get("content", "") if body.get("messages") else ""

        reply = f"[假 AI] 收到请求，鉴权头前 12 位 = {auth[:12]}；提示词摘要：{last[:40]}"

        payload = {
            "id": "chatcmpl-fake",
            "model": body.get("model") or "fake-model",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": reply},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    print(f"假 AI 服务端已启动：http://127.0.0.1:{port}/v1/chat/completions")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
