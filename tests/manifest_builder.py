"""构建一个最小插件 ZIP 供测试安装。"""
import io
import json
import os
import zipfile


def build_plugin_zip(tmp: str, pid: str = "testplug") -> str:
    manifest = {
        "id": pid,
        "name": "测试插件",
        "version": "1.0",
        "entry": "plugin:create_app",
        "permissions": [],
        "controls": [
            {"key": "feature_on", "label": "功能开关", "type": "bool", "default": True}
        ],
        "teacher_views": [],
        "student_views": [],
        "apis": [],
    }
    plugin_py = (
        "from flask import Flask\n"
        "def create_app(ctx):\n"
        "    app = Flask(__name__)\n"
        "    @app.get('/')\n"
        "    def index():\n"
        "        return 'ok'\n"
        "    return app\n"
    )
    path = os.path.join(tmp, f"{pid}.zip")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        zf.writestr("plugin.py", plugin_py)
    return path
