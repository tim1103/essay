# 界面规格：学生端（960×543 平板）与教师端（PC）

> 数字来自样式与模板本身（推算处已标注）。改版后请对照 §9 的验收清单重新确认。

## 1. 学生端：设备与布局事实

| 项 | 值 | 来源 |
|---|---|---|
| 目标设备 | 安卓平板浏览器，内网 HTTP 访问 | `docs/部署手册.md` 开篇 |
| CSS 视口 | **960 × 543** | `student.css` 首行注释 + 部署手册 |
| viewport | `width=device-width, initial-scale=1, viewport-fit=cover` | `templates/student/base.html` |
| 页面高度 | `100dvh`（不是 `100vh`） | `student.css` `.app` |
| 左栏 | `.s-side` 固定 **208px**，可纵向滚动；公告/未读行在这里（每行 40px） | `.s-side` / `.notice-row` |
| 主区 | `.s-main` 宽 ≈ **752px** | 960 − 208 |
| 插件容器 | 插件 tab 激活时 `.s-main` 里**只有** `<main class="plug-view">`：`flex:1 1 auto; min-height:0; overflow-y:auto; padding:12px 16px 16px` | `home.html` / `student.css` |
| 插件可用宽 | **≈720px**（752 − 左右 padding 32） | |
| 插件可用高 | **≈515px**（543 − 上下 padding 28）；**插件 tab 没有顶栏**，整块主区都给它 | 推算 |
| 触控尺寸 | 主按钮 48px、次按钮 44px；输入框 46px | `.btn-primary` / `.btn-ghost` / `.field input` |
| 字号 | 正文 16px、卡片标题 14px、键值行 13px、次要 12px | `tokens.css` / `student.css` |
| 断点 | 只有 **560px** 一处（成绩卡变两列） | `@media (max-width: 560px)` |

### 布局结构（学生端首页）

```
.app (100dvh, flex row)
├── .s-side (208px)          ← 左栏：logo / 公告+未读 / .s-nav 主导航（含插件 tab）/ .s-foot
└── .s-main (flex 1, 752px)  ← 插件 tab 激活时，这里只有一个 main.plug-view
    └── main.plug-view       ← 插件片段注入到这里（唯一纵向滚动容器，全高）
```

其他 tab（总览/我的报告）里 `.s-main` 内还会有顶栏与列表区；**插件 tab 是把整块主区换掉**，
所以插件页面比"列表页"多出约 48px 高度，别按列表页的可用空间去排。

**推论（写界面时按这几条排）**

1. 一屏大约能放 2 张卡片（每张 5~6 行 `.plug-kv`），或 1 张卡片 + 一个短列表；更长的内容交给容器滚动。
2. 横向只有 720px：三列以上的栅格放不下，两列是上限（如 340 + 340）。
3. 按钮不要做成一排 4 个（每个 44px + 间距会超宽）；用两行或下拉。
4. 不要写 `height: 100vh` / `min-height: 100%`：容器已经给了高度，自己再算会溢出。

## 2. 学生端两种模式的行为差异

| | `mode: "inline"` | `mode: "page"` |
|---|---|---|
| 入口位置 | 左栏 `.s-nav` 里多一个 tab | 左栏里一个带 `↗` 的外链（`.plugin-ext`） |
| URL | 仍是 `/`，参数 `?tab=plug_<pid>_<key>` | **顶层跳转**到 `/plug/<pid><path>`，离开主站框架 |
| 插件返回 | HTML **片段**（会被内联进 `.plug-view`） | 完整 HTML 文档 |
| 样式 | 继承平台 CSS（`.plug-card` 等直接可用） | 自带样式，平台样式**不生效**（不同文档，同源但独立） |
| 适用 | 看板、统计、轻交互、表单 | 多步向导、长列表、需要独立 URL |
| 代价 | 无 | 学生失去返回入口（自己放一个"返回我的报告"链接到 `/`） |

> `page` 模式"顶层跳走"是既定设计，不要试图改成 iframe 或弹层。

## 3. 学生端可用类名（已存在，直接用）

| 类 | 效果 |
|---|---|
| `.plug-card` | 白卡：`background:var(--surface)` + 1px 边 + 12px 圆角 + `padding:12px 14px` |
| `.plug-card h3` | 卡片标题 14px |
| `.plug-kv` | 键值行：左右分布、13px、底部虚线分隔（`<span>键</span><span>值</span>`） |
| `.btn-primary` | 主按钮：墨青底、48px 高、17px 粗体 |
| `.btn-ghost` | 次按钮：白底描边、44px 高 |
| `.link-btn` | 文字按钮（下划线、13px） |

没有 `.muted` 这个类（旧手册写错过）。次要文字用内联：

```html
<span style="color:var(--muted);font-size:12px">说明文字</span>
```

## 4. 颜色与形状（`tokens.css`）

```css
--bg:#F1F3F7; --surface:#FFFFFF; --line:#E2E6EC;
--text:#14171C; --text-3:#59616C; --muted:#6F7783;
--accent:#0B7285;   /* 主色：数据、KPI、主操作 */
--danger:#C92A21;   /* 批改红：警示 */
--success:#1B7F45;  /* 正常绿 */
--radius:16px; --radius-md:12px; --radius-sm:8px;
--s1:8px; --s2:16px; --s3:24px;
--font: Inter, "Segoe UI", system-ui, "PingFang SC", "Microsoft YaHei", sans-serif;
--mono: "JetBrains Mono", ui-monospace, Consolas, monospace;
```

规矩：**只用变量，不写死色值**；数字用 `font-variant-numeric: tabular-nums`（`.mono`/`.num` 类已有）；8px 间距节奏。

## 5. 教师端：布局事实

| 项 | 值 |
|---|---|
| 目标设备 | Windows PC 浏览器，常见 1366×768（非硬约束；内容区上限 1360px，断点 1180/1100） |
| 左栏 | `.t-side` **224px**，可滚动 |
| 顶栏 | `.t-top` **64px**，`position:sticky`，含标题与面包屑 |
| 内容区 | `.t-content`：`padding:24px 24px 48px; max-width:1360px` |
| 栅格 | `.grid.cols-4/3/2`；≤1100px 时 4 列变 2 列、3/2 列变 1 列；`.dash-grid` 的 span-8/4 在 ≤1180px 变整行 |
| 表格 | `table.data` 最小宽 **720px**，窄屏横向滚动；`min-width` 别自己改 |
| 弹窗 | `.modal` 440px、`.modal.wide` 760px |
| 插件入口 | 左导航「插件面板」分组，URL `/teacher/plug/<pid>/<key>` |

### 两种模式在教师端

| | inline | page |
|---|---|---|
| 落点 | `.plug-body`（白卡 `padding:16px`） | `<iframe class="plug-frame">`（`width:100%; min-height:70vh`，同源） |
| 高度 | 由页面自然撑开 | `plugin-frame.js` 读 `contentDocument` 高度回写（+8px 余量），`load` 后 6 秒内每 500ms 复测一次 |
| 头部工具条 | 自动有「插件名 + 模式说明 + ↗ 新标签打开」 | 同左 |
| 注意 | 不要自带 `<h1>`（顶栏已有页面标题） | 页面自己要能在 iframe 里窄屏（约 1100px）下正常排版 |

## 6. CSP 与安全头（决定"能不能跑"）

主站所有响应统一带：

```
default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:;
style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self';
font-src 'self'; frame-src 'self'; worker-src 'self' blob:;
object-src 'none'; base-uri 'none'; form-action 'self'
X-Content-Type-Options: nosniff
Referrer-Policy: same-origin
X-Frame-Options: SAMEORIGIN（/view/、/grades、/api/ 为 DENY）
Cache-Control: no-store（HTML）
```

由此得出**能被浏览器执行的写法**：

| 想做的事 | 可以 | 不可以 |
|---|---|---|
| 写 JS | `static/x.js` + `<script src="{{ url_for('static', filename='x.js') }}">` | 内联 `<script>`、`onclick=""`、`eval`、`new Function`、`javascript:` |
| 写样式 | 内联 `<style>`、`style=""`、`static/x.css` | 外链 CDN 样式 |
| 请求数据 | `fetch('/plug/<你>/api/...')`、`fetch('/api/...')` | `fetch('https://api.openai.com/...')`（`connect-src 'self'` 拦），外部调用必须由**插件后端**发起 |
| 引资源 | 自己 `static/` 下的文件 | CDN、外链字体、外链图标库 |
| 嵌页面 | 平台已给（教师端 iframe） | 片段里再套 `<iframe>`（学生端 inline 尤其禁止） |

插件**无法**覆盖 CSP：代理层会丢弃插件响应里的 `Content-Security-Policy` 头。

## 7. CSRF：写请求唯一的正确姿势

主站守卫对所有 `POST/PUT/PATCH/DELETE` 校验 CSRF，**`/plug/*` 同样受管**。token 必须由服务端注入到页面：

```python
# 插件路由里把 token 传进模板（插件有自己的 Jinja 环境，拿不到主站的 csrf_token）
@app.get("/panel")
def panel():
    return render_template("panel.html", csrf=ctx.csrf_token())
```

```html
<!-- 片段 / 整页都用这个变量；也可以塞进 hidden 字段 -->
<div id="hb-root" data-csrf="{{ csrf }}">…</div>
<input type="hidden" name="_csrf" value="{{ csrf }}">
```

```js
var csrf = document.getElementById('hb-root').getAttribute('data-csrf');
fetch(url, {method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},
            body: JSON.stringify(payload)});
```

- `ctx.csrf_token()` 返回的就是主站守卫校验的那个值（同一 session）。
- 插件模板里**没有** `csrf_token` 这个全局（那是主站模板的上下文变量，`{{ csrf_token }}` 只在主站模板里能直接用）。
- `#page-data` 只存在于学生端首页，教师端是 `#t-data`，`page` 模式两者都没有 —— **不要靠读 DOM 拿 token**，一律服务端注入。
- 失败表现：`400 {"error":"csrf","message":"页面已过期，请刷新后重试"}`（JSON，`/plug/*` 与 `/api/*` 都是 JSON）。

## 8. 兼容性红线（平板老内核）

```
✗ ResizeObserver / IntersectionObserver 懒加载      → 用 scroll + getBoundingClientRect
✗ CSS :has() / subgrid / aspect-ratio / container query
✗ loading="lazy" / decoding="async"
✗ position: fixed（软键盘/地址栏下会错位）           → 用 sticky 或普通流
✗ 100vh（用 100dvh 或直接继承容器高度）
✗ 嵌套纵向滚动容器（.plug-view 已滚，内部别再套 overflow-y）
✗ webfont / 图标字体（平板字体缺失）
✗ 自定义手势库（与平台滚动冲突）
```

## 9. 视觉验收清单（提交前对着勾）

- [ ] 960×543 下首屏不需要横向滚动；长内容能在 `.plug-view` 内纵向滚动
- [ ] 教师端 1366×768 下不出现横向滚动条；`page` 模式 iframe 不被截断
- [ ] 所有可点区域 ≥44px，按钮文字不换行到两行
- [ ] 浏览器控制台**没有** CSP 报错（有就是内联脚本或外链资源）
- [ ] 无 `X-Frame-Options` 报错（教师端 page 模式）
- [ ] 断网刷新不白屏（展示平台占位或错误提示）
- [ ] 颜色取自 CSS 变量，深色文字对比度足够（`--text` / `--text-3`）
- [ ] 数字用等宽（`.mono`），日期格式 `YYYY-MM-DD HH:MM`
