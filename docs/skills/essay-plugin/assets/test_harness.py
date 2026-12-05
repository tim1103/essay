"""插件冒烟测试脚手架：把自己的插件目录丢进去，自动装一遍、点一遍。

用法（在本仓库根目录执行，或用 ESSAY_BASE 指定仓库根）：

    python3 docs/skills/essay-plugin/assets/test_harness.py <插件目录>
    ESSAY_BASE=/path/to/essay python3 test_harness.py ./my_plugin

它会：
  1. 用临时目录起一个**独立实例**（不碰正式 data/，跑完即删）
  2. 教师登录 + 改初始密码 + 建一个学生
  3. 把插件目录打成 ZIP 上传安装
  4. 逐个访问 manifest 里声明的教师端视图 / 学生端 inline 视图
  5. 核对 manifest.apis 与 ctx.expose_api 是否一致
  6. 打印插件日志尾部

退出码 0 = 全绿。把它接到 CI 里，比每次手点教师端可靠。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

BASE = Path(os.environ.get("ESSAY_BASE") or Path(__file__).resolve().parents[4]).resolve()
sys.path.insert(0, str(BASE))

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail="") -> None:
    CHECKS.append((name, bool(ok), str(detail)))
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f"   {detail}"))


def csrf(client) -> str:
    with client.session_transaction() as s:
        return s.get("csrf", "")


def zipdir(src: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(src.rglob("*")):
            if p.is_dir() or "__pycache__" in p.parts or p.suffix == ".pyc":
                continue
            z.write(p, p.relative_to(src))
    return buf.getvalue()


def main(src: Path) -> int:
    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    pid = manifest["id"]
    print(f"\n插件：{manifest['name']}（{pid} v{manifest['version']}）")

    tmp = tempfile.mkdtemp(prefix="plug_smoke_")
    cfg = os.path.join(tmp, "test.ini")
    Path(cfg).write_text(
        f"[storage]\ndata_dir = {os.path.join(tmp, 'data')}\n"
        "[security]\nsecret_key = smoke-secret\nsso_secret = smoke-sso\n"
        "[server]\nport = 8127\n"
        "[plugin]\nenabled = 1\nmax_body_mb = 2\ndebug = 1\n",
        encoding="utf-8")

    from app import create_app

    app = create_app(cfg)
    app.config["TESTING"] = True
    teacher = app.test_client()
    teacher.get("/teacher/login")
    teacher.post("/teacher/login", data={"_csrf": csrf(teacher), "username": "admin",
                                        "password": "123456"})
    teacher.post("/change-password", data={"_csrf": csrf(teacher), "new_password": "Teach@2026",
                                           "confirm_password": "Teach@2026"})
    teacher.post("/api/students", json={"id": "2023001", "name": "张三", "class_name": "高一(1)班"},
                 headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})

    print("\n[1] 安装")
    r = teacher.post("/api/plugins/install",
                     data={"file": (io.BytesIO(zipdir(src)), f"{pid}.zip")},
                     content_type="multipart/form-data",
                     headers={"X-CSRF-Token": csrf(teacher)})
    check("安装成功", r.status_code == 200, r.get_data(as_text=True)[:300])
    if r.status_code != 200:
        return 1

    print("\n[2] 教师端视图")
    for view in manifest.get("teacher_views", []):
        path = f"/teacher/plug/{pid}/{view['key']}"
        r = teacher.get(path)
        check(f"{path} → 200", r.status_code == 200, r.status_code)

    print("\n[3] 学生端视图（inline 才有 tab；page 模式是顶层跳转）")
    student = app.test_client()
    student.get("/login")
    student.post("/login", data={"_csrf": csrf(student), "sid": "2023001", "password": "123456"})
    student.post("/change-password", data={"_csrf": csrf(student), "new_password": "stu12345",
                                           "confirm_password": "stu12345"})
    for view in manifest.get("student_views", []):
        if view.get("mode", "inline") != "inline":
            r = student.get(f"/plug/{pid}{view['path']}")
            check(f"page 视图 /plug/{pid}{view['path']} → 200", r.status_code == 200, r.status_code)
            continue
        r = student.get(f"/?tab=plug_{pid}_{view['key']}")
        html = r.get_data(as_text=True)
        check(f"tab plug_{pid}_{view['key']} → 200", r.status_code == 200, r.status_code)
        check("  片段已内联（含视图标题）", view["title"] in html, html[:200])
        check("  没有嵌套 iframe", "<iframe" not in html)

    print("\n[4] 声明与实现是否对账")
    from app.plugins import get_registry

    handle = get_registry().get(pid)
    declared = {a["name"] for a in manifest.get("apis", [])}
    exposed = set(handle.apis) if handle else set()
    check("manifest.apis == ctx.expose_api", declared == exposed,
          f"声明={sorted(declared)} 实际={sorted(exposed)}")

    print("\n[5] 插件日志")
    log = Path(tmp) / "data" / "plugins" / pid / "logs" / "plugin.log"
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()[-8:] if log.is_file() else []
    for ln in lines:
        print("    " + ln)
    check("日志里没有 ERROR", not any("ERROR" in ln for ln in lines), lines)

    failed = [c for c in CHECKS if not c[1]]
    print(f"\n通过 {len(CHECKS) - len(failed)} 项，失败 {len(failed)} 项")
    for name, _, detail in failed:
        print(f"  ✗ {name}  {detail}")
    return 0 if not failed else 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("用法：python3 test_harness.py <插件目录>")
    sys.exit(main(Path(sys.argv[1]).resolve()))
