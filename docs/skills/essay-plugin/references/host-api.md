# 宿主 SDK（`ctx`）全表

插件入口 `create_app(ctx)` 拿到的 `ctx` 就是全部能力面。**只用 `ctx`，不要 import 宿主模块。**

```python
def create_app(ctx):
    app = Flask(__name__)
    ...
    return app          # 必须返回一个 Flask 实例
```

---

## 0. 信任边界（先读，决定你的安全设计）

| 事实 | 含义 |
|---|---|
| 插件与主站**同进程** | 能 `import` 宿主任何模块、读 `ctx.app.config["SECRET_KEY"]`、读 `ctx.main_db_file` |
| 权限门只拦 **SDK 方法** | `ctx.platform.settings.set()` 会被拦；`ctx.main_execute("UPDATE settings ...")` **不会** |
| 插件 = 服务器权限代码 | 能读写任意文件、发任意网络请求、跑任意长的时间 |
| 唯一的真防线 | **只安装可信来源的插件包** |

所以：权限声明是"交代意图 + 防手滑"，**不是沙箱**。写插件时按"我有服务器权限"来写，但**不要**用这个权限去绕过 SDK（主库结构一变就崩）。

---

## 1. 身份（由主站会话注入，插件无法伪造）

| 成员 | 类型 | 说明 |
|---|---|---|
| `ctx.identity` | `dict` | `{"role": "student"/"teacher"/None, "sub": 学号或 "1"}` |
| `ctx.is_teacher` / `ctx.is_student` | `bool` | |
| `ctx.student` | `dict \| None` | 当前学生行（已去掉 `password_hash` / `session_epoch`） |
| `ctx.teacher` | `dict \| None` | `{"id": 1, "username": ...}` |

未登录访问 `/plug/*` 会被宿主直接 403，插件里通常不用再判空；但**建议仍判一次**（纵深防御）。

---

## 2. 学生名单（`students.read`）

```python
ctx.students.list(class_name=None, keyword=None, active_only=True)  # -> list[dict]
ctx.students.get(student_id)     # -> {"id","name","class_name","exam_no","is_active"} | None
ctx.students.count(class_name=None) -> int
ctx.students.classes()           # -> ["高一(1)班", ...]（去重、按名排序）
```

- `keyword` 同时匹配姓名与学号（子串）。
- `active_only=False` 会带出已停用学生（做历史统计时才需要）。

---

## 3. 平台文件（`files.read`）

```python
ctx.files.list(student_id=None, class_name=None, kind=None, limit=50)  # -> list[dict]
ctx.files.get(file_id, *, as_student=None)     # -> dict | None
ctx.files.text(file_id)                        # -> str（仅纯文本条目 / txt / md，最多读 512KB）
ctx.files.preview_url(file_id)                 # -> "/view/<id>"（已带 base_path）
ctx.files.can_view(file_id, student_id)        # -> bool
```

返回字段：`id / kind / title / fmt_key / ext / size / sent_at / preview_status / bound_student_id / scope_type / folder_id`；
学生视角额外带 `openable / reason / unread`。**不含** `storage_path` 这类服务器路径。

- 传 `student_id`：只返回**该生可见**的文件（授权范围 + 预览开关 + 时间窗口，与主站同一套判定）。
- 不传：教师视角的全部已发布文件，可用 `class_name` 粗筛。
- `kind`：`"file"`（上传文件）/ `"note"`（纯文本条目）。
- 想展示 PDF/Word：直接 `<a href="{{ ctx.files.preview_url(fid) }}">`，**不要**在插件里再塞 pdf.js。

---

## 4. 平台成绩（`grades.read`）

```python
ctx.grades.list(student_id=None, class_name=None, limit=20)   # -> list[dict]
ctx.grades.rows(grade_id)                                     # -> [{"student_id","header","values"}]
```

- 学生视角：`{"id","title","sent_at","unread","openable"}`（只含**已发布且该生可见**的）。
- 教师视角：`{"id","title","sent_at","scope_type"}`。
- `rows()` 只返回**已匹配到学生**的行；`header` 是列表头，`values` 与表头一一对应。

---

## 5. 插件自己的配置（无需权限）

```python
ctx.settings.get(key, default=None)   # 值以 JSON 存在插件自己的库
ctx.settings.set(key, value)
ctx.settings.has(key)                 # -> bool，键是否存在（教师是否显式设过）
ctx.settings.delete(key)              # 删键，让 get() 回落到 manifest 默认值
ctx.settings.all()                    # -> dict
```

- 存在 `data/plugins/<id>/data/plugin.db` 的 `plugin_settings` 表，主库零感知。
- **`get()` 在键不存在时会回落到 `manifest.controls` 里声明的 `default`**，
  所以 `ctx.settings.get("enabled")` 直接就能读到 manifest 的默认值（不会返回 `None`）。
  调用方显式传了非 `None` 的 `default` 时以调用方为准。
- 想区分「老师没设过」和「老师设成了默认值」，用 `has()` 而不是判断值是否为空 ——
  默认值本身可能是 `True` / `20` 这类非空值。
- 「恢复默认」要用 `delete()` 删键，**不要** `set(key, "")`：
  写了空串之后 `get(key, <manifest default>)` 会一直返回空串，默认值永远回不来。
- 读管控项时**按 manifest 声明的类型再转一次**（`bool`/`int`/`str`），值可能是历史遗留的字符串：

```python
spec = next((c for c in ctx.manifest.controls if c.key == "limit"), None)
val = ctx.settings.get("limit", spec.default if spec else 10)
val = int(val) if spec and spec.type == "int" else val
```

---

## 6. 平台功能管控（`settings.read` / `settings.write`）

```python
ctx.platform.settings.effective(student_id=None)  # -> {"file_list_show": True, "view_window_days": 0, ...}
ctx.platform.settings.set(key, value)             # 只能改平台已定义的键（DEFAULTS）
```

- 平台只维护**全局**一层，`student_id` 参数目前被忽略（保留是为了将来）。
- 可读的键：`sso_enabled / announcement_show / unread_show / file_list_show / search_show / sort_show / folders_show / favorites_show / grades_show / preview_master / fmt_* / view_window_days`。
- `set()` 会对 bool/int 做类型收敛，并写审计（`plugin:<id>:platform_settings_update`）。
- 典型用法：平台关了 `preview_master`，插件就别再放"打开预览"按钮。

---

## 7. 推送消息（`notify.push`）

```python
ctx.notify.push(title, body="", *, students=None, class_name=None,
                all_students=False, link="", level="info") -> int   # 实际收到的人数
ctx.notify.list_for(student_id, limit=20)   # 该生收到的**本插件**消息
ctx.notify.unread_count(student_id)         # 该生**本插件**未读数
```

规矩：

- **只需要 `notify.push` 一个权限**（内部走私有查询，不再借用 `students.read`）。
- `title` 必填（≤200 字），`body` ≤2000 字；收件人三选一（可叠加），不在名单的会被丢弃。
- `link` 只允许 `/plug/<你自己的 id>/...` 或 `/view/<file_id>`；其它（含 `https://`、`//host`、`/teacher/...`）会被**丢弃并记警告**。
- `level`：`info` / `warn` / `urgent`。
- 消息落主库 `messages` 表（投递记录），学生端「消息」页聚合展示；业务数据仍在你自己的库。
- `list_for` 与 `unread_count` **同口径**（都按本插件过滤）。

---

## 8. AI 凭据（`ai.use`）

```python
ctx.ai.config()   # -> {"api_base","api_key","model","timeout","enabled"}
ctx.ai.ready()    # -> bool（只看开关与配置是否齐备，不取 KEY）
```

- 返回**明文 KEY**，由插件自己发请求；宿主不代转、不代管各家协议。
- 每次取用写审计（`ai_config_read`）；教师端关掉 AI 总开关后 `enabled=False`。
- 前端**不能**直连第三方（CSP `connect-src 'self'`），必须由插件后端调用。

---

## 9. 事件订阅

```python
ctx.on("file.uploaded", handler)     # handler(payload: dict)
```

| 事件 | 触发点 | payload |
|---|---|---|
| `file.uploaded` | 教师确认上传后，每个新文件一次 | `file_id` / `title` / `fmt_key` / `scope_type` |
| `file.converted` | 预览转换完成（含视频转码、判定无需转换） | `file_id` / `status` |
| `grade.published` | 成绩发布后 | `grade_id` / `title` / `students` |
| `plugin.enabled` | 任一插件被启用 | `id` / `version` |
| `plugin.disabled` | 任一插件被停用 | `id` |

- 处理器在**后台线程池**（4 线程）执行，不阻塞主流程；异常只写插件日志。
- 未知事件名 → `ValueError`；非 callable → `TypeError`。
- 订阅写在 `create_app()` 里（停用/卸载自动解除）。
- 处理器里**不要**做 30 秒以上的同步等待，转手丢给 `ctx.jobs`。

---

## 10. 后台任务

```python
jid = ctx.jobs.submit(fn, *args, title="批量点评", timeout=0, **kwargs)  # -> str
ctx.jobs.status(jid)     # {"id","title","state","progress","result","error","submitted_at","started_at","finished_at","timeout"}
ctx.jobs.progress(0.4)   # 在任务函数里上报；不传参 = 读取
ctx.jobs.cancel(jid)     # 只有还在排队时能取消
```

- `state`：`queued / running / done / error / timeout`。
  `timeout>0` 时，任务跑完后若实际耗时超过它，`state` 标为 `timeout`（而不是 `done`）。
  同进程线程**无法被强制终止**，所以只标记状态、**不会** kill 函数 ——
  要真正中止请在循环里查 `ctx.jobs.progress()` 或自行设超时。
- 每插件 **2 并发**、排队上限 **50**（超了 `RuntimeError`）；只保留最近 200 条记录。
- 任务线程结束会关闭该线程的插件连接，所以任务内部要自己 `ctx.db()` 现取。
- 任务里 `ctx.identity` / `ctx.student` / `ctx.teacher` 都是 `None`（没有请求上下文），
  写 `if not ctx.is_teacher: return` 会静默失效 —— 需要身份请在请求里取好再传参。

---

## 11. 宿主信息 / 角标 / 排障

```python
ctx.host.version        # "1.9.0"
ctx.host.base_path      # "" 或 "/battle"
ctx.host.url_for("/view/abc")   # -> "/battle/view/abc"
ctx.host.url_for("api/x")       # -> "/battle/plug/<你的id>/api/x"（自己的接口）
ctx.badge(3)            # 教师端左导航入口的数字角标（0 = 不显示，挂在该插件第一个 teacher_view 上）
ctx.debug()             # 排障快照；需 config.ini [plugin] debug = 1，否则只返回提示
```

`ctx.debug()` 在开启后返回：插件信息、宿主版本、权限、请求方法/路径、身份、已订阅事件、最近 10 个任务。

---

## 12. 日志 / 审计 / 杂项

```python
ctx.log("msg", level="info")     # debug/info/warn/error → data/plugins/<id>/logs/plugin.log（5MB×3 轮转）
ctx.audit("action", "detail")    # 写平台审计，需 audit.write；动作码自动加 plugin:<id>: 前缀
ctx.escape(text)                 # HTML 转义（输出用户输入时用；Jinja 模板已自动转义）
ctx.csrf_token()                 # 当前请求的 CSRF 令牌（传给模板）
ctx.now()                        # "2026-12-05 09:30:00"
ctx.monotonic()                  # 计时用
```

日志会显示在教师端「插件」页「日志」弹窗，也是排障第一入口。

---

## 13. 插件间 API

```python
# 暴露方（写在 create_app 里）
ctx.expose_api("summary", summary_fn)     # 名字必须同时在 manifest.apis 里

# 调用方
ctx.call_plugin("other_plugin", "summary", class_name="高一(1)班")
ctx.list_plugins()   # [{"id","name","version","apis":[...]}]
```

- 同名重复暴露 → `ValueError`（不静默覆盖）；暴露了但没声明 → **拒绝加载**；声明了没实现 → 只是告警。
- 同进程直调，无网络开销；嵌套深度上限 **5**，超出 `PluginApiError`。
- 目标插件不存在 / 没暴露该 API → `PluginApiError`（消息里会列出已暴露的 API）。
- 调用成功/失败都计入对方的 `calls` / `errors`（教师端看板用）。

---

## 14. 插件自己的数据库

```python
ctx.db()            # sqlite3.Connection（线程局部，WAL，row_factory=Row）
ctx.db_path()       # -> data/plugins/<id>/data/plugin.db
ctx.close_db()      # 宿主每个请求结束会自动调用，插件一般不用管
```

- **每请求现取**，不要存全局/闭包；请求结束宿主会关掉。
- 表自己建（`CREATE TABLE IF NOT EXISTS`），建议在 `create_app()` 里建一次。
- 写操作 `isolation_level=None`（自动提交），不需要 `commit()`。
- **宿主已自动 `close_db()` 的三处**：① 插件 HTTP 请求结束（`proxy.dispatch`）；
  ② 后台任务函数跑完（`_Job._run` 的 `finally`）；③ 事件处理器跑完（`_run_event` 的 `finally`）。
  这三处都是**线程局部**的（只关当前线程自己那条连接），所以常驻线程池复用线程也不会串库。
  插件自己新起的线程 / `threading.Timer` 里用完 `ctx.db()` 需要自行 `ctx.close_db()`。

---

## 15. 应急出口：主库直查（**不推荐**）

```python
ctx.main_conn()                     # 主库 sqlite3 连接
ctx.main_query(sql, args=())        # 直查（第一次调用会写一条 WARNING 到插件日志）
ctx.main_query_one(sql, args=())
ctx.main_execute(sql, args=())      # 写入需自己注意 busy_timeout
ctx.main_db_file                    # 主库文件路径
```

**不受权限门保护**，主库结构一变就崩，也绕过了可见性判定。只在 SDK 确实没覆盖时用，并在注释里写清楚为什么。

| 需求 | 该用 | 不该用 |
|---|---|---|
| 读学生名单 | `ctx.students.*` | `main_query("SELECT * FROM students")` |
| 读文件清单 | `ctx.files.*` | `main_query("SELECT * FROM files")` |
| 读成绩 | `ctx.grades.*` | `main_query("SELECT * FROM grade_rows")` |

---

## 16. 异常对照

| 异常 | 触发 | 怎么处理 |
|---|---|---|
| `PermissionDenied`（继承 `PermissionError`） | 调用了 manifest 未声明的能力 | 补声明；宿主同时写审计 `permission_denied` |
| `ValueError` | `expose_api` 重名/空名、`ctx.on` 未知事件、`notify.push` 缺标题/无收件人 | 修代码，别 try/except 吞掉 |
| `TypeError` | `expose_api` 第二参数不是 callable、`ctx.on` handler 不是 callable | 同上 |
| `PluginApiError` | 插件互调失败（不存在/未暴露/层级过深） | 调前用 `ctx.list_plugins()` 判一下 |
| `RuntimeError` | 后台任务排队超过 50 | 前端提示稍后再试 |
| `KeyError` | `platform.settings.set()` 用了平台没定义的键 | 只用 §6 列出的键 |

---

## 17. 反模式清单

1. **捕获连接**：`conn = ctx.db()` 放模块级/闭包 → 多线程串库、第二次请求 `Cannot operate on a closed database`。
2. **请求里跑长任务**：30 秒 AI 调用占死 1/16 线程 → 用 `ctx.jobs.submit()`。
3. **用 `main_query` 读业务表** → 绕过可见性、主库改结构就崩。
4. **`import helper`** 而不是 `from . import helper` → 请求期 `ModuleNotFoundError`。
5. **暴露 API 不写 manifest** → 装不上（这是故意的，防"文档说没暴露、其实全暴露"）。
6. **把 token 写进 JS 常量** → 页面源码可见；敏感值放 `controls` 的 `secret` 项或插件库。
7. **信任 `link` 里的外部地址** → `notify.push` 会丢弃，学生点了没反应。
8. **在事件处理器里同步等 AI** → 占满 4 个事件线程，其它事件被拖住。
