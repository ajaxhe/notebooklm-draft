#!/usr/bin/env python3
"""专家公众号文章出稿链路中，Google NotebookLM 那一段的编排脚本。

调用方先把素材准备成本地文件，本脚本负责：整理 sources/ → 建 notebook →
上传来源与写作风格 → 按用户模板生成草稿 → 下载为本地 Markdown →
按作者反馈多轮重出（每轮各存一份，绝不覆盖手改版本）。

仅依赖 Python 标准库。所有网络能力都来自本机 notebooklm CLI（复用浏览器
cookie 的前端 RPC），本脚本不调用任何 Gemini / Google AI API，也不访问
任何外部文档系统。

首次接入由 `setup` 一次性完成（模板、出稿口径、写作风格），`doctor --json`
给出机器可读的就绪度，便于任何专家 / Agent 在调用前做 preflight。

子命令:
  setup          首次接入引导：初始化模板、出稿口径与写作风格
  add-files      把调用方准备好的本地素材复制进 sources/
  init           创建 notebook、注入写作风格、上传全部 sources
  draft          生成初稿并下载为 draft-v1.md
  polish         基于上一版草稿 + 本轮反馈生成 draft-vN.md（可反复调用）
  pull           把网页端最新 report 再拉一份到本地
  status         查看 state.json
  init-template  底层命令：只从 sample 复制出稿模板
  doctor         接入就绪度自检（--json 供 Agent 读取）
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = SKILL_DIR / "config"
PROMPT_DIR = SKILL_DIR / "assets" / "prompts"
SAMPLE_TEMPLATE = PROMPT_DIR / "sample.txt"
USER_TEMPLATE = CONFIG_DIR / "prompt-template.txt"
SETUP_FILE = CONFIG_DIR / "setup.json"
CUSTOM_STYLE = CONFIG_DIR / "writing-style.md"
REFERENCE_STYLE = SKILL_DIR / "references" / "writing-style.md"
INTEGRATION_DOC = SKILL_DIR / "references" / "integration.md"
STYLE_SOURCE_NAME = "00_写作风格.md"
CONTRACT_VERSION = 1

# 出稿模板里可定制段落的锚点：[可定制·<字段名>：<提示>]；
# 同时兼容旧版无字段名的 [可定制：<提示>]，按顺序落到三个字段上。
ANCHOR_RE = re.compile(r"\[可定制(?:·([^：:\]]+))?[：:]([^\]]*)\]")
TEXT_EXT = {".md", ".txt", ".markdown", ".csv", ".json"}

# 首次接入要问清的三件事；默认值对应「专家撰写公众号文章」这一场景。
SETUP_DEFAULTS = [
    ("publisher", "发布场景", "发布平台、读者是谁、对内还是对外",
     "面向外部从业者的微信公众号文章。读者是有技术背景的产品与工程从业者，按对外稿处理。"),
    ("scope", "取材范围", "哪些来源为主干、哪些只作背景，以及对外稿的信息边界",
     "只采用来源材料里明确写过的观点、数字和产品能力，素材没有的内容不要补写；"
     "对外稿不写内部平台名、真实人名、客户信息和未公开数据。"),
    ("title_rule", "标题规则", "标题怎么起",
     "标题具体、不堆词、不标题党，不用夸张疑问句；若发布场景依赖站内检索，再补上便于检索的关键词。"),
]


class NlmError(Exception):
    pass


def die(msg, code=1):
    raise NlmError(msg)


def log(msg):
    print(msg, flush=True)


def ensure_dir(p):
    """创建目录。部分沙箱环境对已存在目录调用 mkdir(exist_ok=True)
    会误抛 FileExistsError，因此统一走这里兜底。"""
    try:
        p.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        if not p.is_dir():
            raise


# ── 通用工具 ────────────────────────────────────────────────

def resolve_work(raw):
    if not raw:
        die("缺少 --work，请给出工作目录绝对路径")
    p = Path(raw).expanduser().resolve()
    ensure_dir(p)
    return p


def find_cli(explicit=None):
    if explicit:
        p = Path(explicit).expanduser()
        if not p.exists():
            die(f"指定的 notebooklm 不存在: {p}")
        return [str(p)]
    found = shutil.which("notebooklm")
    if not found:
        p = Path.home() / ".local" / "bin" / "notebooklm"
        if p.exists():
            return [str(p)]
        die("未找到 notebooklm CLI。安装: pipx install 'notebooklm-py[browser,cookies]'")
    return [found]


def run_raw(argv, timeout=900):
    env = os.environ.copy()
    local_bin = str(Path.home() / ".local" / "bin")
    env["PATH"] = local_bin + os.pathsep + env.get("PATH", "")
    try:
        p = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        die(f"命令超时（{timeout}s）: {' '.join(argv[:5])} ...")
    except OSError as e:
        die(f"无法执行命令: {e}")
    return (p.stdout or "").strip(), p.returncode, (p.stderr or "").strip()


def run(argv, timeout=900, check=True):
    out, rc, err = run_raw(argv, timeout)
    if check and rc != 0:
        die("命令失败: {}\nstdout: {}\nstderr: {}".format(
            " ".join(argv[:6]), out[-600:], err[-600:]))
    return out


def auth_guard(cli):
    out = run(cli + ["auth", "check", "--test", "--json"], timeout=90, check=False)
    status = None
    try:
        status = json.loads(out).get("status")
    except (json.JSONDecodeError, AttributeError):
        pass
    if status != "ok":
        die("NotebookLM 登录态不可用（auth check 未返回 status=ok）。\n"
            "先按 references/notebooklm-cli.md 的「登录态刷新」处理，再重跑 doctor。\n"
            f"本次返回片段: {out[:300]}")


def supports_prompt_file(cli):
    out = run(cli + ["generate", "report", "--help"], timeout=30, check=False)
    return "--prompt-file" in out


def extract_id(text):
    uuid_re = re.compile(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)

    def walk(obj):
        if isinstance(obj, dict):
            for key in ("id", "notebook_id", "notebookId"):
                v = obj.get(key)
                if isinstance(v, str) and uuid_re.search(v):
                    return uuid_re.search(v).group(0)
            for v in obj.values():
                got = walk(v)
                if got:
                    return got
        elif isinstance(obj, list):
            for v in obj:
                got = walk(v)
                if got:
                    return got
        return None

    try:
        got = walk(json.loads(text))
        if got:
            return got
    except json.JSONDecodeError:
        pass
    m = uuid_re.search(text)
    return m.group(0) if m else None


def load_state(work, required=True):
    p = work / "state.json"
    if not p.exists():
        if required:
            die(f"未找到 {p}，请先执行 init")
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(work, state):
    (work / "state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def manifest_files(work):
    p = work / "sources_manifest.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8")).get("files", [])
    src = work / "sources"
    return sorted(str(f) for f in src.iterdir() if f.is_file()) if src.exists() else []


# ── 接入初始化与就绪度自检 ──────────────────────────────────

def style_file():
    """外部专家可把自有写作风格放到 config/writing-style.md 覆盖通用版。"""
    return CUSTOM_STYLE if CUSTOM_STYLE.exists() else REFERENCE_STYLE


def setup_state():
    if not SETUP_FILE.exists():
        return {}
    try:
        return json.loads(SETUP_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def template_unfilled():
    """返回模板里还没被 setup 替换的锚点字段名；模板不存在返回 None。"""
    if not USER_TEMPLATE.exists():
        return None
    keys = []
    for i, m in enumerate(ANCHOR_RE.finditer(
            USER_TEMPLATE.read_text(encoding="utf-8"))):
        key = (m.group(1) or "").strip()
        keys.append(key or SETUP_DEFAULTS[min(i, len(SETUP_DEFAULTS) - 1)][1])
    return keys


def next_steps(rep):
    steps = []
    if (not USER_TEMPLATE.exists() or rep["template"]["unfilled"]
            or not rep["setup"]["initialized"]):
        steps.append("python3 scripts/km_nlm.py setup")
    if rep["auth"]["status"] != "ok":
        steps.append("刷新登录态：见 references/notebooklm-cli.md「登录态刷新」，再跑 doctor --json")
    steps += [
        "python3 scripts/km_nlm.py add-files --work <work> <本地素材...>",
        "python3 scripts/km_nlm.py init --work <work> --title \"<主题>\"",
        "python3 scripts/km_nlm.py draft --work <work> --topic \"<主题与核心观点>\"",
        "python3 scripts/km_nlm.py polish --work <work> --feedback \"<本轮反馈原文>\"",
    ]
    return steps


def readiness_report(cli):
    """人和 Agent 共用的就绪度快照；doctor --json 直接输出它。"""
    st = style_file()
    setup = setup_state()
    rep = {
        "contract_version": CONTRACT_VERSION,
        "ready": False,
        "cli": {"found": bool(cli), "path": cli[0] if cli else None,
                "version": None, "prompt_file": False},
        "auth": {"status": None, "token_fetch": None},
        "template": {"path": str(USER_TEMPLATE),
                     "exists": USER_TEMPLATE.exists(),
                     "customized": False, "unfilled": []},
        "style": {"path": str(st), "custom": st == CUSTOM_STYLE, "exists": st.exists()},
        "setup": {"initialized": bool(setup), "publisher": setup.get("publisher")},
        "blockers": [],
        "next": [],
    }
    if cli:
        rep["cli"]["version"] = run(cli + ["--version"], timeout=30, check=False)
        rep["cli"]["prompt_file"] = supports_prompt_file(cli)
        out = run(cli + ["auth", "check", "--test", "--json"], timeout=90, check=False)
        try:
            a = json.loads(out)
            rep["auth"]["status"] = a.get("status")
            rep["auth"]["token_fetch"] = a.get("checks", {}).get("token_fetch")
        except (json.JSONDecodeError, AttributeError):
            pass
    unfilled = template_unfilled()
    rep["template"]["unfilled"] = unfilled or []
    rep["template"]["customized"] = USER_TEMPLATE.exists() and not unfilled

    blockers = []
    if not cli:
        blockers.append("未找到 notebooklm CLI，按 references/notebooklm-cli.md 安装")
    if rep["auth"]["status"] != "ok":
        blockers.append("NotebookLM 登录态不可用，按 references/notebooklm-cli.md 刷新 cookie")
    if not rep["style"]["exists"]:
        blockers.append("写作风格文件缺失，检查 references/writing-style.md")
    if not USER_TEMPLATE.exists():
        blockers.append("用户出稿模板未初始化，先跑 setup")
    elif unfilled:
        blockers.append("出稿模板仍有未填项：" + "、".join(unfilled) + "，跑 setup 或直接编辑模板")
    if not setup:
        blockers.append("接入档案 config/setup.json 未初始化，先跑一次 setup")
    if not (PROMPT_DIR / "polish.txt").exists():
        blockers.append("润色模板 assets/prompts/polish.txt 缺失")
    rep["blockers"] = blockers
    rep["ready"] = not blockers
    rep["next"] = next_steps(rep)
    return rep


# ── 本地素材整理 ────────────────────────────────────────────

def sanitize_name(name):
    """把文件名收敛成可安全落盘的单行名字。"""
    name = (name or "").strip() or "source"
    name = name.replace("/", "_").replace("\\", "_").replace("\0", "")
    return re.sub(r"[\r\n\t]", " ", name).strip()[:120]


# 素材的获取、导出、抓取由外部流程完成；本脚本只接收已落到本地的文件。


def cmd_add_files(args):
    """把调用方准备好的本地素材（PDF / Word / 截图等）复制进 sources/。
    CLI 的 source add 默认拒绝符号链接，因此必须复制实体文件。"""
    work = resolve_work(args.work)
    src = work / "sources"
    ensure_dir(src)
    if style_file().exists():
        shutil.copyfile(style_file(), src / STYLE_SOURCE_NAME)
    for raw in args.files:
        p = Path(raw).expanduser().resolve()
        if not p.is_file():
            die(f"素材文件不存在: {p}")
        name = sanitize_name(p.name)
        dst = src / name
        base, ext = os.path.splitext(name)
        i = 1
        while dst.exists() and dst.stat().st_size != p.stat().st_size:
            dst = src / f"{base}_{i}{ext}"
            i += 1
        if dst.exists():
            log(f"  = {dst.name}（已存在，跳过）")
            continue
        shutil.copyfile(p, dst)
        log(f"  + {dst.name}  ({dst.stat().st_size // 1024} KB)")
    files = sorted(str(f) for f in src.iterdir() if f.is_file())
    (work / "sources_manifest.json").write_text(
        json.dumps({"files": files}, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"素材清单共 {len(files)} 个文件 -> {work / 'sources_manifest.json'}")


# ── init：创建 notebook 并上传素材 ──────────────────────────

def cmd_init(args):
    cli = find_cli(args.cli)
    work = resolve_work(args.work)
    auth_guard(cli)
    files = manifest_files(work)
    if not files:
        die(f"{work / 'sources'} 里没有素材，请先执行 add-files 把本地素材复制进来")
    title = args.title or work.name

    out = run(cli + ["create", title, "--json"], timeout=120)
    nid = extract_id(out)
    if not nid:
        die(f"创建 notebook 后未能解析 notebook_id，原始返回: {out[:500]}")
    run(cli + ["use", nid], timeout=60)

    sf = style_file()
    persona = sf.read_text(encoding="utf-8")[:9500] if sf.exists() else ""
    if persona:
        # 0.8.7 起 --mode 不能与 --persona / --response-length 组合使用
        _, rc, err = run_raw(cli + ["configure", "--response-length", "longer",
                                    "--persona", persona, "-n", nid], timeout=120)
        if rc != 0:
            log(f"  ! persona 注入失败（不影响上传）: {err[-200:]}")

    uploaded, failed = [], []
    for f in files:
        p = Path(f)
        if not p.exists():
            continue
        stype = "text" if p.suffix.lower() in TEXT_EXT else "file"
        out, rc, err = run_raw(cli + ["source", "add", str(p), "--type", stype,
                                      "--title", p.stem, "-n", nid,
                                      "--request-timeout", "180"], timeout=300)
        if rc == 0:
            uploaded.append({"path": str(p), "title": p.stem, "type": stype})
        else:
            failed.append(f"{p.name}: {(err or out)[-200:]}")
    if not uploaded:
        die("没有任何来源上传成功，请检查 CLI 报错：\n" + "\n".join(failed))
    if failed:
        log("以下来源上传失败，其余已成功：")
        for item in failed:
            log(f"  ! {item}")

    state = {
        "project": title,
        "workdir": str(work),
        "notebook_id": nid,
        "notebook_title": title,
        "notebook_url": f"https://notebooklm.google.com/notebook/{nid}",
        "sources": uploaded,
        "failed_sources": failed,
        "rounds": [],
        "cli": cli[0],
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    save_state(work, state)
    log(f"notebook 已创建: {title}")
    log(f"  ID: {nid}")
    log(f"  网页: {state['notebook_url']}")
    log(f"  已上传 {len(uploaded)} 份来源；state -> {work / 'state.json'}")


# ── draft / polish：生成并下载草稿 ──────────────────────────

def strip_template_header(raw):
    parts = raw.split("\n---\n", 1)
    return parts[1].strip() if len(parts) == 2 else raw.strip()


def resolve_template(name):
    """模板可传短名（assets/prompts/ 下）或任意绝对路径（用户模板）。"""
    p = Path(name).expanduser()
    return p if p.is_absolute() or p.exists() else PROMPT_DIR / p


def build_prompt(name, mapping, work, round_no):
    tpl = resolve_template(name)
    if not tpl.exists():
        die(f"缺少提示词模板 {tpl}")
    text = strip_template_header(tpl.read_text(encoding="utf-8"))
    if "[可定制" in text:
        log(f"  ! 模板 {tpl.name} 仍含 [可定制] 段落，说明首次接入未完成；"
            "先跑 setup（或直接编辑 config/prompt-template.txt）再出稿")
    for key, value in mapping.items():
        text = text.replace("{" + key + "}", str(value))
    left = re.findall(r"\{([A-Z_]+)\}", text)
    if left:
        die(f"模板 {name} 有未替换的占位符: {sorted(set(left))}")
    pdir = work / "prompts"
    ensure_dir(pdir)
    pfile = pdir / f"round-{round_no}.txt"
    pfile.write_text(text, encoding="utf-8")
    return text, pfile


def generate_round(cli, work, state, prompt, prompt_file, round_no, feedback, base_name):
    nid = state["notebook_id"]
    rh = run(cli + ["generate", "report", "--help"], timeout=30, check=False)
    argv = cli + ["generate", "report", "--format", "custom",
                  "--language", "zh_Hans", "--wait", "--json", "-n", nid]
    if "--timeout" in rh:
        argv += ["--timeout", "900"]
    if "--retry" in rh:
        argv += ["--retry", "2"]
    if "--prompt-file" in rh:
        argv += ["--prompt-file", str(prompt_file)]
    else:
        argv += [prompt]
    log(f"  生成第 {round_no} 版（prompt {len(prompt)} 字符）…")
    run(argv, timeout=1200)

    out_path = work / f"draft-v{round_no}.md"
    run(cli + ["download", "report", str(out_path), "--force", "-n", nid],
        timeout=300)
    if not out_path.exists() or out_path.stat().st_size < 50:
        die(f"下载到的草稿为空: {out_path}；确认生成任务已完成（--wait）后重试")

    body = out_path.read_text(encoding="utf-8")
    _, rc, err = run_raw(cli + ["note", "create", body, "-t",
                                f"draft-v{round_no}", "-n", nid], timeout=180)
    if rc != 0:
        log(f"  ! 存回 NotebookLM note 失败（本地草稿已保存）: {err[-160:]}")

    state["rounds"].append({
        "round": round_no,
        "file": str(out_path),
        "prompt": str(prompt_file),
        "feedback": feedback,
        "base": base_name,
        "bytes": out_path.stat().st_size,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    })
    save_state(work, state)
    log(f"  ✓ 草稿 -> {out_path}（{len(body)} 字符）")
    return out_path


def cmd_draft(args):
    if not resolve_template(args.template).exists():
        die("首次接入请先运行：python3 scripts/km_nlm.py setup\n"
            f"（它会初始化出稿模板 {USER_TEMPLATE} 并引导填写出稿口径）")
    cli = find_cli(args.cli)
    work = resolve_work(args.work)
    auth_guard(cli)
    state = load_state(work)
    if (work / "draft-v1.md").exists() and not args.force:
        die("draft-v1.md 已存在。继续润色请用 polish；确要重出初稿加 --force。")
    outline = "（作者未提供大纲，请依据来源材料自行组织结构）"
    if args.outline_file:
        outline = Path(args.outline_file).expanduser().read_text(encoding="utf-8")
    prompt, pfile = build_prompt(args.template, {
        "TOPIC": args.topic or state.get("project", ""),
        "OUTLINE": outline,
        "STYLE_NAME": STYLE_SOURCE_NAME,
    }, work, 1)
    generate_round(cli, work, state, prompt, pfile, 1, "初稿", "（来源材料）")


def cmd_polish(args):
    cli = find_cli(args.cli)
    work = resolve_work(args.work)
    auth_guard(cli)
    state = load_state(work)
    feedback = args.feedback or ""
    if args.feedback_file:
        feedback = Path(args.feedback_file).expanduser().read_text(encoding="utf-8")
    if not feedback.strip():
        die("缺少 --feedback 或 --feedback-file，请给出本轮反馈原文")

    if args.base:
        base = Path(args.base).expanduser().resolve()
    else:
        drafts = sorted(work.glob("draft-v*.md"),
                        key=lambda p: int(re.search(r"draft-v(\d+)", p.name).group(1)))
        if not drafts:
            die("没有可用基线草稿，请先执行 draft，或用 --base 指定文件")
        base = drafts[-1]
    if not base.exists():
        die(f"基线草稿不存在: {base}")
    previous = base.read_text(encoding="utf-8")

    rounds = [r["round"] for r in state.get("rounds", [])]
    existing = [int(m.group(1)) for p in work.glob("draft-v*.md")
                if (m := re.search(r"draft-v(\d+)", p.name))]
    round_no = max(rounds + existing + [1]) + 1

    prompt, pfile = build_prompt(args.template, {
        "ROUND": round_no,
        "FEEDBACK": feedback,
        "PREVIOUS_DRAFT": previous,
        "STYLE_NAME": STYLE_SOURCE_NAME,
    }, work, round_no)
    generate_round(cli, work, state, prompt, pfile, round_no, feedback, base.name)


def cmd_pull(args):
    cli = find_cli(args.cli)
    work = resolve_work(args.work)
    auth_guard(cli)
    state = load_state(work)
    out = Path(args.out).expanduser().resolve() if args.out else work / "pulled-latest.md"
    ensure_dir(out.parent)
    run(cli + ["download", "report", str(out), "--force", "-n", state["notebook_id"]],
        timeout=300)
    log(f"已拉取最新 report -> {out}")


def cmd_status(args):
    work = resolve_work(args.work)
    state = load_state(work, required=False)
    if not state:
        log(f"{work} 尚无 state.json")
        return
    log(f"项目: {state.get('project')}")
    log(f"Notebook: {state.get('notebook_title')}  ({state.get('notebook_id')})")
    log(f"网页: {state.get('notebook_url')}")
    log(f"来源: {len(state.get('sources', []))} 份")
    for r in state.get("rounds", []):
        log(f"  第{r['round']}轮  {Path(r['file']).name}  "
            f"base={r.get('base')}  feedback={str(r.get('feedback',''))[:60]}")


def cmd_setup(args):
    """首次接入引导：一条命令把模板、出稿口径、写作风格全部就位。

    人走交互式问答，Agent 走 --yes / 显式参数；--json 只输出机器可读结果。
    """
    if args.show_contract:
        if not INTEGRATION_DOC.exists():
            die(f"缺少接入契约文档 {INTEGRATION_DOC}")
        log(INTEGRATION_DOC.read_text(encoding="utf-8"))
        return

    def note(msg):
        if not args.json:
            log(msg)

    ensure_dir(CONFIG_DIR)
    if not SAMPLE_TEMPLATE.exists():
        die(f"缺少样例模板 {SAMPLE_TEMPLATE}")

    # 1) 自定义写作风格（可选覆盖通用版）
    if args.style:
        p = Path(args.style).expanduser().resolve()
        if not p.is_file():
            die(f"自定义写作风格文件不存在: {p}")
        shutil.copyfile(p, CUSTOM_STYLE)
        note(f"  + 自定义写作风格 -> {CUSTOM_STYLE}")

    # 2) 出稿模板：幂等，默认不覆盖
    if USER_TEMPLATE.exists() and not args.force:
        note(f"  = 出稿模板已存在，未覆盖: {USER_TEMPLATE}")
    else:
        shutil.copyfile(SAMPLE_TEMPLATE, USER_TEMPLATE)
        note(f"  + 出稿模板 -> {USER_TEMPLATE}")

    # 3) 收集三项出稿口径
    supplied = {"publisher": args.publisher, "scope": args.scope,
                "title_rule": args.title_rule}
    interactive = sys.stdin.isatty() and not args.yes
    if not any(supplied.values()) and not interactive:
        note("  （未逐项询问，采用默认公众号口径；可用 --publisher / --scope / --title-rule 覆盖）")
    answers = {}
    for key, label, question, default in SETUP_DEFAULTS:
        val = supplied.get(key)
        if not val and interactive:
            try:
                val = input(f"  {label}（{question}）\n  回车用默认；默认：{default}\n  > ").strip()
            except EOFError:
                val = ""
        answers[label] = (val or default).strip()
        short = answers[label][:60] + ("…" if len(answers[label]) > 60 else "")
        note(f"  · {label}: {short}")

    # 4) 替换模板锚点（旧版无字段名的锚点按出现顺序落到三个字段）
    seen = [0]

    def repl(m):
        key = (m.group(1) or "").strip()
        if not key:
            key = SETUP_DEFAULTS[min(seen[0], len(SETUP_DEFAULTS) - 1)][1]
        seen[0] += 1
        return answers.get(key, m.group(2).strip())

    filled, count = ANCHOR_RE.subn(
        repl, USER_TEMPLATE.read_text(encoding="utf-8"))
    USER_TEMPLATE.write_text(filled, encoding="utf-8")
    note(f"  ✓ 已替换 {count} 处可定制段落")

    # 5) 写接入档案
    record = {
        "contract_version": CONTRACT_VERSION,
        "initialized_at": datetime.now().isoformat(timespec="seconds"),
        "publisher": answers["发布场景"],
        "scope": answers["取材范围"],
        "title_rule": answers["标题规则"],
        "style_source": str(style_file().relative_to(SKILL_DIR)),
        "template": str(USER_TEMPLATE.relative_to(SKILL_DIR)),
    }
    SETUP_FILE.write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    note(f"  ✓ 接入档案 -> {SETUP_FILE}")

    # 6) 环境自检：CLI / cookie 没装好不算 setup 失败，只列进剩余待办
    try:
        cli = find_cli(args.cli)
    except NlmError:
        cli = None
    rep = readiness_report(cli)
    if args.json:
        log(json.dumps({"setup": record, "ready": rep["ready"],
                        "blockers": rep["blockers"], "next": rep["next"]},
                       ensure_ascii=False, indent=2))
        return
    note("")
    note("=== 接入就绪 ===")
    note(f"状态: {'就绪' if rep['ready'] else '配置已写好，还差环境项'}")
    for b in rep["blockers"]:
        note(f"  ! {b}")
    note("下一步:")
    for i, s in enumerate(rep["next"], 1):
        note(f"  {i}. {s}")
    note(f"完整接入契约: {INTEGRATION_DOC}")


def cmd_init_template(args):
    """底层命令：把 sample.txt 复制成用户自己的出稿模板（推荐用 setup）。"""
    if not SAMPLE_TEMPLATE.exists():
        die(f"缺少样例模板 {SAMPLE_TEMPLATE}")
    ensure_dir(USER_TEMPLATE.parent)
    if USER_TEMPLATE.exists() and not args.force:
        log(f"用户出稿模板已存在，未覆盖: {USER_TEMPLATE}")
        log("直接编辑这个文件即可；确要用 sample 重置请加 --force。")
        return
    shutil.copyfile(SAMPLE_TEMPLATE, USER_TEMPLATE)
    log(f"已初始化出稿模板: {USER_TEMPLATE}")
    log("首次使用请按发布场景把文件里 [可定制] 的段落改成实际约束，再执行 draft。")


def cmd_doctor(args):
    """接入就绪度自检。人读走文本，Agent 走 --json（未就绪退出码 2）。"""
    try:
        cli = find_cli(args.cli)
    except NlmError:
        cli = None
    rep = readiness_report(cli)
    if args.json:
        log(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        log("=== notebooklm-draft 接入自检 ===")
        log(f"CLI: {rep['cli']['path'] or '未找到'}")
        log(f"版本: {rep['cli']['version'] or '-'}")
        log(f"支持 --prompt-file: {rep['cli']['prompt_file']}")
        log(f"登录态: {rep['auth']['status']}  token_fetch={rep['auth']['token_fetch']}")
        log(f"写作风格: {rep['style']['path']} "
            f"({'自定义' if rep['style']['custom'] else '通用版'})")
        log(f"样例模板 sample.txt: {'OK' if SAMPLE_TEMPLATE.exists() else '缺失'}")
        tpl = USER_TEMPLATE if USER_TEMPLATE.exists() else "未初始化（先跑 setup）"
        tail = "（已定制）" if rep["template"]["customized"] else \
               f"（待填：{'、'.join(rep['template']['unfilled']) or '未初始化'}）"
        log(f"用户出稿模板: {tpl}{tail}")
        log(f"润色模板 polish.txt: {'OK' if (PROMPT_DIR / 'polish.txt').exists() else '缺失'}")
        log(f"接入档案 setup.json: {'已初始化' if rep['setup']['initialized'] else '未初始化'}")
        log(f"就绪状态: {'就绪' if rep['ready'] else '未就绪'}")
        for b in rep["blockers"]:
            log(f"  ! {b}")
        log("下一步:")
        for i, s in enumerate(rep["next"], 1):
            log(f"  {i}. {s}")
        log(f"完整接入契约: {INTEGRATION_DOC}")
        log("工作目录由 --work 显式指定，脚本不设默认输出目录。")
    if not rep["ready"]:
        sys.exit(2)


# ── CLI 入口 ────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(
        description="本地素材 -> NotebookLM -> 本地 Markdown 草稿（专家公众号出稿链路）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--work", help="工作目录绝对路径")
        p.add_argument("--cli", help="notebooklm 可执行文件路径")

    p = sub.add_parser("setup", help="首次接入引导：初始化模板、出稿口径与写作风格")
    p.add_argument("--cli", help="notebooklm 可执行文件路径")
    p.add_argument("--publisher", help="发布场景口径（非交互覆盖）")
    p.add_argument("--scope", help="取材范围口径（非交互覆盖）")
    p.add_argument("--title-rule", help="标题规则口径（非交互覆盖）")
    p.add_argument("--style", help="自定义写作风格文件路径，复制到 config/writing-style.md")
    p.add_argument("--yes", action="store_true", help="不逐项询问，直接采用默认口径")
    p.add_argument("--force", action="store_true", help="用 sample 重置已有出稿模板")
    p.add_argument("--json", action="store_true", help="只输出机器可读结果")
    p.add_argument("--show-contract", action="store_true", help="打印接入契约并退出")

    p = sub.add_parser("add-files", help="把调用方准备好的本地素材复制进 sources/")
    common(p)
    p.add_argument("files", nargs="+", help="本地素材文件路径（可多个）")

    p = sub.add_parser("init", help="创建 notebook 并上传素材")
    common(p)
    p.add_argument("--title", help="notebook 标题，默认取工作目录名")

    p = sub.add_parser("draft", help="生成初稿 draft-v1.md")
    common(p)
    p.add_argument("--topic", help="主题与核心观点")
    p.add_argument("--outline-file", help="大纲或要点文件")
    p.add_argument("--template", default=str(USER_TEMPLATE),
                   help="出稿模板，默认 config/prompt-template.txt（首次先跑 init-template）")
    p.add_argument("--force", action="store_true", help="覆盖已有 draft-v1.md")

    p = sub.add_parser("polish", help="基于上一版草稿和反馈生成新一版")
    common(p)
    p.add_argument("--feedback", help="本轮反馈原文")
    p.add_argument("--feedback-file", help="本轮反馈文件")
    p.add_argument("--base", help="基线草稿路径（默认取最新一版）")
    p.add_argument("--template", default="polish.txt", help="提示词模板文件名（默认 polish.txt）")

    p = sub.add_parser("pull", help="拉取网页端最新 report")
    common(p)
    p.add_argument("--out", help="输出文件")

    p = sub.add_parser("status", help="查看状态")
    common(p)

    p = sub.add_parser("init-template", help="首次使用：从 sample 初始化用户出稿模板")
    p.add_argument("--force", action="store_true", help="用 sample 覆盖已有模板")

    p = sub.add_parser("doctor", help="接入就绪度自检")
    common(p)
    p.add_argument("--json", action="store_true", help="输出机器可读结果，未就绪退出码 2")

    args = ap.parse_args()
    handlers = {
        "setup": cmd_setup, "add-files": cmd_add_files, "init": cmd_init,
        "draft": cmd_draft, "polish": cmd_polish, "pull": cmd_pull,
        "status": cmd_status, "doctor": cmd_doctor,
        "init-template": cmd_init_template,
    }
    try:
        handlers[args.cmd](args)
    except NlmError as e:
        print(f"[notebooklm-draft] {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
