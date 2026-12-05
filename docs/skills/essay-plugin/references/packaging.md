# 打包、依赖、版本与安装

宿主只接受一种形态：**一个 ZIP，根目录里有 `manifest.json`**。其它（tar、7z、带外层文件夹再套一层……）都不认（多套一层普通目录会认，但不要套太多）。

---

## 1. 目录结构

源目录（开发态）：

```
my_plugin/
├── manifest.json
├── plugin.py              # entry 指向这里（plugin:create_app）
├── helper.py              # 可选，多文件用 from . import helper
├── sub/                   # 可选，entry 可写 sub.mod:create_app
│   ├── __init__.py
│   └── mod.py
├── templates/             # Flask 默认模板目录
│   ├── panel.html
│   └── student.html
└── static/                # 插件自己的静态资源（同源 /plug/<id>/static/...）
    └── panel.js
```

ZIP 内容（安装态）——**根目录直接是这些**：

```
manifest.json
plugin.py
templates/panel.html
templates/student.html
static/panel.js
```

不要打包：`__pycache__/`、`*.pyc`、`data/`、`logs/`、`.git/`、本地 `config.ini`、虚拟环境。

---

## 2. 两种打包方式

### 2.1 用仓库脚本（推荐）

```bash
python3 scripts/package_plugin.py ./my_plugin            # → my_plugin.zip（当前目录）
python3 scripts/package_plugin.py ./my_plugin -o /tmp/x.zip
```

脚本自动排除 `__pycache__` 与 `.pyc`，并打印包内文件清单（确认没有多带东西）。

### 2.2 手动

```bash
cd my_plugin
zip -r ../my_plugin.zip . -x "__pycache__/*" "*.pyc" "data/*" "logs/*" ".git/*"
```

Windows 资源管理器「发送到 → 压缩文件夹」也行，但**别选中文件夹本身再压缩**（会多一层目录；虽然宿主会往下找一层，但容易夹带 `__pycache__`）。

---

## 3. 硬限制（超了直接拒绝，报错里带数字）

| 项 | 上限 | 可配置 |
|---|---|---|
| ZIP 文件 | 50 MB | `[plugin] max_package_mb` |
| 条目数（含目录） | 2000 | 否 |
| 单个文件 | 32 MB | 否 |
| 解压总量 | 256 MB | 否 |
| `manifest.json` | 256 KB | 否 |
| 插件请求体（运行时） | 8 MB | `[plugin] max_body_mb`（超限 413） |

打包时会被跳过的内容：以 `.` 开头的条目（`.git`、`.venv`）、含 `..` 或绝对路径的条目（防 zip-slip，会记 warning）。

---

## 4. 插件要用服务器没装的库

**平台不会替你 pip 安装。** 缺依赖时安装会被拒绝（400），错误信息里带一条 `pip install` 命令。

### 方案 A：装进运行服务的同一个解释器（推荐）

```bash
# 1) 先确认"服务实际用的"是哪个解释器（别装到另一个 python 里）
python3 -c "import sys; print(sys.executable)"

# 2) 联网环境
python3 -m pip install python-docx==1.1.2

# 3) 内网离线：先把 wheel 拷到服务器，再从本地目录装
python3 -m pip install --no-index --find-links=/opt/essay/wheels python-docx==1.1.2

# 4) 装完必须重启服务（进程已把模块表读进内存）
systemctl restart essay        # Windows：重启 nssm 服务，或重跑 start.bat

# 5) 用同一个解释器验证
python3 -c "import importlib.metadata as m; print(m.version('python-docx'))"
```

注意：

- 本项目**不用 venv**，装进系统 Python 即可；装到别的解释器里不算数。
- Windows 装 C 扩展（numpy / lxml / Pillow）要匹配 Python 版本与位数，离线环境最容易在这里翻车。
- 装完不重启 = 没装。

### 方案 B：纯 Python 依赖 vendor 进插件包

```
my_plugin/
├── manifest.json
├── plugin.py
└── _vendor/
    └── tiny_lib/...
```

```python
from ._vendor import tiny_lib          # 相对导入，加载期与请求期都可用
```

不要用 `sys.path.insert(0, os.path.dirname(__file__))` 再 `import xxx`：宿主只在加载期把插件目录放进 `sys.path`，请求期再 import 会失败。

### 方案 C：插件私有依赖目录

暂不支持（没有"安装时自动把 wheel 装进插件目录"的能力）。需要的话走方案 A。

---

## 5. 版本策略

| 操作 | 条件 | 行为 |
|---|---|---|
| 首次安装 | 新 `id` | 直接装 |
| 升级 | 同 `id`、`version` 更大 | 先加载新版本，**成功才切** `current.txt`；失败回旧版本继续服务 |
| 同版本重装 | `version` 相同 | 允许；先把旧目录改名挪走，再放新代码（不会新旧混杂） |
| 降级 | `version` 更小 | **默认拒绝**；界面二次确认（API 传 `allow_downgrade=1`） |
| 回滚 | 任意历史版本 | 教师端行内「版本下拉 → 切回」；加载失败自动回原版本 |

- 装完即刻生效，**不需要重启服务**。
- 历史版本保留在 `versions/` 下，可以随时切回（数据不动）。
- 安装失败不会留下坏版本（目录会被清理），所以回滚列表里只有真正跑起来过的版本。

版本号建议：修 bug 用第三位（`1.0.1`），加功能用第二位（`1.1.0`），改 manifest 结构用第一位。

---

## 6. 安装后的磁盘布局

```
data/plugins/<id>/
├── current.txt                 # 当前生效版本号
├── versions/<版本>/            # 各版本代码（含 manifest.json）
├── data/plugin.db              # 插件自己的 SQLite（业务数据）
└── logs/plugin.log             # 插件日志（5MB × 3 轮转）
```

- 备份：`data/` 整个目录一起备（含 `plugins/`）。
- 卸载默认**保留** `data/`（重装后数据还在）；要连数据删需显式 `purge_data`，且必须 `confirm` 输入插件 id。
- 插件 id 不能是 `..`、不能带 `/`（宿主两侧都校验，早期这里是路径穿越漏洞）。

---

## 7. 上传安装

### 教师端

「插件」页 → 选择 ZIP → 「上传并安装」；不确定就先点「先检查（不安装）」。

### API

```bash
curl -X POST http://127.0.0.1:8000/api/plugins/install \
  -b cookies.txt -H "X-CSRF-Token: <token>" \
  -F "file=@my_plugin.zip" \
  -F "allow_downgrade=1"        # 仅降级时需要
```

返回：

```json
{"ok": true, "version": "1.1.0", "change": "new", "upgraded": true,
 "previous_version": "1.0.0", "warnings": [], "manifest": {...}}
```

`change` 取值：`initial`（首次）/ `new`（升级）/ `same`（同版本重装）/ `downgrade`（降级）。

卸载：

```bash
curl -X POST http://127.0.0.1:8000/api/plugins/<id>/uninstall \
  -b cookies.txt -H "X-CSRF-Token: <token>" -H "Content-Type: application/json" \
  -d '{"confirm": "<id>", "purge_data": false}'
```

---

## 8. 发布检查单

- [ ] `id` 没改过（改了就是新插件，旧数据不跟过来）
- [ ] `version` 比线上大（或明确要走降级流程）
- [ ] `manifest.apis` 与 `ctx.expose_api` 一致
- [ ] `requirements` 只写宿主确实有的包；缺的已在服务器装好并重启
- [ ] ZIP 内文件清单干净（无 `__pycache__` / `data` / `logs` / `.git`）
- [ ] 包里文件总数、单文件大小、解压总量都在 §3 限制内
- [ ] 用 `test_harness.py` 在本地全绿
- [ ] 上传后点一遍教师端与学生端入口，日志无 ERROR
- [ ] 关掉再打开一次管控项，确认状态持久（重启服务后仍在）
