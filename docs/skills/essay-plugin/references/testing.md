# 测试：从静态预检到真机验收

四层，越往后越贵。**顺序不要跳**：L0 能拦掉一半的低级错误。

| 层 | 目的 | 成本 | 入口 |
|---|---|---|---|
| L0 静态预检 | manifest / 依赖 / 入口文件 / 静态资源 | 秒级 | 教师端「先检查（不安装）」或 `POST /api/plugins/inspect` |
| L1 冒烟 | 装一遍、点所有视图、核对 API 对账、看日志 | 十秒级 | `assets/test_harness.py` |
| L2 平台回归 | 宿主自身不被改坏（安装/隔离/越权/回滚） | 分钟级 | `scripts/plugin_test.py`、`scripts/smoke_test.py` |
| L3 手工验收 | 真机分辨率、控制台报错、交互手感 | 十分钟级 | 本文 §5 清单 |

---

## 1. L0：静态预检

**命令行**（作者本机，不安装、不落盘）：

```bash
curl -X POST http://127.0.0.1:8000/api/plugins/inspect \
  -b cookies.txt -H "X-CSRF-Token: <token>" \
  -F "file=@my_plugin.zip"
```

**返回**：

```json
{"ok": true, "problems": [], "warnings": ["视图「mine」的 path 是根路径…"],
 "manifest": {...}, "entries": 7}
```

它会查：

- ZIP 能不能解开、有没有 `manifest.json`、字段是否合法
- `requirements` 是否满足（只比对，不装）
- 入口模块文件是否存在（`entry` 的模块名 → `xxx.py` 或 `xxx/__init__.py`）
- 视图 `path` 是否落在根路径（根路径却没写 `/` 路由 = 必然 404，给 warning）

它**不查**：运行期逻辑、模板变量、前端 CSP、数据库表结构 —— 这些要靠 L1/L3。

教师端等价入口：「插件」页 → 上传区下方「先检查（不安装）」。

---

## 2. L1：冒烟脚手架（推荐每次改动都跑）

```bash
# 在仓库根目录
python3 docs/skills/essay-plugin/assets/test_harness.py ./my_plugin
```

它做的事（全部在临时目录里，**不碰正式 data/**）：

1. 用临时 `config.ini` 起一个独立实例
2. 教师登录 → 改初始密码 → 建一个测试学生
3. 把插件目录打成 ZIP 上传安装
4. 逐个访问 `teacher_views`（`/teacher/plug/<pid>/<key>`）与 `student_views`（inline 走 `/?tab=plug_<pid>_<key>`，page 走 `/plug/<pid><path>`）
5. 核对 `manifest.apis` == `ctx.expose_api()` 实际暴露的集合
6. 打印插件日志尾部，日志里有 `ERROR` 就算失败

输出示例：

```
插件：示例插件（hello_plugin v1.0.0）

[1] 安装
  ✓ 安装成功
[2] 教师端视图
  ✓ /teacher/plug/hello_plugin/panel → 200
[3] 学生端视图（inline 才有 tab；page 模式是顶层跳转）
  ✓ tab plug_hello_plugin_mine → 200
  ✓   片段已内联（含视图标题）
  ✓   没有嵌套 iframe
[4] 声明与实现是否对账
  ✓ manifest.apis == ctx.expose_api
[5] 插件日志
  ✓ 日志里没有 ERROR

通过 7 项，失败 0 项
```

### 自己加断言

脚手架里已经有 `check(name, ok, detail)`。想验证"写接口真的落库 + CSRF 真的拦"，在 `[4]` 之后插：

```python
# 学生登录后拿 CSRF
token = csrf(student)
r = student.post(f"/plug/{pid}/api/note", json={"body": "hello"},
                 headers={"X-CSRF-Token": token, "Content-Type": "application/json"})
check("写接口 200", r.status_code == 200, r.get_data(as_text=True)[:200])

r = student.post(f"/plug/{pid}/api/note", json={"body": "no-token"},
                 headers={"Content-Type": "application/json"})
check("无 CSRF 被拦（400）", r.status_code == 400, r.status_code)

# 关掉管控项，学生端入口应消失
teacher.put("/api/plugins/controls",
            json={"pid": pid, "key": "student_entry", "value": False},
            headers={"X-CSRF-Token": csrf(teacher), "Content-Type": "application/json"})
html = student.get(f"/?tab=plug_{pid}_mine").get_data(as_text=True)
check("关掉入口后 tab 消失", "我的笔记" not in html)

# 在进程内直接调插件暴露的 API
from app.plugins import get_registry
handle = get_registry().get(pid)
check("summary 可调用", handle.apis["summary"]()["students"] == 1)
```

### 关键前置：首登必须改密

主站强制"首次登录改初始密码"，没改密时**所有** `/api/*` 与页面都会 403 `must_change_pw`。脚手架里这两行不能省：

```python
teacher.post("/change-password", data={"_csrf": csrf(teacher), "new_password": "Teach@2026",
                                       "confirm_password": "Teach@2026"})
```

学生同理（`/change-password`，`new_password` + `confirm_password`）。

---

## 3. L2：平台回归（改了宿主代码才需要）

```bash
python3 scripts/plugin_test.py     # 193 项：安装/片段注入/管控联动/互调/越权/热升级/回滚/卸载/安全回归
python3 scripts/smoke_test.py      # 192 项：主站全链路冒烟
```

两个脚本都自带临时数据目录，跑完即删，**不会污染 `data/`**。改完宿主侧代码（`app/plugins/*`、`app/api/teacher_api.py` 的插件段）必须两个都绿。

想给宿主加断言，直接往 `scripts/plugin_test.py` 的第 `[19]` 节里加 `check(...)`，风格与现有一致。

---

## 4. 常见失败的定位顺序

| 现象 | 先看 | 常见原因 |
|---|---|---|
| 安装 400 `缺少依赖` | 报错里的包名 | 服务器没装，或写成了 `==` 但版本不符（见 `packaging.md` §4） |
| 安装 400 `暴露了未声明的 API` | `manifest.apis` vs `expose_api` | 名字拼错、条件注册、忘了写 |
| 安装 400 `visible_control 指向不存在` | `controls` 里有没有这个 key | 视图先写了开关名 |
| 页面 404 | 「插件」页状态 | 插件停用、`path` 写错、`hidden` 视图直接访问路径不对 |
| 页面 403 `该页面仅教师可访问` | 视图声明在哪个组 | `/dash/detail` 也会被 `/dash` 的规则覆盖（前缀匹配，故意的） |
| 页面 403 `请先登录` | 会话 | cookie 没带 / 已过期 |
| 页面 502 `插件出错了` | 服务控制台 traceback + 插件日志 | 插件代码抛异常 |
| 请求 400 `页面已过期` | 请求头 | 没带 `X-CSRF-Token`，或 token 来自旧页面 |
| 请求 413 | `[plugin] max_body_mb` | 上传/提交体积超限（默认 8MB） |
| 前端 `Unexpected token '<'` | 响应的 Content-Type | 拿 HTML 当 JSON 解析；`/plug/*` 的错误响应已按 `Accept` 返 JSON，检查 fetch 是否带了 `Accept: application/json` |
| 控制台 CSP 报错 | 页面里的内联脚本/外链 | 改外置 `static/*.js`（`ui.md` §6） |
| 请求期 `ModuleNotFoundError: helper` | 导入写法 | 改成 `from . import helper` |
| `Cannot operate on a closed database` | 连接是否被捕获 | `ctx.db()` 每请求现取 |
| 后台任务一直 `queued` | 该插件并发 | 已有 2 个在跑，排队中；拆小任务或减少并发 |

---

## 5. L3 手工验收清单

### 学生端（960×543 平板，或 DevTools 设 960×543）

- [ ] 入口出现在左栏导航，标题不换行、不带多余符号
- [ ] 点进去内容完整，**没有横向滚动**，长内容能在内容区纵向滚动
- [ ] 按钮/输入框手指点得到（≥44px），不遮挡
- [ ] 写操作成功后有反馈（提示或列表变化），失败有可读错误
- [ ] 关掉管控项后入口消失；重新打开后回来
- [ ] 控制台无 CSP 报错、无 404（静态资源路径对）
- [ ] `page` 模式能自己回到学生端（放一个"返回我的报告"链接到 `/`）

### 教师端（1366×768 起）

- [ ] 左导航「插件面板」出现入口，角标（如有）数字正确
- [ ] inline 页面在 `.plug-body` 里排版正常，不出现双卡片边框
- [ ] `page` 页面 iframe 高度贴合内容（不被截断、不留大片空白）
- [ ] 「功能管控 → 插件管控」里开关的中文说明读得懂，改完立刻生效
- [ ] 「插件」页：日志能打开、体检接口有输出
- [ ] 窄窗口（约 1100px）下不塌

### 安全 / 生命周期

- [ ] 学生账号直接访问教师端视图路径 → 403
- [ ] 未登录访问 `/plug/<id>/...` → 403
- [ ] 无 CSRF 的写请求 → 400，且**没有写库**
- [ ] 停用插件 → 入口消失、路由 404；启用 → 恢复（重启服务后仍在）
- [ ] 升级到新版本：失败时旧版本继续服务，`versions/` 里没有坏版本
- [ ] 卸载（保留数据）后重装：历史数据还在

---

## 6. 接进 CI

```bash
#!/usr/bin/env bash
set -e
python3 -m compileall -q app docs/skills/essay-plugin/assets/plugin-skeleton
python3 scripts/plugin_test.py
python3 scripts/smoke_test.py
python3 docs/skills/essay-plugin/assets/test_harness.py ./my_plugin
```

三个脚本都是"失败即非零退出"，直接当门禁用。插件仓库里可以把最后一行换成自己的目录。
