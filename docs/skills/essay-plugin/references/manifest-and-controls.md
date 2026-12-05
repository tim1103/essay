# manifest.json 字段、校验规则、管控项设计

`manifest.json` 是插件与宿主的唯一契约：**宿主只校验、不解释**。校验失败在安装那一刻就报错（400），不会等到运行时。

---

## 1. 字段总表

| 字段 | 必填 | 类型 | 约束 |
|---|---|---|---|
| `id` | ✅ | str | `^[a-z][a-z0-9_]{2,31}$`（小写字母开头，3~32 位）。**装完就不能改**，改了等于另一个插件 |
| `name` | ✅ | str | ≤40 字，显示在教师端导航与管控页 |
| `version` | ✅ | str | `^\d+(\.\d+){0,2}$`，如 `1.0` / `1.0.2` |
| `entry` | ✅ | str | `模块名:函数名`，如 `plugin:create_app`；模块名可带子目录 `sub.mod:create_app` |
| `author` | | str | ≤60 字 |
| `description` | | str | ≤400 字，插件列表里显示 |
| `permissions` | | list[str] | 只能取白名单里的值（§2.3），不能重复 |
| `apis` | | list[obj] | `{"name","desc","params"}`；`name` 唯一，必须与 `ctx.expose_api()` 一致 |
| `teacher_views` | | list[obj] | 见 §4 |
| `student_views` | | list[obj] | 见 §4 |
| `controls` | | list[obj] | 见 §3（这是给老师用的开关） |
| `requirements` | | list[str] | PEP 508 写法，只校验不安装（§5） |

`manifest.json` 本身 ≤256KB；UTF-8 编码。

---

## 2. 校验规则（逐条）

### 2.1 顶层

| 情况 | 结果 |
|---|---|
| 不是 JSON 对象 | 400 `manifest.json 内容必须是 JSON 对象` |
| 缺 `id` / `name` / `version` / `entry` | 400，指明缺哪个 |
| `id` 含大写、连字符、`..` | 400（`id 非法：需以小写字母开头…`） |
| `permissions` 有未知项 | 400，并列出可用权限 |
| `permissions` 重复 | 400 |

### 2.2 视图

| 情况 | 结果 |
|---|---|
| 缺 `key` / `title` | 400 |
| 同组内 `key` 重复 | 400 |
| `mode` 不是 `inline` / `page` | 400 |
| `path` 不以 `/` 开头 | 自动补 `/` |
| `path` 含 `..` 或非 `[A-Za-z0-9_-./]` | 400（防穿越、防 `http://`） |
| `hidden: "false"`（字符串） | 按 `false` 处理（不会踩 `bool("false") == True` 的坑） |
| `order: "abc"` | 400 `order 必须是整数` |
| `visible_control` 指向不存在的管控项 | **400**（否则入口永远可见，静默失效最难查） |

排序：`(order, key, pid)`，`order` 小的在前，默认 100。

### 2.3 权限白名单

| 权限码 | 对应能力 |
|---|---|
| `students.read` | `ctx.students.*` |
| `files.read` | `ctx.files.*` |
| `grades.read` | `ctx.grades.*` |
| `settings.read` | `ctx.platform.settings.effective()` |
| `settings.write` | `ctx.platform.settings.set()` |
| `audit.write` | `ctx.audit()`（SDK 自己的留痕不占这个权限） |
| `notify.push` | `ctx.notify.*` |
| `ai.use` | `ctx.ai.*` |

未声明就调用 → `PermissionDenied`（继承 `PermissionError`）+ 审计 `plugin:<id>:permission_denied`。

### 2.4 管控项

| 情况 | 结果 |
|---|---|
| 缺 `key` / `label` | 400 |
| `key` 不匹配 `^[a-zA-Z_][a-zA-Z0-9_]{0,63}$` | 400 |
| 同插件内 `key` 重复 | 400 |
| `type` 不在 `bool/int/text/textarea/select/secret` | 400 |
| `int` 的 `min > max` | 400 |
| `select` 没有 `options` 或为空 | 400 |
| `select` 的 `default` 不在 `options` 里 | 400 |
| `bool` 的 `default` 写成 `"false"` | 正确理解为 `false` |
| `rows` | 收敛到 2~20 |
| `max_len` | 收敛到 1~20000 |

---

## 3. 管控项：细化到什么程度

### 3.1 一条判断标准

> **一个管控项 = 老师在「功能管控 → 插件管控」里能一眼看出"关掉之后哪里会变"的一件事。**

看不见后果的开关，等于给运维挖坑：老师不敢关，关了又不知道坏了什么。

### 3.2 该做 / 不该做

| ✅ 适合 | ❌ 不适合 |
|---|---|
| 学生端入口是否显示（配 `visible_control`） | HTTP 超时、重试次数、连接池大小 |
| 是否允许学生提交/修改 | 数据库批量大小、事务隔离级别 |
| 展示哪些字段、哪种排序（`select`） | 内部缓存 TTL |
| 提示词、语气、模型档位（`textarea` / `select`） | UA 字符串、日志级别 |
| 第三方服务的 token / 接口地址（`secret` / `text`） | 你已经写死且不会变的常量 |
| 每日推送上限、点评字数上限（`int`） | 每个 SQL 参数都开一个 |

### 3.3 数量与分层

| 层 | 谁管 | 例子 |
|---|---|---|
| **平台管控**（主站 `settings`） | 平台运维，影响所有插件 | `preview_master`、`view_window_days`、`fmt_pdf` |
| **插件管控**（你的 `controls`） | 任课老师，只影响你这个插件 | 「学生端入口」「点评风格」 |

- 一个插件 **0~3 个**管控项是常态；超过 5 个应合并（用 `select` 选"模式"）或砍掉。
- 平台已经有的开关**不要**重复造（例如"是否允许预览"用 `ctx.platform.settings.effective()["preview_master"]` 读，不要再开一个自己的）。

### 3.4 六种类型

| type | 教师端控件 | 额外字段 | 说明 |
|---|---|---|---|
| `bool` | 开关（开启/关闭） | — | 最常用；默认值取"克制"侧 |
| `int` | 数字输入 | `min`（默认 0）、`max`（默认 100000） | 保存时自动 clamp |
| `text` | 单行输入 | `max_len`（默认 2000） | |
| `textarea` | 多行输入 | `rows`（默认 4，2~20）、`max_len`（默认 4000） | 提示词、模板 |
| `select` | 下拉 | `options: [{"value","label"}]`（必填） | 模式/档位 |
| `secret` | 掩码输入 + 清空按钮 | `max_len`（默认 2000） | **只是界面掩码**，值仍明文存插件库 |

> `secret` 不是加密存储。真正要加密请自己在插件里处理（本项目没有内置 KMS）。

### 3.5 写法模板

```json
{
  "key": "student_entry",
  "label": "学生端入口",
  "desc": "关闭后学生端不再显示「我的错题」，数据保留",
  "type": "bool",
  "default": true
}
```

- `label` ≤ 12 字，名词短语（教师端表格第一列，太长了换行难看）。
- `desc` 写**后果**，不写实现："关闭后学生端入口消失，已收集的数据保留"。
- `default` 取"安全/克制"侧：会打扰学生或花钱的能力（推送、AI 点评）默认 `false`。

```json
{ "key": "style", "label": "点评风格", "desc": "影响 AI 生成点评的语气", "type": "select",
  "options": [{"value": "warm", "label": "鼓励为主"}, {"value": "strict", "label": "严格指出问题"}],
  "default": "warm" }

{ "key": "prompt", "label": "提示词", "desc": "留空使用默认提示词", "type": "textarea",
  "rows": 6, "max_len": 2000, "default": "" }

{ "key": "daily_limit", "label": "每日推送上限", "desc": "超过后当天不再推送，防止刷屏",
  "type": "int", "min": 1, "max": 50, "default": 5 }

{ "key": "api_token", "label": "第三方 Token", "desc": "仅用于调用 XX 服务", "type": "secret" }
```

### 3.6 `visible_control`：把入口和开关绑起来

```json
"student_views": [
  {"key": "mine", "title": "我的错题", "path": "/mine", "mode": "inline",
   "visible_control": "student_entry"}
]
```

- 值为假 → 学生端 tab / 教师端导航项**直接消失**（不是置灰）。
- 值存在插件自己的库里，重启后仍然生效。
- 只能指向**本插件** `controls` 里已声明的 `key`，否则安装直接 400。
- 老师关掉入口后，学生仍可直接访问 `/plug/<id>/mine`（宿主只按角色拦，不按管控项拦）；插件自己要在路由里再判一次：

```python
@app.get("/mine")
def mine():
    if not ctx.settings.get("student_entry", True):
        return "该功能已关闭", 403
```

### 3.7 教师端呈现

「功能管控」页底部「插件管控」卡片，按插件分组：

```
插件名（分组行）
  功能（label + 灰字 desc）        状态（控件）
  学生端入口                         [开关]
  点评风格                           [下拉]
```

- 只显示**已启用**插件的管控项；停用后整组消失。
- 保存走 `PUT /api/plugins/controls`，值写入插件库，**立即生效**（下次读取就是新值）。
- `secret` 项：界面显示 `••••••`，留空提交表示"不修改"，点「清空」才置空。

### 3.8 读值代码

```python
def ctl(key):
    spec = next((c for c in ctx.manifest.controls if c.key == key), None)
    default = spec.default if spec is not None else None
    value = ctx.settings.get(key, default)
    if spec is not None and spec.type == "bool":
        return bool(value)
    if spec is not None and spec.type == "int":
        try:
            return int(value)
        except (TypeError, ValueError):
            return spec.default
    return value
```

**不要**直接 `ctx.settings.get("limit")` 就拿去算：库里可能是历史遗留的字符串 `"5"`。

---

## 4. 视图字段

| 字段 | 默认 | 说明 |
|---|---|---|
| `key` | — | 唯一标识；学生端 tab 参数是 `plug_<pid>_<key>`，教师端 URL 是 `/teacher/plug/<pid>/<key>` |
| `title` | — | 导航/标签文字（建议 ≤8 字） |
| `path` | `/` | 插件内的路由路径，必须以 `/` 开头 |
| `mode` | `inline` | `inline` 片段注入；`page` 整页（学生端顶层跳转、教师端 iframe） |
| `hidden` | `false` | `true` 则不在导航出现（仍可直接访问，适合"详情页"） |
| `order` | `100` | 多个入口的排序，小的在前 |
| `visible_control` | `""` | 绑定的管控项 key；空 = 始终可见 |

常见组合：

```json
"teacher_views": [
  {"key": "panel", "title": "错题本", "path": "/panel", "mode": "inline", "order": 50},
  {"key": "detail", "title": "错题详情", "path": "/detail", "mode": "page", "hidden": true}
],
"student_views": [
  {"key": "mine", "title": "我的错题", "path": "/mine", "mode": "inline",
   "order": 60, "visible_control": "student_entry"}
]
```

---

## 5. `requirements` 怎么写

安装时只做**比对**，不会执行 pip。解析用 `packaging`（PEP 508）：

| 写法 | 结果 |
|---|---|
| `"Flask>=3.0"` | ✅ |
| `"Flask==3.1.3"` | ✅ 精确版本 |
| `"flask[async]>=3.0"` | ✅ extras 忽略，只校验主包 |
| `"python-docx>=1.1"` | ✅ 发行名与 import 名不同也认 |
| `"tkinter"` | ✅ 标准库自动跳过 |
| `"pkg; python_version<'3.9'"` | ✅ 环境标记不成立则跳过 |
| `"随便写的包名"` | ❌ 判缺依赖 → 拒绝安装，并给出 `pip install` 命令 |

缺依赖时**平台不会装**，按 `packaging.md` §4 的方案 A 装到服务解释器再重启。

---

## 6. 安装期报错对照

| 报错 | 原因 | 改法 |
|---|---|---|
| `id 非法` | 大写/连字符/太短 | 改成 `my_plugin` 这种 |
| `version 非法` | `v1.0` / `1.0.0-beta` | 只允许数字与点 |
| `entry 非法` | 写成 `plugin.py` 或 `create_app` | 必须是 `plugin:create_app` |
| `未知的权限声明` | 写了 `files.write` 之类 | 对照 §2.3 白名单 |
| `visible_control 指向不存在的管控项` | 视图引用了没声明的开关 | 在 `controls` 里补上，或删掉该字段 |
| `暴露了未声明的 API：xxx` | `ctx.expose_api("xxx")` 但 manifest 里没有 | 补 `apis`，或删掉暴露 |
| `API「xxx」重复暴露` | 同名 `expose_api` 两次 | 改名 |
| `缺少依赖 xxx，主机未安装` | 服务器没这个库 | 见 `packaging.md` §4 |
| `manifest.json 解析失败` | 尾逗号、BOM、单引号 | 用 JSON 校验器过一遍 |

---

## 7. 可直接用的骨架

`assets/plugin-skeleton/` 是本仓库验证过的最小插件（教师端片段 + 学生端片段 + 一个写接口 + 一个对外 API + 一个管控项）：

```
plugin-skeleton/
├── manifest.json
├── plugin.py
├── templates/
│   ├── panel.html      # 教师端片段
│   └── student.html    # 学生端片段
└── static/
    └── panel.js        # fetch + CSRF
```

复制出来改 `id` / `name` 即可开工。
