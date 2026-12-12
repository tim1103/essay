# 学情中心

面向「单教师 · 约 100 名学生 · 一人一台安卓平板」的学情中心（报告 / 班级资料 / 成绩发布）。
视觉层为**浅色「纸 · 墨 · 批改红」驾驶舱**（底 `#F1F3F7` / 卡 `#FFFFFF` / 主色墨青 `#0B7285` / 批改红 `#C92A21`）：960×543 平板上清晰可用的学生端（总览 / 我的报告 / 班级与年级资料 / 成绩 / 收藏 / 消息）、内置 pdf.js 官方 viewer 的安全预览、可预期的权限与功能管控、±5s 的可信统计。

- 技术栈：Python 3.11 + Flask 3 + SQLite(WAL) + Waitress + LibreOffice 无头转换
- 部署形态：一台普通 Windows 电脑，HTTP 内网，不做 HTTPS（见「已知风险」）
- 前端：全部资源本地化，**零 CDN / 零外网依赖**，ES2020，无 Service Worker / 无 clipboard / 无 wakeLock
- 预览组件：pdf.js 官方 viewer（v3.11.174，已内置在 `app/static/vendor/pdfjs/`，同源 iframe + 工具栏，内网可用；仅预览用途，不含下载/打印/绘图等按钮）

---

## 1. 快速开始（Windows 10/11）

> 正式部署（NSSM/systemd 自启、备份、升级、排障、安全清单）见 **`docs/部署手册.md`**；下面是最短路径。
> **不使用虚拟环境**：依赖直接装到系统 Python（非管理员时自动装到用户目录），避免 venv 的绝对路径写死、企业策略拦截、复制到另一台机器失效等问题。

**一键部署**（推荐）：双击 `scripts\install.bat`，四步走完并打印访问地址：
查 Python 与依赖 → 生成 `config.ini`（随机密钥 + 绝对数据目录 + 自动探测 LibreOffice）→ 启动自检 → 给出下一步。

> `.bat` 只是薄壳（**纯 ASCII + CRLF**，不含中文与复杂命令），逻辑都在 `scripts\setup.py` 里，
> 避免 cmd 把 `sys.version_info>=(3,11)` 当成重定向、或中文按下 GBK 乱码。

也可以手动执行等价流程：

```bat
:: 1) 安装 Python 3.11+（勾选 Add to PATH）、LibreOffice（默认路径）
cd /d D:\EssayPlatform

:: 2) 装依赖（离线：python scripts\setup.py --offline）
python -m pip install -r requirements.txt

:: 3) 生成配置 + 自检（等价于双击 install.bat）
python scripts\setup.py

:: 4) 启动（生产 WSGI，不要用 python run.py 对外服务）
python scripts\launch.py
```

日常启停只需双击 `scripts\start.bat`（内部调 `launch.py`，端口读 `config.ini`；`--skip-check` 跳过自检）。

- 学生端：`http://<服务器IP>:8000/`
- 教师端：`http://<服务器IP>:8000/teacher/login`
- 初始账号：`admin / 123456`（首次登录强制改密）；学生初始密码 `123456`（首次登录强制改密）

开机自启：双击 `scripts\install_service.bat`（用 NSSM 注册为 Windows 服务，含日志轮转）；或「任务计划程序」设置登录时启动 `scripts\start.bat`。
防火墙需放行 8000 入站；服务器建议设静态 IP。

Linux 一键部署：

```bash
bash scripts/deploy.sh --service          # 装依赖 + 生成配置 + 自检 + 注册 systemd
```

想先看效果（演示数据，含示例 PDF/图片/成绩）：

```bat
python scripts\seed_demo.py --reset
```

> 演示脚本会把教师账号也设为免改密，正式环境请勿使用 `--reset`。

---

## 2. 目录结构

```
essay_platform/
├─ run.py                     # 入口（app = create_app()）
├─ config.ini.example         # 配置模板
├─ requirements.txt
├─ app/
│  ├─ __init__.py             # 应用工厂：配置、蓝图、CSRF、安全响应头、维护线程
│  ├─ schema.sql              # 全部表结构（与规格书 §3 对应）
│  ├─ db.py                   # SQLite 连接 / 显式事务 / 统计写入串行锁
│  ├─ config.py utils.py      # 配置装载、时间/大小/扩展名/路径安全
│  ├─ security.py             # bcrypt、会话、CSRF、登录限速、审计
│  ├─ settings_resolver.py    # 管控解析：全局开关（v1.9 仅全局；小组/班级覆盖已下线）
│  ├─ visibility.py           # 可见性引擎（授权层 + 可打开层），所有端点复用
│  ├─ matching.py             # 文件名识别（长名优先）、成绩行匹配
│  ├─ uploads.py              # 上传会话、ZIP 安全解压、确认上传、TTL 清理
│  ├─ convert.py              # LibreOffice 转换队列（2 并发 / 120s / 重试 1 次）
│  ├─ previewers.py           # 文本解码、Markdown 渲染、Excel→表格
│  ├─ stats.py                # 心跳计时、报表、CSV/XLSX 导出
│  ├─ sso.py                  # HMAC 签名校验、nonce 一次性、日志
│  ├─ folders.py              # 多级文件夹树
│  ├─ api/                    # auth / student / files_api / teacher / teacher_api
│  ├─ templates/              # 学生端 + 教师端（含 _icons.html 内联图标）
│  └─ static/                 # tokens.css / student.css / teacher.css / *.js / vendor/pdfjs
├─ scripts/
│  ├─ install.bat             # ★ 一键部署（薄壳，纯 ASCII）
│  ├─ start.bat               # ★ 启动（薄壳）
│  ├─ install_service.bat     # ★ 注册开机自启（薄壳，自动 UAC 提权）
│  ├─ upgrade.bat             # ★ 平滑升级（薄壳）
│  ├─ setup.py                # 部署主体：查依赖 / 装依赖 / 生成配置 / 自检
│  ├─ launch.py               # 启动主体：读配置、打印横幅、调 waitress
│  ├─ service.py              # Windows 服务管理（NSSM：安装/卸载/状态）
│  ├─ upgrade.py              # 平滑升级（备份 → 换代码 → 装依赖 → 自检）
│  ├─ init_config.py          # 生成 config.ini（随机密钥 / 绝对路径 / 探测 soffice）
│  ├─ deploy.sh / start.sh    # Linux 一键部署（可选 systemd）与启动
│  ├─ selfcheck.py            # 启动自检
│  ├─ seed_demo.py            # 演示数据
│  ├─ smoke_test.py           # 主站端到端自检（运行后按输出“通过 N 项”为准）
│  ├─ plugin_test.py          # 插件系统自检（193 项，含安全与生命周期回归）
│  ├─ package_plugin.py       # 插件目录 → 可上传 ZIP
│  └─ sign_example.py         # SSO 签名示例（Python/Java/PHP）
├─ docs/
│  ├─ 部署手册.md             # 部署/自启/备份/升级/排障（首选）
│  ├─ 插件开发手册.md         # 插件契约、SDK、界面规范、依赖与打包
│  ├─ skills/                 # 给 AI 用的 Skill（essay-plugin：骨架 + 测试脚手架）
│  ├─ 更新日志.md             # 版本变更与升级影响面
│  ├─ 教师使用手册.md
│  ├─ SSO对接文档.md
│  └─ 验收报告.md
├─ data/                      # 运行时生成：files / preview / tmp / db
└─ logs/
```

**原文件永不放在 Web 根**：`data/files/<uuid>.<ext>`，学生与教师都通过授权端点按不透明 ID 取流（`Content-Disposition: inline`）。

---

## 3. 功能与规格对照

| 规格章节 | 实现位置 | 说明 |
|---|---|---|
| §4 权限与可见性 | `visibility.py` | 授权层（scope 命中）+ 可打开层（总开关/格式/N 天）；每个取流、心跳、成绩行端点都先过同一函数 |
| §5 上传会话 | `uploads.py` + `upload.js` | 三步向导（添加文件→识别学生→确认发布）；自动模式命中即绑本人、不再选发布范围，待确认文件默认公共资料+改绑学生搜索候选；公共模式第 3 步选范围；同名冲突跳过；导航拦截弹窗 + `popstate` + `pagehide` sendBeacon + 服务端 2h TTL 四重保障；无持久草稿 |
| §5.4 ZIP | `uploads.stage_zip` | UTF-8/GBK 回退解码、zip-slip 校验、2GB/2000 条上限、忽略 `__MACOSX`/`.DS_Store`、嵌套 ZIP 提示重传、子目录映射多级文件夹 |
| §6 自动识别 | `matching.py` | 7 位学号 + 长名优先；学号与姓名冲突转人工；`matched/unmatched/dup_name/multi_match/conflict/manual_rebound` |
| §7 多格式预览 | `student/view.html` + `view.js` + `vendor/pdfjs` | PDF/Word/PPT 统一用 **pdf.js 官方 viewer**（iframe + 工具栏：翻页/缩放/搜索，**无下载/打印/绘图按钮**），资源全部本地内置、内网可用；Word/PPT 先经 LibreOffice 转 PDF；Excel→类 Office 网格；TXT/MD 净化内联；图片/音视频原生 + `controlsList=nodownload` |
| §8 成绩下发 | `teacher_api.py` + `wizard.js` | 三步向导（上传→结构→匹配并发布）；按行绑定学生本人，匹配即发、未匹配跳过；教师可查看全部成绩行，学生只见表头 + 本人一行（卡片式） |
| §9 功能管控 | `settings_resolver.py` + `controls` 页 | 21 个开关（已移除 HTML 格式）；仅全局开关（小组/班级覆盖已下线）；学生视角预览显示生效值 |
| §10 统计心跳 | `stats.py` + `view.js` | 5s 心跳、`delta ≤ 8s`、切后台/息屏停表、`pagehide` 停止、多标签去重、刷新 +1 次 |
| §11 SSO | `sso.py` | 5 分钟时效、nonce 一次性、常量时间比较、未知学号拒绝、姓名不一致放行并记日志 |
| §12 UI | `tokens.css` / `student.css` / `teacher.css` | 浅色设计令牌（`#F1F3F7`/`#FFFFFF`/`#0B7285`）、12 栅格、960×543 精确布局、触控目标适配、8px 网格、160ms 动效、`prefers-reduced-motion` 降级；学生端成绩为自适应卡片（每行约 3-4 个、可滚动）、总览为默认首页 |
| §14 安全 | `security.py` / `previewers.py` | bcrypt、CSRF、SameSite=Lax、登录限速、Markdown 净化、SQL 全参数化、审计全量；已移除 HTML 格式支持 |
| §15 部署 | `scripts/` | 一键部署脚本（Windows/Linux）、启动脚本、配置生成、服务注册、自检、日志轮转 |

---

## 3.5 插件系统（v1.5.0+，v1.9.0 加固）

教师端新增「插件」页：**上传一个 ZIP 插件包即可安装，立即生效，无需重启服务器**。

```bash
# 打包示例插件（仓库自带打包脚本，自动排除 __pycache__）
python3 scripts/package_plugin.py wrongbook
python3 scripts/package_plugin.py demo_plugin
python3 scripts/package_plugin.py notify_demo
python3 scripts/package_plugin.py ai_comment
```

然后教师登录 →「插件」→「上传插件包」。

| 能力 | 说明 |
|---|---|
| 插件形态 | 一个独立的 Flask 应用（`create_app(ctx) -> Flask`）+ 一个 `manifest.json`，打成 ZIP |
| 宿主 API | 读取学生名单 / **文件元信息与正文** / **成绩**、读写自己的配置、读平台管控生效值、写审计、调用其它插件、**推送消息给用户**、**取用 AI 凭据**、**订阅平台事件**、**后台任务** |
| 插件间 API | `ctx.expose_api()` 暴露、`ctx.call_plugin()` 调用（同进程直调，带深度上限） |
| 插件数据库 | 插件自管：`data/plugins/<id>/data/plugin.db`，**不进主库** |
| 学生端 | 插件视图以**服务端片段注入**内联到学生端页面（**不使用 iframe**，规避平板浏览器 iframe 阉割带来的兼容问题） |
| 教师端 | 插件视图自动进入教师端左侧导航的「插件面板」分组；整页用同源 iframe 承载、片段直接内联，两种都保留主站框架 |
| 管控融合 | 功能管控页新增「插件管控」卡片，插件声明的开关在此统一管理；关闭后学生端入口即时消失 |
| 升级回滚 | 新版本加载成功才切换，失败保留旧版本；历史版本可回滚 |
| 依赖 | 不新增任何第三方依赖；插件只能用主机已装库（内网不执行 pip，缺依赖时安装会给出 `pip install` 指引） |
| 事件钩子 | `ctx.on("file.uploaded" / "file.converted" / "grade.published" / "plugin.enabled")`，异步执行不阻塞主流程 |
| 后台任务 | `ctx.jobs.submit()` 把耗时的 AI 调用挪出请求线程，前端拿 job_id 轮询进度 |
| 安全加固 | 插件 id 路径穿越拦截（曾可删 `data/`）、权限拒绝写审计、插件模块命名空间隔离、宿主会话 cookie 不透传、请求体超限返 413 |

开发文档见 **[`docs/插件开发手册.md`](docs/插件开发手册.md)**。

**四个可直接运行的示例插件**：

| 示例 | 目录 | 演示什么 |
|---|---|---|
| ① 学情速览 | `plugins_samples/demo_plugin/` | 最小骨架：读学生名单、写自己的库、暴露 API、双端视图、开关控显隐 |
| ② 错题本 | `plugins_samples/wrongbook/` | 完整业务：双向数据流、跨插件调用、bool/int/text 三种管控项、学生端 fetch 交互、平台管控叠加、CSV 导出 |
| ③ 通知推送 | `plugins_samples/notify_demo/` | **推送消息给用户**：`ctx.notify.push()` 按学生/按班/全体推送，学生端消息中心可见 |
| ④ AI 学情点评 | `plugins_samples/ai_comment/` | **自己与 AI 服务商交互**：`ctx.ai.config()` 取凭据，插件自行发请求，生成点评并推给学生 |

装上后，教师端「错题本」面板里能看到 `调用 demo_plugin.summarize() → 成功：12 名学生 / 2 个班级`，
那是跨插件调用的现场；「通知推送台」推一条消息后，学生端左侧「消息」入口红点会亮起来；
「AI 点评台」生成一条点评后，学生会在消息中心看到它。

---

## 3.6 消息中心（v1.6.0+）

学生端侧栏的未读提示从「有 N 份新内容未读」升级为「有 N 条**新消息**未读」，
点击进入**消息中心**，把三类消息聚成一页：

| 分区 | 来源 | 未读口径 |
|---|---|---|
| 插件消息 | 插件调用 `ctx.notify.push()` 推送 | 消息表里未标记已读的 |
| 新文件 | 平台文件 | 授权 ∧ 可打开 ∧ 从未成功打开 |
| 新成绩 | 平台成绩 | 在发布范围内 ∧ 从未查看 |

插件推送示例：

```python
ctx.notify.push(
    "本周有新的作文批改",
    "点击查看老师对你的最新批改详情。",
    class_name="高一(1)班",      # 或 students=[...] / all_students=True
    link="/plug/my_plugin/inbox", # 站内相对路径，外链会被丢弃
    level="info",                # info / warn / urgent
)
```

需在 manifest 声明 `"notify.push"` 权限。推送记录存在主库的 `messages` 表（平台的投递记录），
插件自己的业务数据仍然只落在插件的 SQLite。学生端点「查看」自动标记已读，
消息中心的「全部标为已读」会把**三类消息一起清掉**（插件消息更新已读时间，
文件与成绩写入确认记录，**不污染**老师的"打开次数 / 停留时长"统计）。

其它辅助脚本：

## 3.7 AI 服务接入（v1.7.0+）

教师在**教师端「AI 服务」页**填一次 AI 服务商的 **API 地址 + KEY**，
这份凭据全局一份，**平台功能与所有插件共用**。

```python
# 插件侧：声明 ai.use 权限后取凭据，自己与服务商交互
cfg = ctx.ai.config()
# {"api_base": "...", "api_key": "...", "model": "...", "timeout": 60, "enabled": True}
```

宿主只做两件事：**保管凭据**（加密落库）+ **按权限授权**。
请求怎么发、协议怎么解析、提示词怎么写，**全部由插件自己决定** ——
宿主不代转请求、不代管各家服务商协议，换服务商不用动平台。

| 事项 | 做法 |
|---|---|
| KEY 存储 | 主库存密文；解密密钥独立放 `data/db/ai_keyring.key`（权限 0600），与 `secret_key` 解耦 |
| KEY 回显 | 界面与 API 只给掩码（`sk-…7890`），不回显明文 |
| 权限门 | 未声明 `ai.use` 的插件取不到凭据（抛 `PermissionDenied`） |
| 审计 | 每次取用写审计（`plugin:<插件id>:ai_config_read`） |
| 地址校验 | 只允许 `http://` / `https://`（插件会自己发请求，`file://` 一律拒绝） |
| 总开关 | 教师关掉后，平台功能与插件都取不到凭据 |

平台侧功能用同一条路：`app.ai.chat(prompt, ...)`（OpenAI 兼容 `/chat/completions`）。
已内置一处用法：**教师端「公告」页的「AI 拟稿」**。

> 威胁模型（诚实版）：这是内网单机部署下的 at-rest 保护，防的是「只拷走数据库文件」
> 「明文 KEY 进了日志或截图」，**防不了拿到整台机器 root 的人**，不是硬件密钥箱。

其它辅助脚本：

```bash
python3 scripts/plugin_test.py       # 插件系统端到端自检（含安全/生命周期回归，按输出为准）
python3 scripts/smoke_test.py        # 主站端到端自检（按输出“通过 N 项”为准）
python3 scripts/plugin_shots.py      # 插件界面截图
python3 scripts/message_shots.py     # 消息中心截图（推送台 / 消息中心 / 一键已读）
python3 scripts/ai_shots.py          # AI 服务截图（配置页 / 点评台 / 消息中心）
python3 scripts/fake_ai.py 8899      # 假 AI 服务端（本地联调用，不调真实服务商）
python3 scripts/package_plugin.py X  # 打包插件目录为可上传的 ZIP
```


## 3.8 教师端插件面板（v1.8.0+）

此前各插件的教师端页面是彼此独立的整页：老师得自己记住「通知推送台在哪、AI 点评台在哪」，
点进去连主站导航都没了。这版把插件页面统一收进**教师端左侧导航**。

| 项 | 说明 |
|---|---|
| 入口位置 | 左侧导航「插件」→「插件面板」分组，逐个列出插件声明的教师端页面 |
| `mode: "page"` | 插件照旧返回完整 HTML 文档，宿主用**同源 iframe** 承载（CSS/JS 不受影响），高度自动贴合内容 |
| `mode: "inline"` | 插件返回片段，直接**内联**到教师端内容区（与学生端同一套机制，全程无 iframe） |
| 进入路径 | `/teacher/plug/<插件id>/<视图key>`，仅登录教师可访问 |
| 导航状态 | 进去后左侧导航保留、当前插件入口高亮；顶栏标题与面包屑标明来源插件，另给「↗ 新标签打开」 |
| 联动 | 插件停用/卸载 → 入口自动消失；`visible_control` 管控项关掉 → 入口隐藏 |
| 插件侧改动 | **零**。manifest 里声明 `teacher_views` 即可，其余照旧 |

「插件管理」页的「打开面板」按钮现在也指向同一个集成视图（原来跳插件根路径 `/plug/<id>/`，
而多数插件没定义根路由，点开是 404）。


## 4. 关键实现说明

### 4.1 上传会话（§5）
1. 进入 `/teacher/upload` 即创建 `upload_sessions` 记录 + `data/tmp/<token>/` 目录（TTL 2h）。
2. 文件逐个进入暂存（ZIP 即时解压），自动识别结果直接内联显示，重名/冲突可改绑。
3. 底部常驻「确认上传（N）」：单事务内把 tmp 文件移入正式存储、写 `files`、写 scope targets、`sent_at = now`、触发转换队列。
4. **离开即丢弃**：应用内导航点击拦截 → 自定义弹窗；浏览器返回 → `popstate` 守卫；关页 → `pagehide` + `sendBeacon('/api/upload-session/abort')`；进程被杀 → 服务端 10 分钟一次的 TTL 清理兜底。全过程**不依赖** `beforeunload`。

### 4.2 可见性引擎（§4）
```python
授权层: status='published' 且 scope 命中（none/grade/class|multi_class/group/multi_student/single）
可打开层: preview_master → fmt_* → view_window_days（成绩豁免）
```
置灰项仍出现在列表/搜索/收藏，但不可打开、不计入未读；`GET /api/file/<id>/stream` 返回 403 + 原因码。
成绩行在服务端按学号过滤后才序列化，响应体中永不含他人行。

### 4.3 心跳与 ±5s（§10）
- 预览成功加载 → `POST /api/view/start`（`open_count+1`，写 first/last，创建 session）
- 每 5s `POST /api/view/beat`；服务端 `delta = min(now-last_beat, 8s)`，仅上次 `visible=1` 时累加
- `visibilitychange → hidden` 发送 `visible:false`（停止累加但保留 session，回到前台可续）；`pagehide → sendBeacon('/view/stop')`
- 杀后台最多损失 5s；同 (学生,文件) 新 session 会置旧 session 为 inactive，避免多标签重复计时
- 成绩只记 `first_open/last_open/open_count`，**无时长字段**

### 4.4 预览管线（§7）
| 格式 | 管线 | 学生端 |
|---|---|---|
| PDF | 授权流式（Range） | pdf.js 官方 viewer：工具栏、翻页、缩放、搜索（无下载/打印按钮），全部同源本地资源 |
| Word / PPT | LibreOffice → PDF（入库后异步，2 并发） | 转 PDF 完成后与 PDF 完全同预览路径，不再自造渲染 |
| Excel | openpyxl / xlrd → 结构化数据 | 类 Office Online 网格（列标/行号/公式栏/sheet 标签/选中高亮），合并单元格保留，>500 行截断并提示 |
| TXT / MD | 编码探测（UTF-8/GBK…）/ markdown-it | 内联排版，字号 14/16/18/20 |
| 图片 / 音频 / 视频 | 授权流式 | canvas 灯箱 / `<audio>` / `<video playsinline>`，均禁下载 |

H.265 不在实测支持清单：播放失败会显示「当前设备无法播放此视频编码，请联系教师转为 H.264 MP4」。

### 4.5 SSO（§11）
```
GET /sso/login?sid=2023001&name=张三&ts=1764230400&nonce=<32位>&sign=<HMAC>
sign = hex(HMAC_SHA256(secret, "sid={sid}&name={name}&ts={ts}&nonce={nonce}"))
```
校验顺序：`sso_enabled` → 参数齐全 → `ts` 时效 ≤300s → **常量时间比较签名** → `nonce` 未用过（用后即焚）→ 学号在名单且启用 → 建会话 → 首登强制改密。
（与 `docs/SSO对接文档.md` 一致：先验签、后消耗 nonce，避免伪造请求烧掉合法 nonce。）
详见 `docs/SSO对接文档.md`，`scripts/sign_example.py` 可直接生成可用测试链接。

---

## 5. 配置说明（config.ini）

| 段 | 键 | 默认 | 说明 |
|---|---|---|---|
| server | host / port | 0.0.0.0 / 8000 | 监听地址与端口 |
| storage | data_dir | ./data | 原文件/预览/暂存/数据库根目录 |
| security | secret_key | 必改 | 会话签名密钥（改后所有登录失效） |
| security | sso_secret | 必改 | 与教学平台一致的共享密钥 |
| security | session_days | 30 | 长期登录（平板一人一台） |
| limits | max_file_mb / max_audio_mb / max_video_mb / max_zip_mb | 50 / 500 / 1024 / 1024 | 各类上限。HTTP 请求体上限（MAX_CONTENT_LENGTH）= 这四者的最大值 + 16MB，调大任一上限后更大的文件才能传得上来 |
| limits | zip_max_total_mb / zip_max_entries | 2048 / 2000 | 解压炸弹防护 |
| upload | session_ttl_hours | 2 | 暂存 TTL（到期自动丢弃未确认的暂存文件） |
| security | secret_key / sso_secret | — | **禁止保留示例占位串**（`change-me*`）；留空或写占位串时程序会自动生成随机密钥 |
| convert | soffice_path | soffice | Windows 形如 `C:\Program Files\LibreOffice\program\soffice.exe` |
| convert | workers / timeout_seconds / retry | 2 / 120 / 1 | 转换线程池 |

修改后重启服务生效。

---

## 6. 自检与验收

```bat
:: 启动自检（LibreOffice / 字体 / 目录 / 磁盘 / 端口 / 表结构 / PDF.js）
python scripts\selfcheck.py

:: 端到端自动化自检（独立临时库，覆盖项数以脚本输出为准）
python scripts\smoke_test.py
```

`smoke_test.py` 覆盖：教师首登强制改密 → 名单新增/Excel 导入 → 文件夹 → 上传暂存与自动识别（长名优先、重名、学号冲突）→ 确认上传计数 → 学生登录改密 → 列表/未读 N → 流式与 Range → 打开计数与心跳 → 收藏 → 越权拦截 → 格式开关置灰且不计未读 → 成绩上传/解析/匹配/确认（按行绑定、匹配即发、冲突跳过）→ 学生只见本人行 → 改权限清绑定、我的报告↔班级与年级资料迁移 → 撤回终态 → 删除/回收站/清空 → 统计与 CSV(BOM)/XLSX 导出 → SSO 成功/重放/错签/未知学号/过期 → 停用即踢会话 → 多页面渲染。

真机（安卓平板 960×543）仍需人工过一遍：`docs/验收报告.md` 中有勾选清单。

---

## 7. 已知风险与限制（交付说明，务必知悉）

1. **HTTP 内网、不做 HTTPS**：局域网内明文传输，需保证内网可信；`crypto.subtle` 在 HTTP 下不可用，故 SSO 签名只能服务端做。
2. **不做备份**：SQLite 与文件都在单机磁盘，请自行定期复制 `data/` 目录；磁盘损坏即数据丢失。
3. **视频不转码不检测**：承诺 MP4(H.264/AAC)、WebM(VP9/AV1)；H.265 需实机验证，失败给明确提示。
4. **PDF 字体**：LibreOffice 转换的 PDF 会嵌入字体，正常显示；若上传的 PDF 使用**未嵌入的中文字体**，需 `app/static/vendor/pdfjs/web/cmaps/` 下的 CMap（已附带 GB/日/韩常用 CMap）。仍缺字时可让教师另存为「嵌入字体」的 PDF。
5. **iframe 说明**：学生端 PDF/Word/PPT 预览使用同源 iframe 加载内置 pdf.js viewer（工具栏精简版），CSP 已放行 `frame-src`/`worker-src`；该 iframe 仅加载本地静态资源与学生有权访问的文档流，无外部内容。
6. **Excel 预览**：单表最多渲染 500 行（超出提示），合并单元格保留，公式显示缓存值。
7. **回收站不可还原**：删除只标记 `status='deleted'`，清空才物理删除并保留统计快照。
8. **日志**：按天写入 `logs/`（需配合 Waitress/系统重定向），建议用 NSSM 的日志轮转或任务计划清理 30 天前文件。

---

## 8. 常见问题

**Q：Word/PPT 一直显示「转换中」？**
A：确认 `config.ini` 的 `soffice_path` 指向 `soffice.exe`；`scripts\selfcheck.py` 会检测。教师端仪表盘会列出「转换失败」并支持重试。

**Q：学生看不到刚上传的文件？**
A：三种可能：① 权限是「不设置（仅教师）」；② 文件名未被识别（去「文件管理 → 仅教师（待处理）」改绑或设公共权限）；③ 格式开关或 N 天窗口把它置灰了（学生端会显示具体原因）。

**Q：上传页刷新后文件没了？**
A：这是设计如此——暂存只存在于上传会话中，退出/刷新即丢弃，需重新上传。

**Q：统计里有文件但找不到原文件？**
A：文件被删除或清空回收站后，统计按 `title_snapshot`/`class_snapshot` 继续展示，这是规格要求。

**Q：忘记教师密码？**
A：停服务后执行 `python -c "from app.security import hash_password; print(hash_password('newpass'))"`，把结果写入 `teacher.password_hash`，并把 `must_change_pw` 置 0。

---

## 9. 版本

**当前版本 v1.9.0**。版本脉络：v1.0 首版（基于《实施规格书 v1.0-final》）→ v1.1 浅色主题与一键部署 → v1.2 子路径部署 → v1.3 预览性能与交互 → v1.4 上传向导三步化、文件与统计合并、成绩按行绑定、pdf.js 官方 viewer、学生端总览页与卡片式成绩、系统改名「学情中心」→ v1.5 插件系统（上传 ZIP 即装即用）→ v1.6 消息中心（插件推送 + 新文件 + 新成绩三类聚合）→ v1.7 AI 服务（教师填一次 API 地址与 KEY，平台与插件共用）→ v1.8 教师端插件页面并入左侧导航 → v1.9 插件系统安全与能力加固（路径穿越、权限审计、模块隔离、files/grades/事件/后台任务、管控项新类型、开发手册与 Skill）。完整变更见 `docs/更新日志.md`。
如需变更业务口径，请先更新规格书版本号并书面确认。
