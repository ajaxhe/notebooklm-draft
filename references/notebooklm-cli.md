# notebooklm-py CLI 速查与故障处理

## 事实基线

| 项 | 值 |
| --- | --- |
| 工具 | `teng-lin/notebooklm-py`，MIT，非官方 |
| 已验证版本 | 0.8.7（0.3.4 也可运行，但缺少 `--prompt-file` 与浏览器 cookie 直取） |
| 安装 | `pipx install "notebooklm-py[browser,cookies]"`，或 `uv tool install "notebooklm-py[browser,cookies]"` |
| 登录态文件 | 由 `NOTEBOOKLM_HOME` 与 profile 决定，可用 `notebooklm status --paths` 查看实际路径 |
| 原理 | 复用 Google 会话 cookie + CSRF token，POST `/_/LabsTailwindUi/data/batchexecute` 调前端内部 RPC；不调用 Gemini API |

## 常用命令（0.8.7 的 `--help` 输出）

```bash
notebooklm --version
notebooklm auth check --test --json          # 期望 {"status":"ok"}
notebooklm status --paths                    # 查看配置与登录态文件路径

notebooklm create "<标题>" --json            # 建 notebook
notebooklm use <notebook_id>                 # 设为当前（支持 ID 前缀）
notebooklm list                              # 列出全部 notebook

notebooklm source add "<本地文件.md>" --type text --title "<名称>"
notebooklm source add "<图片或PDF>" --type file
notebooklm source add "https://..."          # URL
notebooklm source add "<大文件.pdf>" --type file --request-timeout 180
notebooklm source list -n <notebook_id> --json    # 确认每份 status: ready
notebooklm source fulltext <source_id> -o <out.txt>   # 保存索引全文，用于逐行核对事实

# --mode 不能与 --persona / --response-length 组合，只能二选一
notebooklm configure --response-length longer --persona "<最多 10000 字符>"

# 0.8.7 起长指令走 --prompt-file，避免命令行长度与转义问题
notebooklm generate report --format custom --prompt-file <prompt.txt> \
  --language zh_Hans --wait --timeout 900 --retry 2 --json
notebooklm download report "<输出.md>" --force
notebooklm generate report --format briefing-doc --append "<补充要求>" --wait

notebooklm ask "<问题>" --json
notebooklm ask "<问题>" --save-as-note --note-title "<标题>"
notebooklm note create "<内容>" -t "<标题>"
notebooklm note get <note_id>
notebooklm note save <note_id> --content "<新内容>"

notebooklm language get / language list     # 语言只查询，不要 set
notebooklm metadata --json                  # 导出 notebook 与 sources 元数据
```

`generate report --format` 可选 `briefing-doc|study-guide|blog-post|custom`；`--append` 对 `custom` 无效。`download report` 默认取最新一份，`--force` 覆盖已有文件，`--all` 批量下载。

## 登录态刷新（cookie 过期时）

方案 A，复用浏览器 cookie（推荐，无需人工登录）：

```bash
pipx install "notebooklm-py[browser,cookies]" --force   # 升级并装上 cookie 提取依赖
notebooklm login --browser-cookies chrome               # 从已登录的 Chrome 提取，不弹窗
notebooklm auth check --test --json                     # 期望 status: ok, token_fetch: true
```

`[cookies]` extra 必须装，否则 `--browser-cookies` 不可用；单纯 `pipx upgrade` 只升包、不加 extra。新版还支持 `auth refresh --browser-cookies chrome`（cookie 保活）、`profile create/switch`（多 Google 账号隔离）、`--browser-cookies 'chrome::Profile 1'`、`auth check --test --passive`（只读探活，不刷新不写盘）。0.3.4 的 `login --help` 只有 `--storage`，没有这些参数，需要先升级。

方案 B，交互式登录：

```bash
notebooklm login        # 弹出 Chromium，手动完成 Google 登录，回终端按 Enter 保存
notebooklm auth check --test --json
```

方案 C，无头环境：在有显示器的机器上登录一次，把 `storage_state.json` 拷到目标机器，权限设 `chmod 600`。该文件等同密码，不要放进 git、不要发给他人。

`language set` 是账号级全局设置，会影响该账号下所有 notebook。本 skill 不使用它，改为每轮 `generate report --language zh_Hans` 传参。

## 版本差异与已知坑

- `configure --mode <preset>` 不能与 `--persona` / `--response-length` 组合（0.8.7 明确报错）。`km_nlm.py` 只传后两者。
- `create` 默认不切换当前 notebook，需要 `--use` 或随后 `notebooklm use <id>`。
- `source add` 默认拒绝符号链接（防止工作区软链把别处文件带出去），素材必须是实体文件；`add-files` 子命令因此用复制而非软链。大 PDF 要加 `--request-timeout 180`。
- 0.8.7 的 `ask` / `generate report` 有 `--prompt-file`，可传文件路径或 `-` 走 stdin。`km_nlm.py` 运行时探测 `--help`：有则传文件，没有则把完整指令作为位置参数 `DESCRIPTION`。两种都用 subprocess 参数列表，不拼 shell。
- 报告类生成是异步任务，必须带 `--wait`；不带会返回 task_id，需要 `artifact poll` / `artifact wait`。`--timeout` 默认 300 秒，长文建议调到 900。
- `download report` 拿回来的是 Markdown；提示词里已要求模型不输出引用编号，落盘后仍需人工检查一遍。
- `source add` 对 `.md` / `.txt` 自动识别为 text；PDF、Word、图片要 `--type file`。用 `source list --json` 确认 `status: ready`，用 `source fulltext <id> -o <file>` 拿索引全文。
- 模型会补写来源里根本没有的数字、实测场景和能力清单。交稿前必须对着 `source fulltext` 逐条核事实，把补写内容整段删掉，而不是换个说法包装。
- 需要登录的内网页面 URL 不能作为 source，Google 侧抓不到，必须先由外部流程导出成本地文件。
- Google 可能随时改动内部 RPC 或触发限流。命令报 `rate limit` 时加 `--retry 3`；报解析错误时先升级 CLI 再排查。
- 这是非官方实现，程序化访问可能触碰 NotebookLM 服务条款，仅限个人写作辅助，不要用于生产系统或批量爬取。

## 故障排查

| 现象 | 处理 |
| --- | --- |
| `auth check` 的 `token_fetch: false` | cookie 过期，按上面「登录态刷新」执行，完成后重跑 `doctor` |
| `No such command 'generate report'` | 用了旧版或把子命令当成一个参数；确认 `notebooklm generate --help` 能列出 report |
| `source add` 后提问答非所问 | source 还在处理中，跑 `notebooklm source wait` 或稍后再生成 |
| `download report` 拿到空文件 | 生成任务未完成，确认带了 `--wait`；用 `notebooklm artifact list` 看状态 |
| 草稿里全是解释和引用编号 | 检查 `assets/prompts/*.txt` 与 `config/prompt-template.txt` 的输出要求段是否被改动 |
| 草稿里出现素材里没有的数字 / 实测 / 能力清单 | `source fulltext` 导出全文核对，把补写段落整段列进 `polish --feedback-file` 要求删除，不要只要求「改得含蓄一点」 |
| `source add` 上传失败 | 确认是实体文件而非符号链接；大文件加 `--request-timeout 180`；`init` 结果里会逐条列出失败原因 |
