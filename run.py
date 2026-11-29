"""启动入口：开发调试用 Flask，生产请用 waitress（见 scripts/start.bat）。
   开发：python run.py --debug
   生产：waitress-serve --host=0.0.0.0 --port=8000 run:app
"""
from __future__ import annotations

import os
import sys

from app import create_app

app = create_app(os.environ.get("ESSAY_CONFIG"))


if __name__ == "__main__":
    debug = "--debug" in sys.argv
    port = int(app.config.get("PORT", 8000))
    print(f"学情中心 v{__import__('app').__version__}")
    print(f"数据目录：{app.config['DATA_DIR']}")
    print(f"访问地址：http://127.0.0.1:{port}/  （学生端）")
    print(f"教师端：http://127.0.0.1:{port}/teacher/login  （admin / 123456）")
    app.run(host="0.0.0.0", port=port, debug=debug, threaded=True)
