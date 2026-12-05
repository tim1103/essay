---
name: essay-plugin
description: 为「学情中心」(essay) 开发、修改、测试、打包插件的操作手册。当任务涉及编写 essay 插件、给插件加教师端/学生端页面、声明权限或管控开关、调用宿主 ctx API、把插件打成可上传 ZIP、或排查插件安装失败/白屏/403/413/502 时使用。内含学生端 960×543 平板与教师端 PC 的界面规格、ctx 全量 API、manifest 校验规则、管控项设计尺度、测试脚手架与打包流程。
---

# 学情中心插件开发（v1.9.0）

本仓库是一个**单机内网部署**的 Flask 应用：老师在 Windows PC 上用教师端，学生用安卓平板（960×543）访问学生端。
插件是一个 ZIP（`manifest.json` + 一个 Flask 应用），上传后**即刻生效、无需重启**，与主站**同进程**运行。

一句话记住边界：**插件能做的事 = 服务器能做的事**，权限声明只是"意图声明"，不是沙箱（见 `references/host-api.md` §0）。

---

## 1. 开工前先定五件事

| 决策 | 选项 | 怎么选 |
|---|---|---|
| 界面挂哪 | `teacher_views` / `student_views` | 老师要看的挂教师端；学生要看的挂学生端；两边都要就各声明一份 |
| 渲染方式 | `mode: "inline"`（片段）或 `"page"`（整页） | 看板/统计/轻交互用 inline；多步向导、长列表、需要自己的 URL 用 page |
| 要什么权限 | `students.read` / `files.read` / `grades.read` / `notify.push` / `ai.use` / `settings.read` / `settings.write` / `audit.write` | **只声明真正调用的**，多声明会在安装页暴露意图、也会让老师起疑 |
| 数据存哪 | 插件自己的 `ctx.db()`（SQLite） | 业务数据一律自己存；主库只读，且优先用 `ctx.students/files/grades` 而**不是** `ctx.main_query` |
| 给老师留哪些开关 | manifest 的 `controls` | 一个开关 = 一个老师能说清的行为差异；一般 0~3 个，别把内部常量做成开关 |

---

## 2. 硬约束（违反 = 装不上 / 白屏 / 500）

| # | 约束 | 违反后果 |
|---|---|---|
| 1 | `id` 必须匹配 `^[a-z][a-z0-9_]{2,31}$` | 安装 400，且路由层也会拒绝 |
| 2 | `version` 形如 `1.0` / `1.0.2`；`entry` 形如 `plugin:create_app`（模块名可带子目录） | 安装 400 |
| 3 | `manifest.apis` 必须与 `ctx.expose_api()` **一一对应** | 暴露了没声明 → 拒绝加载；声明了没实现 → 只是告警 |
| 4 | 多文件插件用**相对导入** `from . import helper` | `import helper` 在请求期必 `ModuleNotFoundError`（两个插件同名还会互串） |
| 5 | `ctx.db()` 是**线程局部连接**，每个请求现取，不要存成全局/闭包 | 第二次请求报 `Cannot operate on a closed database`，多线程下串库 |
| 6 | 片段里**不能**写内联 `<script>`、`onclick=`、`eval` | CSP `script-src 'self'` 直接拦，表现为"点了没反应" |
| 7 | 不引外部 CDN / webfont / 图标字体 | 内网离线 + CSP `default-src 'self'` 双杀 |
| 8 | 片段**不要**自己写 `height` / `overflow` / `100vh` | 宿主已给统一滚动容器，自设会出现"内容溢出但不滚"、双滚动条 |
| 9 | 不要手拼 `/plug/<id>/...` 硬路径，用 `url_for()` 或 `ctx.host.url_for()` | 子路径部署（`base_path=/battle`）时全部指错 |
| 10 | 写请求必须带 `X-CSRF-Token`（服务端 `ctx.csrf_token()` 注入） | 400 `页面已过期` |
| 11 | 不要 `from app.xxx import ...` 宿主内部模块 | 宿主升级直接打断你；要什么用 `ctx` |
| 12 | 请求里不要跑 30 秒的同步 AI 调用 | 占死 waitress 线程（总共 16 个），全站变慢；用 `ctx.jobs.submit()` |
| 13 | 业务数据写自己的库；读平台数据优先用 SDK | `ctx.main_query` 不受权限门保护，主库改结构就崩 |
| 14 | 上传体积：ZIP ≤50MB、单文件 ≤32MB、解压 ≤256MB、条目 ≤2000；请求体 ≤8MB | 安装/请求被拒（分别是 400 / 413） |

---

## 3. 六步做出一个插件

### Step 1 · `manifest.json`

```json
{
  "id": "hello_plugin",
  "name": "示例插件",
  "version": "1.0.0",
  "author": "你的名字",
  "description": "一句话说明它做什么",
  "entry": "plugin:create_app",
  "permissions": ["students.read"],
  "apis": [{"name": "summary", "desc": "返回统计", "params": {"class_name": "可选"}}],
  "teacher_views": [
    {"key": "panel", "title": "示例插件", "path": "/panel", "mode": "inline", "order": 50}
  ],
  "student_views": [
    {"key": "mine", "title": "我的笔记", "path": "/mine", "mode": "inline",
     "order": 60, "visible_control": "student_entry"}
  ],
  "controls": [
    {"key": "student_entry", "label": "学生端入口", "desc": "关闭后学生端不再显示该入口",
     "type": "bool", "default": true}
  ],
  "requirements": []
}
```

字段全表、校验规则、`requirements` 六种写法见 `references/manifest-and-controls.md`。

### Step 2 · `plugin.py`

```python
from flask import Flask, jsonify, render_template, request


def create_app(ctx):
    app = Flask(__name__)
    ctx.db().execute("CREATE TABLE IF NOT EXISTS note (id INTEGER PRIMARY KEY, sid TEXT)")

    def summary(class_name=None):
        return {"students": ctx.students.count(), "class_name": class_name or ""}

    ctx.expose_api("summary", summary)          # 名字必须写进 manifest.apis

    @app.get("/panel")                           # 教师端片段
    def panel():
        return render_template("panel.html", n=ctx.students.count(),
                               csrf=ctx.csrf_token())

    @app.post("/api/note")                       # 写接口（CSRF 宿主已校验）
    def add_note():
        body = (request.get_json(silent=True) or {}).get("body", "")
        if not body.strip():
            return jsonify({"error": "内容不能为空"}), 400
        ctx.db().execute("INSERT INTO note (sid) VALUES (?)", ((ctx.student or {}).get("id", ""),))
        return jsonify({"ok": True})

    return app
```

可直接复制 `assets/plugin-skeleton/`（已在本仓库验证可装可跑）。

### Step 3 · 模板与静态资源

- 片段（inline）返回**HTML 片段**，不要 `<html><head><body>`；整页（page）才返回完整文档。
- 静态资源放插件 `static/`，用 `{{ url_for('static', filename='x.js') }}` → 渲染成 `/plug/<id>/static/x.js`，同源、CSP 放行。
- 类名加插件前缀（`hb-card`），片段注入是同文档，样式会互相污染。
- 学生端可直接用 `.plug-card` / `.plug-kv` 跟随平台视觉；教师端片段落在 `.plug-body`（白卡 `padding:16px`）里，不要再套大卡片。

### Step 4 · 自测

```bash
# 一键冒烟：起临时实例 → 装插件 → 点所有视图 → 核对 API 对账 → 打日志
python3 docs/skills/essay-plugin/assets/test_harness.py ./my_plugin
```

上传前也可以只做静态预检：教师端「插件」页 →「先检查（不安装）」，或 `POST /api/plugins/inspect`（multipart，字段名 `file`）。
详见 `references/testing.md`。

### Step 5 · 打包

```bash
python3 scripts/package_plugin.py ./my_plugin          # 输出 my_plugin.zip（自动排除 __pycache__）
```

ZIP 根目录直接是 `manifest.json` / `plugin.py` / `templates/` / `static/`（多套一层目录也认）。
详见 `references/packaging.md`。

### Step 6 · 安装与验收

教师端「插件」页上传 → 左导航「插件面板」出现入口 → 学生端出现 tab → 「功能管控 → 插件管控」出现开关。
升级：同 `id` 传更高 `version`，**新版本加载成功才切换**，失败自动回旧版本。

---

## 4. 界面尺寸速记

| 端 | 视口 | 结构 | 插件可用区 |
|---|---|---|---|
| 学生端 | **960×543**（安卓平板，`viewport-fit=cover`，`100dvh`） | 左栏 `.s-side` 208px（公告/未读也在这里）+ 主区 752px；插件 tab 占用整块主区 | 宽 ≈**720px**、高 ≈**515px**；容器 `.plug-view` 统一纵向滚动 |
| 教师端 | PC 浏览器，常见 **1366×768**（1024 宽也能用，注意 1180/1100 断点） | 左栏 `.t-side` 224px + 顶栏 64px（sticky）；内容 `.t-content` `padding:24px`、`max-width:1360px` | inline 落在 `.plug-body`（上方还有 44px 工具条），可用高 ≈550~580px；page 是 iframe `min-height:70vh`，高度自动贴合 |

- 触控目标 ≥44px（主按钮 48px）；正文字号 16px，卡片标题 14px，键值行 13px。
- 响应式断点很少：学生端只有 560px，教师端 1180/1100px —— **别指望用媒体查询做平板适配**，按 960×543 直接排。
- 学生端 `page` 模式是**顶层跳转**（离开主站、没有左栏），这是既有设计；需要留在框架里就用 inline。
- 教师端 `page` 模式是**同源 iframe**，仍在教师端导航内；插件整页的 `<script src>` 可用，内联脚本仍被 CSP 拦。

细节（CSP 全串、CSRF 注入、兼容红线、视觉验收清单）见 `references/ui.md`。

---

## 5. API 速查

| 能力 | 入口 | 权限 | 备注 |
|---|---|---|---|
| 身份 | `ctx.identity` / `ctx.is_teacher` / `ctx.student` / `ctx.teacher` | — | 由主站会话注入，插件无法伪造 |
| 学生名单 | `ctx.students.list/get/count/classes` | `students.read` | |
| 文件 | `ctx.files.list/get/text/preview_url/can_view` | `files.read` | 可见性复用平台规则 |
| 成绩 | `ctx.grades.list/rows` | `grades.read` | |
| 自己的配置 | `ctx.settings.get/set/all` | — | 存插件自己的库 |
| 平台管控 | `ctx.platform.settings.effective/set` | `settings.read` / `settings.write` | |
| 推送消息 | `ctx.notify.push/list_for/unread_count` | `notify.push` | `link` 只允许自己页面或 `/view/` |
| AI 凭据 | `ctx.ai.config/ready` | `ai.use` | 返回明文 KEY，插件自己发请求 |
| 事件 | `ctx.on("file.uploaded", fn)` 等 5 个事件 | — | 后台线程执行，不阻塞主流程 |
| 后台任务 | `ctx.jobs.submit/status/progress/cancel` | — | 每插件 2 并发、排队上限 50 |
| 插件互调 | `ctx.expose_api` / `ctx.call_plugin` / `ctx.list_plugins` | — | 同进程直调，嵌套上限 5 层 |
| 宿主信息 | `ctx.host.version/base_path/url_for`、`ctx.badge(n)`、`ctx.debug()` | — | |
| 杂项 | `ctx.log` / `ctx.audit` / `ctx.escape` / `ctx.csrf_token` / `ctx.now` | `audit.write`（仅 audit） | |

签名、返回字段、限制、反模式见 `references/host-api.md`。

**暴露自己的 API**：`ctx.expose_api("name", fn)` 注册，同名重复会**报错**（不静默覆盖），且必须写进 `manifest.apis`；别的插件用 `ctx.call_plugin("your_id", "name", **kwargs)` 调用。

---

## 6. 管控项要细化到什么程度

**判断标准：一个管控项 = 老师在「功能管控」页能一眼看出"关掉之后哪里会变"的一件事。**

| 该做成开关 | 不该做成开关 |
|---|---|
| 学生端入口是否显示 | 内部 HTTP 超时、重试次数 |
| 是否允许学生提交 | 数据库批量大小 |
| 显示哪些字段 / 哪种视图（`select`） | 插件内部缓存 TTL |
| 提示词模板、模型档位（`textarea` / `select`） | 第三方 token 的加密算法 |
| 插件自己的第三方 token（`secret`） | 你已经写死且不会变的常量 |

要点：

- **数量**：0~3 个是常态，5 个以上就该合并或用 `select`。
- **默认值取"克制"侧**：默认关闭的应是"会打扰学生/会花钱"的能力（推送、AI）。
- **`desc` 写"关闭后会怎样"**，教师端表格里会显示在标题下方。
- **`key` 用 snake_case、语义自解释**，全插件唯一（正则会校验）；教师端表格按插件分组，不需要你加前缀。
- **`visible_control`** 可以把视图入口和开关绑起来：值为假 → 学生端 tab / 教师端导航项直接消失（值存插件库，重启仍在）。
- `int` 必须给合理 `min`/`max`；`select` 的 `default` 必须在 `options` 里；`secret` **只是界面掩码**，值仍明文存在插件库。

完整类型表、JSON 示例、常见误用见 `references/manifest-and-controls.md` §3。

---

## 7. 测试四层

| 层 | 做什么 | 命令 / 入口 |
|---|---|---|
| L0 静态 | manifest、依赖、入口文件、静态资源 | 「先检查（不安装）」/ `POST /api/plugins/inspect` |
| L1 冒烟 | 装一遍、点所有视图、核对 API 对账 | `python3 docs/skills/essay-plugin/assets/test_harness.py <插件目录>` |
| L2 平台回归 | 宿主侧全链路断言（安装/隔离/越权/回滚等） | `python3 scripts/plugin_test.py`（193 项）、`python3 scripts/smoke_test.py`（192 项） |
| L3 手工 | 真机 960×543、教师端 1366×768、控制台无 CSP 报错 | 见 `references/testing.md` §5 清单 |

---

## 8. 交付物清单（提交前自查）

- [ ] `manifest.json` 的 `id` / `version` / `entry` / `apis` 与实际代码一致
- [ ] 多文件用 `from . import`，且 `python3 -m compileall` 无语法错
- [ ] 所有视图在 inline 下返回片段、在 page 下返回完整文档
- [ ] 写接口在无 `X-CSRF-Token` 时**不会**写库（应 400）
- [ ] 关掉每个管控项，界面都真的变了（不是装饰）
- [ ] `assets/test_harness.py` 全绿；插件日志无 ERROR
- [ ] ZIP 里没有 `__pycache__`、`data/`、`logs/`、`.git`

---

## 9. 事实核对点（怀疑文档过时时，直接看代码）

| 结论 | 代码位置 |
|---|---|
| ctx 全部能力与签名 | `app/plugins/host_api.py`（`PluginContext` 及各 `_Xxx` 类） |
| manifest 字段与校验 | `app/plugins/manifest.py`（`parse_manifest`） |
| 包大小/条目/解压限制 | `app/plugins/manifest.py` 顶部 `MAX_*` 常量 |
| 角色越权拦截（前缀匹配） | `app/plugins/proxy.py`（`_role_error`） |
| 响应头过滤（CSP、会话 cookie） | `app/plugins/proxy.py`（`_safe_headers`） |
| 片段注入（无 iframe） | `app/plugins/fragments.py` |
| 学生端 tab 与注入点 | `app/api/student.py`（`_plugin_student_views`、`home`） |
| 教师端导航与 iframe | `app/api/teacher.py`（`_plugin_teacher_views`、`plugin_view`）、`app/templates/teacher/plugin_view.html` |
| 管控项渲染 | `app/static/js/controls.js`（`render`） |
| CSP 具体策略 | `app/__init__.py`（`_headers`） |
| 布局尺寸 | `app/static/css/student.css`、`teacher.css`、`tokens.css` |
| 安装/升级/回滚/依赖检查 | `app/plugins/loader.py` |
| 打包脚本 | `scripts/package_plugin.py` |

---

## 10. 反模式（评审时最先挑出来的）

1. 为了省事直接 `ctx.main_query("SELECT * FROM files ...")` —— 主库结构一变就崩，也绕过了可见性判定。
2. 在 `create_app()` 里 `conn = ctx.db()` 然后闭包捕获 —— 多线程串库 + 第二次请求连接已关。
3. 把耗时 AI 调用写在请求处理里 —— 一个人点一下，全站少一个线程。
4. 用 `import helper` 而不是 `from . import helper` —— 加载期侥幸能跑，请求期必挂。
5. 片段里写 `<!DOCTYPE html>` 一整页 —— 标签被丢弃，样式与脚本行为不可预期。
6. 每个内部参数都做成管控项 —— 老师看不懂，运维也不敢动。
7. 声明了 `notify.push` 却没用，或用了却没声明 —— 前者是噪音，后者直接 500。
8. 前端手拼 `/plug/my_plugin/api/x` —— 子路径部署立刻失效。
