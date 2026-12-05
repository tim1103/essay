"""H1 深挖：泄漏的旧订阅到底会不会被调用？"""
from __future__ import annotations

import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(BASE)
sys.path.insert(0, SRC)
sys.path.insert(0, BASE)

import test_review2 as T

EVT_PLUGIN = '''
from flask import Flask

def create_app(ctx):
    app = Flask(__name__)

    def on_uploaded(payload):
        try:
            ctx.db().execute("CREATE TABLE IF NOT EXISTS hits (v TEXT, note TEXT)")
            ctx.db().execute("INSERT INTO hits (v, note) VALUES (?, ?)", (ctx.version, "ok"))
        except Exception as exc:
            try:
                ctx.db().execute("CREATE TABLE IF NOT EXISTS hits (v TEXT, note TEXT)")
                ctx.db().execute("INSERT INTO hits (v, note) VALUES (?, ?)",
                                 (ctx.version, "ERR:" + type(exc).__name__ + ":" + str(exc)[:60]))
            except Exception:
                pass

    ctx.on("file.uploaded", on_uploaded)

    @app.get("/hits")
    def hits():
        rows = ctx.db().execute("SELECT v, note, COUNT(*) c FROM hits GROUP BY v, note").fetchall()
        return {"hits": [[r["v"], r["note"], r["c"]] for r in rows]}

    @app.get("/")
    def index():
        return "ok"
    return app
'''


def main():
    with tempfile.TemporaryDirectory() as tmp:
        with T.fresh_app(tmp) as (app, data_dir):
            client = app.test_client()
            T.login_teacher(client)
            csrf = T.get_csrf(client)

            r = T.install_zip(client, csrf, T.make_zip(tmp, "evtplug", "1.0", EVT_PLUGIN))
            print("install 1.0 ->", r.status_code, r.get_data(as_text=True)[:200])

            from app.plugins.host_api import emit_event, _EVENTS
            from app.plugins import get_registry

            emit_event("file.uploaded", {"file_id": "a", "title": "t", "fmt_key": "pdf",
                                         "scope_type": "single"})
            time.sleep(0.8)
            h = get_registry().get("evtplug")
            print("升级前 hits:", [dict(x) for x in h.ctx.db().execute("SELECT * FROM hits")])

            r = T.install_zip(client, csrf, T.make_zip(tmp, "evtplug", "1.1", EVT_PLUGIN))
            print("install 1.1 ->", r.status_code, r.get_data(as_text=True)[:150])

            subs = _EVENTS.get("file.uploaded", {}).get("evtplug", [])
            print(f"\n>>> 订阅表条目数 = {len(subs)}")
            for i, (fn, ctx) in enumerate(subs):
                print(f"  [{i}] ctx.version={ctx.version}  fn.__module__={getattr(fn,'__module__','?')}")

            emit_event("file.uploaded", {"file_id": "b", "title": "t2", "fmt_key": "pdf",
                                         "scope_type": "single"})
            time.sleep(1.0)

            h = get_registry().get("evtplug")
            print("\n>>> 触发 1 次事件后 hits 表：")
            for x in h.ctx.db().execute("SELECT * FROM hits"):
                print("   ", dict(x))

            old_ctx, old_fn = subs[0][1], subs[0][0]
            print(f"\n>>> 手动直接调用旧 handler（ctx.version={old_ctx.version}）：")
            try:
                old_fn({"file_id": "manual"})
                print("    调用未抛异常")
            except Exception as exc:
                print(f"    抛异常 {type(exc).__name__}: {exc}")
            time.sleep(0.3)
            print(">>> 手动调用后 hits 表：")
            for x in h.ctx.db().execute("SELECT * FROM hits"):
                print("   ", dict(x))

            # 旧 ctx 的 plugin.db 路径与新 ctx 是否同一个文件
            print(f"\n旧 ctx.db_path()={old_ctx.db_path()}")
            print(f"新 ctx.db_path()={h.ctx.db_path()}")
            print(f"同一个文件: {old_ctx.db_path() == h.ctx.db_path()}")


if __name__ == "__main__":
    main()
