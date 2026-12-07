---
name: notebooklm-draft
description: 面向专家撰写微信公众号文章的场景，约束 Google NotebookLM 前端接口的调用，把已在本地的素材上传到一个新建 notebook、按用户模板生成文章草稿、下载为本地 Markdown，并支持多轮润色。基于 notebooklm-py CLI 复用浏览器 cookie 的内部 RPC，不调用 Gemini API。首次接入用 setup 引导初始化出稿口径与写作风格，doctor --json 给出机器可读就绪度，可脱离特定专家包集成到任意专家 / Agent。当用户要求「用 NotebookLM / Gemini 写公众号初稿」「首次接入 / 初始化 NotebookLM 出稿」「上传素材到 NotebookLM」「下载 NotebookLM 草稿」「继续润色上一版」时应使用本 skill。素材的获取与导出由外部流程完成，不在本 skill 职责内。
agent_created: true
---

# 专家公众号文章：NotebookLM 出稿链路

## 概述

本 skill 服务于专家撰写微信公众号文章这条工作流：专家选好题、备好素材，借 Gemini 的写作能力起一版有作者风格的初稿，再按反馈一轮轮打磨，最后在本地手改定稿。

在这条链路里，本 skill 负责把 NotebookLM 那一段的调用方式固定下来——建 notebook、传 sources、注入写作风格、生成报告、下载为本地 Markdown、按反馈多轮重出。素材从哪里来、怎么拿到本地，不在本 skill 范围内；调用方先把素材准备成本地文件，再用 `add-files` 交给脚本。

实现路线是 `notebooklm-py`（GitHub: teng-lin/notebooklm-py，MIT）。该工具复用浏览器登录态，直接调 NotebookLM 前端页面自己的 `batchexecute` RPC，不调用任何 Gemini / Google AI API，因此没有额外 API 消耗。

产出定位：生成的是外部模型草稿，不等于可发布稿。交稿后仍需人工审校与逐行核对事实。

## 业务链路（本 skill 在其中的位置）

1. 专家选题、备素材：确定主题与核心观点，整理大纲，把参考资料导出成本地文件。
2. 本 skill 接手：首次初始化出稿模板 → `add-files` 收素材 → `init` 建 notebook 并上传 → `draft` 生成初稿 → 下载为本地 Markdown 供作者查看、手改。
3. 多轮打磨：把作者的反馈原文交给 `polish`，每轮新存一份 `draft-vN.md`，历史版本全部保留，绝不覆盖作者手改过的内容。
4. 交人工审校：立场口径、事实准确性（对着 `source fulltext` 逐行核对）、去 AI 味。
5. 定稿归档与发布：由各自的发布流程完成，本 skill 不参与。

也就是说，选题判断、素材准备、审校发布都留在专家和作者手里；本 skill 固定的是中间「借 Gemini 写作能力起稿并多轮打磨」这一段怎么调用。

## 独立接入（不依赖特定专家包）

本 skill 不绑定任何专家包：只依赖 Python 3 标准库、`notebooklm` CLI 和一份 Google 登录态；不依赖任何 AI 助手平台的专有能力、不依赖 MCP。只要调用方能执行 shell 命令、读写本地文件，就能接进别的专家或 Agent。完整契约见 `references/integration.md`（`setup --show-contract` 可直接打印）。

- 首次接入：跑一次 `setup`（Step 0），把出稿口径与写作风格落到 `config/`。
- 每次开工：把 `doctor --json` 当 preflight，`ready=true` 才继续；false 时按 `blockers` 逐条处理。
- 调用契约：调用方给本地素材 + `--work` + `--topic`，拿回 `draft-vN.md`（一律视为待审校草稿）；选题、素材导出、cookie 刷新、审校与发布都由调用方负责。

## 职责边界

- 不负责获取、抓取、解析任何外部文档系统里的文档，也不内置任何文档系统的连接器调用。
- 只接收已经落到本地的文件（PDF / Word / Markdown / 文本 / 图片等），由 `add-files` 复制进工作目录的 `sources/`。
- 不把需要登录的内网页面 URL 交给 NotebookLM 抓取，Google 侧抓不到；这类内容先由外部流程导出成本地文件。
- 不调用 Gemini API、不传 API key。
- `storage_state.json` 等同密码，不外传、不写入 git、不在日志里打印 cookie 内容。
- NotebookLM 是非官方内部接口，Google 变更协议后命令可能失效；失败时先看 `references/notebooklm-cli.md`。
- 上传到 Google 前确认素材不含不适合外发的内部信息。

## 工作目录约定

工作目录由 `--work` 显式指定，脚本不设默认值，可指向任意本地目录（例如某个写作项目的文件夹）。

```
<work>/
├── sources/                待上传的本地素材（由 add-files 复制进来）
│   ├── 00_写作风格.md
│   └── <PDF / Word / 图片 / 笔记>
├── sources_manifest.json   实际上传清单
├── state.json              notebook_id / 轮次 / 各版文件
├── draft-v1.md             初稿
├── draft-v2.md ...         每轮润色各存一份，绝不覆盖
└── prompts/                每轮实际发出的完整 prompt（可回溯）
```

## 前置检查（每次开工先跑一次）

```bash
python3 scripts/km_nlm.py doctor           # 人读
python3 scripts/km_nlm.py doctor --json   # 给 Agent 当 preflight
```

检查 CLI、版本、cookie、出稿模板是否已定制、写作风格来源、接入档案。`--json` 输出 `ready` / `blockers` / `next`：`ready=true` 退出码 0，`ready=false` 退出码 2。其他 Agent 应先看 `ready` 再决定是否继续。

cookie 失效时（`token_fetch: false`）不要继续，按 `references/notebooklm-cli.md` 的「登录态刷新」处理，完成后重跑 doctor。

## Step 0 首次接入：一次性初始化

本 skill 不预置面向特定发布平台的出稿模板，只提供一份 `assets/prompts/sample.txt` 样例。首次接入先跑一次 `setup`，它会引导完成全部前置动作：

```bash
python3 scripts/km_nlm.py setup                  # 交互式：逐项问三件事
python3 scripts/km_nlm.py setup --yes           # 非交互：采用默认公众号口径
python3 scripts/km_nlm.py setup --yes --publisher "..." --scope "..." --title-rule "..."   # Agent 指定口径
python3 scripts/km_nlm.py setup --style <自有风格.md>   # 可选：替换通用写作风格
python3 scripts/km_nlm.py setup --show-contract  # 打印接入契约
```

引导要问清三件事：发布场景（平台 / 读者 / 对内对外）、取材范围（主干来源与对外信息边界）、标题规则。回答会替换样例里三处 `[可定制·XX：…]` 锚点。

产物都在 `config/`，已被 `.gitignore` 排除，不入库、升级不覆盖：

| 文件 | 作用 |
| --- | --- |
| `config/prompt-template.txt` | 实际出稿模板，`draft` 默认读取 |
| `config/writing-style.md` | 可选，自定义写作风格；存在时优先于 `references/writing-style.md` |
| `config/setup.json` | 接入档案：口径、风格来源、初始化时间、契约版本 |

`setup` 幂等，重复运行不覆盖已有模板；确要用样例重置加 `--force`。三个占位符 `{TOPIC}`、`{OUTLINE}`、`{STYLE_NAME}` 必须保留。未跑 `setup` 时 `draft` 直接报错，不会拿样例凑数；不同项目可用 `--template <另一份模板>` 切换口径。`init-template` 是只复制样例的底层命令，日常用 `setup`。

## Step 1 准备本地素材

素材由外部流程准备好（导出、下载、笔记整理均可），本 skill 不参与。把文件交给脚本：

```bash
python3 scripts/km_nlm.py add-files --work <work> <文件1.pdf> <文件2.docx> ...
```

`add-files` 把文件复制进 `sources/`（CLI 的 `source add` 默认拒绝符号链接，必须复制实体文件），补齐 `00_写作风格.md`，重建 `sources_manifest.json`；重复执行同一文件会跳过，不会产生副本。

`init` 完成后用 `notebooklm source list -n <notebook_id> --json` 确认每份来源 `status: ready`，再用 `source fulltext <source_id>` 核对素材原文。这一步也是逐行核对草稿事实的依据：模型补写的数字、场景、能力清单，只有对着素材全文才能查出来。

## Step 2 创建 notebook 并上传素材

```bash
python3 scripts/km_nlm.py init --work <work> --title "<文章主题>"
```

脚本依次完成：创建 notebook → `use` 设为当前 → `configure --persona` 注入写作风格（优先 `config/writing-style.md`，否则 `references/writing-style.md`）的精简版 → 把 `sources/` 下所有文件逐个 `source add`（Markdown / 文本走 text，其余走 file）→ 写 `state.json`。任一来源上传失败会在结果里列出，全部失败则直接报错，不静默算成功。

风格指南同时作为一份 source 上传，让模型在 RAG 检索时能引用具体条款，而不是只靠一句系统提示。

## Step 3 生成初稿并下载到本地

```bash
python3 scripts/km_nlm.py draft --work <work> --topic "<主题与核心观点>" [--outline-file <大纲.md>]

# 需要切换另一套口径时
python3 scripts/km_nlm.py draft --work <work> --template <其它模板.txt> --topic "..."
```

脚本用 `config/prompt-template.txt`（Step 0 由 `setup` 生成、用户维护）拼出长 prompt，调 `generate report --format custom --language zh_Hans --wait`，再 `download report --force <work>/draft-v1.md`，并把这一版用 `note create` 存回 NotebookLM 便于在网页里查看。实际发出的 prompt 落在 `<work>/prompts/round-1.txt`。

`--template` 可接受 `assets/prompts/` 下的短文件名或任意绝对路径。`polish` 同样支持，默认 `assets/prompts/polish.txt`。

## Step 4 多轮润色（可反复调用）

```bash
# 用最新一版草稿为基线
python3 scripts/km_nlm.py polish --work <work> --feedback "开头还是太啰嗦，压到两句；第 3 章合并进第 2 章"

# 作者手改过之后，显式指定基线文件（不会覆盖手改内容）
python3 scripts/km_nlm.py polish --work <work> --base <work>/draft-v2.md --feedback "..."

# 长反馈用文件
python3 scripts/km_nlm.py polish --work <work> --feedback-file <work>/feedback.md
```

每轮都会：读基线全文 → 拼入 `assets/prompts/polish.txt`（含反馈与风格硬约束）→ 重新生成 → 下载为 `draft-v{N}.md` → 存为 NotebookLM note → 更新 `state.json`。历史版本全部保留，方便对照和回退。

润色反馈原文要随稿保留，便于审校时判断改动是否有依据。

## Step 5 其他辅助命令

```bash
python3 scripts/km_nlm.py setup                                  # 首次接入引导
python3 scripts/km_nlm.py setup --show-contract                   # 打印接入契约
python3 scripts/km_nlm.py doctor --json                          # 机器可读就绪度
python3 scripts/km_nlm.py add-files --work <work> <文件...>       # 追加本地素材
python3 scripts/km_nlm.py status --work <work>                    # 查看 notebook_id 与各轮记录
python3 scripts/km_nlm.py pull --work <work> --out <file.md>      # 再拉一份网页端最新 report
python3 scripts/km_nlm.py init-template                          # 底层命令：只复制样例模板
```

## 交稿后

1. 把最终一版草稿路径告知作者，说明改了哪些轮、每轮反馈是什么。
2. 交人工审校（立场口径、事实准确性、去 AI 味），审校通过再逐行核对。
3. 定稿按各自流程归档；不要跳过审校直接发布，不要绕过作者的手改版本。

## 可调整项

- 写作风格：`setup --style <file>` 生成 `config/writing-style.md`（优先），或直接改 `references/writing-style.md`（通用版）。下一轮 `init` 生效（已创建的 notebook 需重跑 `init` 才会更新 persona 与风格 source）。
- 出稿口径：改 `config/prompt-template.txt`（由 `setup` 从 `assets/prompts/sample.txt` 生成，不入库），或重跑 `setup --force --publisher ...`。润色指令改 `assets/prompts/polish.txt`。占位符说明见各文件头注释，也可用 `--template` 指向任意自定义模板文件。
- CLI 路径：默认 `notebooklm`，可用 `--cli <path>` 覆盖；脚本自动把 `~/.local/bin` 加入 PATH。
- 全局语言设置不使用 `language set`（它会改动账号下所有 notebook），改为每轮 `generate report --language zh_Hans` 传参。

## 参考

- `references/integration.md`：接入契约——依赖、首次接入、调用契约、给别的 Agent 的注册片段、边界红线与定制点。
- `references/writing-style.md`：中性的写作风格约束（通用版），同时作为 NotebookLM source 与 persona 来源。
- `references/notebooklm-cli.md`：CLI 命令速查、cookie 刷新、版本差异与故障处理。
- `assets/prompts/sample.txt`：出稿提示词样例，含三处 `[可定制·XX：…]` 锚点，仅供参考、不直接用于出稿。
- `assets/prompts/polish.txt`：多轮润色模板。
- `config/`：本地个性化配置（`setup` 生成，已被 `.gitignore` 排除）——出稿模板、可选自定义风格、接入档案。
- `scripts/km_nlm.py`：全部确定性编排逻辑，仅依赖 Python 标准库。
