# 文档目录里的 Skills

本目录存放"给 AI 用的操作手册"（Skill）：一个文件夹 + 一份带 YAML 头的 `SKILL.md` + 若干 `references/` 深页 + 可直接复制的 `assets/`。

| Skill | 作用 | 对应版本 |
|---|---|---|
| [`essay-plugin/`](essay-plugin/SKILL.md) | 学情中心插件开发：界面规格、ctx API、manifest 与管控项、测试、打包 | v1.9.0 |

## 怎么给 AI 用

**方式一：装进技能目录（推荐）**

```bash
# Linux / macOS
cp -a docs/skills/essay-plugin ~/.codebuddy/skills/
# Windows（PowerShell）
Copy-Item -Recurse docs\skills\essay-plugin $env:USERPROFILE\.codebuddy\skills\
```

之后在对话里说"写一个学情中心插件""帮我打包这个插件"，AI 会自动加载它。

**方式二：直接把路径告诉 AI**

> 按 `docs/skills/essay-plugin/SKILL.md` 的规范帮我做一个插件。

**方式三：只借骨架**

`docs/skills/essay-plugin/assets/plugin-skeleton/` 可以直接复制出来当项目起点，
`assets/test_harness.py` 可以当插件仓库的冒烟测试。

## 目录约定

```
essay-plugin/
├── SKILL.md                     # 入口：决策表 + 硬约束 + 六步流程 + 索引
├── references/
│   ├── ui.md                    # 学生端 960×543 / 教师端 PC 的尺寸、类名、CSP、CSRF
│   ├── host-api.md              # ctx 全量 API（签名、返回、限制、异常、反模式）
│   ├── manifest-and-controls.md # manifest 校验规则 + 管控项设计尺度
│   ├── testing.md               # 四层测试 + 手工验收清单 + 失败定位
│   └── packaging.md             # 打包、依赖、版本、安装、发布检查单
└── assets/
    ├── plugin-skeleton/         # 最小可运行插件（已验证可装可跑）
    └── test_harness.py          # 插件冒烟脚手架
```

## 维护

Skill 里的数字与结论都是**从代码读出来的**，所以改完插件系统要同步这里：

1. 改 `app/plugins/*`、`app/api/teacher_api.py` 插件段、`student.css` / `teacher.css` 后，
   跑 `python3 scripts/plugin_test.py`（193 项）与 `python3 scripts/smoke_test.py`（192 项）。
2. 对照 `SKILL.md` §9「事实核对点」逐条确认（每行都给了代码位置）。
3. 用 `python3 docs/skills/essay-plugin/assets/test_harness.py docs/skills/essay-plugin/assets/plugin-skeleton`
   确认骨架仍然可装可跑 —— 骨架跑不通，说明 Skill 的示例已经过时。
4. 改了 API 就同步 `references/host-api.md`；改了管控类型就同步 `manifest-and-controls.md` §3.4；
   改了包限制就同步 `packaging.md` §3。
