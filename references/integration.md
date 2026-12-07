# 接入契约：把 notebooklm-draft 装进别的专家 / Agent

本 skill 不依赖任何特定专家包。它只依赖 Python 3 标准库、`notebooklm` CLI 和一份 Google 登录态；不依赖任何 AI 助手平台的专有能力、不依赖 MCP、不读取任何文档系统。只要调用方能执行 shell 命令、能读写本地文件，就能接进来。

## 一、首次接入（一次性）

```bash
python3 scripts/km_nlm.py setup                  # 交互式：逐项问三件事
python3 scripts/km_nlm.py setup --yes           # 非交互：直接采用默认公众号口径
python3 scripts/km_nlm.py setup --yes \
  --publisher "面向外部从业者的微信公众号文章" \
  --scope "只采用来源里明确写过的观点和数字，不写内部信息" \
  --title-rule "标题具体、不堆词、不标题党" \
  --style /path/to/own-writing-style.md        # 可选：换掉通用写作风格
python3 scripts/km_nlm.py setup --show-contract # 只打印本文
```

`setup` 做四件事，产物全部落在 `config/`（已被 `.gitignore` 排除，不入库、升级不覆盖）：

1. 从 `assets/prompts/sample.txt` 生成 `config/prompt-template.txt`；已存在则不覆盖，除非加 `--force`。
2. 把模板里三处 `[可定制·…]` 锚点替换成实际口径：发布场景、取材范围、标题规则。
3. 可选的自定义写作风格复制到 `config/writing-style.md`。该文件存在时优先于 `references/writing-style.md`，作为 chat persona 和风格 source 注入 NotebookLM；换作者、换专家只改这一处，不用动脚本。
4. 写 `config/setup.json` 接入档案，记录口径、风格来源、初始化时间和契约版本。

`setup` 幂等：重复运行不覆盖已有模板、不重复填锚点。环境没装好（CLI 缺失 / cookie 过期）不会让 `setup` 失败，只会列进剩余待办。`--json` 只输出机器可读结果，适合被别的 Agent 直接解析。

## 二、就绪度自检（给 Agent 当 preflight）

```bash
python3 scripts/km_nlm.py doctor                # 人读
python3 scripts/km_nlm.py doctor --json        # 机器读
```

`--json` 输出字段：`contract_version` / `ready` / `cli`（found、path、version、prompt_file）/ `auth`（status、token_fetch）/ `template`（exists、customized、unfilled）/ `style`（path、custom、exists）/ `setup`（initialized、publisher）/ `blockers` / `next`。

约定：`ready=true` 退出码 0，`ready=false` 退出码 2。其他 Agent 应把它当 preflight——先看 `ready`，false 时按 `blockers` 逐条处理，不要硬往下跑。

## 三、调用契约

| 项 | 内容 |
| --- | --- |
| 调用方必须提供 | 本地素材文件绝对路径、`--work` 工作目录绝对路径、`--topic`；可选 `--outline-file`、每轮 `--feedback` / `--feedback-file` |
| 调用方必须自己完成 | 选题与备素材、把资料导出成本地文件、刷新 NotebookLM cookie、审校与发布 |
| 本 skill 产出 | `<work>/sources_manifest.json`、`state.json`（notebook_id / 各轮记录）、`draft-vN.md`、`prompts/round-N.txt` |
| 产物性质 | 一律是「待审校的外部模型草稿」，不是可发布稿 |
| 状态判断 | 命令退出码 0/1；`doctor --json` 的 `ready`；`status --work <work>` 查各轮记录 |

最小调用序列：

```bash
python3 scripts/km_nlm.py doctor --json || exit 2
python3 scripts/km_nlm.py add-files --work "$WORK" "$MATERIAL1" "$MATERIAL2"
python3 scripts/km_nlm.py init --work "$WORK" --title "$TOPIC"
python3 scripts/km_nlm.py draft --work "$WORK" --topic "$TOPIC" --outline-file "$OUTLINE"
# 作者看完手改后，把反馈原文交给下一轮；每轮新存一份，不覆盖手改版本
python3 scripts/km_nlm.py polish --work "$WORK" --feedback-file "$FEEDBACK"
```

## 四、给别的专家 / Agent 的注册片段

可直接粘进另一个 agent 的说明或工具描述：

> 需要借 Gemini 写作能力起公众号文章初稿时，使用 `notebooklm-draft` skill（入口 `scripts/km_nlm.py`）。首次接入先跑一次 `setup --yes`；每次开工先跑 `doctor --json`，`ready=false` 时按 `blockers` 处理。素材由你准备成本地文件后用 `add-files` 交给它；之后依次 `init` → `draft` → 交作者手改 → 用 `polish` 按反馈重出。它产出的 `draft-vN.md` 只是外部模型草稿，必须交人工审校并对照 `source fulltext` 逐行核事实，不能跳过审校直接发布。它不调用 Gemini API、不传 API key、不访问任何外部文档系统。

## 五、边界红线

- 不调用 Gemini API、不传 API key；只走 `notebooklm-py` 复用浏览器 cookie 的前端 RPC。
- 不获取 / 抓取 / 解析任何外部文档系统；需要登录的内网页面 URL 不能当 source，Google 侧抓不到。
- 不覆盖作者手改过的草稿：每轮新存一份 `draft-vN.md`，历史版本全部保留。
- 上传到 Google 前确认素材不含不适合外发的内部信息。
- `storage_state.json` 等同密码，不入库、不外传、不打进日志。

## 六、定制点

| 想改什么 | 改哪里 |
| --- | --- |
| 出稿口径（发布场景 / 取材范围 / 标题规则） | `setup` 的参数，或 `config/prompt-template.txt` |
| 写作风格 | `config/writing-style.md`（优先）或 `references/writing-style.md`（通用版） |
| 多轮润色的要求 | `assets/prompts/polish.txt` |
| CLI 可执行文件路径 | 任一命令的 `--cli <path>` |
| 工作目录 | 任一出稿命令的 `--work`（脚本不设默认值） |

`config/` 下的文件都是「本地个性化配置」，不随 skill 升级覆盖；把 skill 整体拷给别的团队时，让对方重新跑一次 `setup` 即可。
