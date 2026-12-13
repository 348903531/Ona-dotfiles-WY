#!/usr/bin/env python3
"""pgrep-self-match-guard — PreToolUse·Bash：`pgrep -f` / `pkill -f` 会匹配到执行它的那条 bash 自己。

为什么有它（2026-12-13，一天踩三次）
====================================
agent 的每条 Bash 命令都是由一个 bash 进程执行的，**那个 bash 的命令行里就写着整条命令**。
`pgrep -f 关键字` / `pkill -f 关键字` 匹配的是完整命令行，于是：

  · `until ! pgrep -f "adt/run.py" >/dev/null; do sleep 10; done` —— 永远找得到它自己，
    要等的进程早结束了它还在等。当天一个后台等待任务就这样空转了 5 小时 24 分钟，
    用户在任务面板上看到一个一直亮着的绿灯来问。
  · `pkill -f 关键字` —— 先把执行它的 bash 杀掉，命令以退出码 144 结束，
    后面的步骤一条都没跑（当天两次）。

仓库里早有 memory 记着这个坑、`destructive-command-guard` 也管 `pkill -f`，
但那道 guard 已按用户要求关闭，memory 又只在被想起时才起作用——于是同一天连踩三次。

判据（命中即 deny，回给 agent 改写，不弹窗）
------------------------------------------
  · `pkill -f <pat>`：任何用法都会误杀自己。
  · `pgrep -f <pat>` **拿退出码当判断**（所在那一小句以 until / while / if 开头，或输出被丢进
    /dev/null、或带 -q）：永远「找得到」。
  · `$(pgrep -f <pat>)` 的结果拿去 kill：PID 里含自己。
  · 单纯 `pgrep -af x` 列出来看，多一行自己无害，放行。只看 pgrep 所在那一小句，
    命令别处的 `-q`、`>/dev/null` 不算（初版按整条命令判，本会话 639 条真实命令里误拦 1 条，就是这个原因）。

豁免：
  · 关键字写成方括号形式（`pgrep -f "[a]dt/run.py"`）——正则仍匹配 adt/run.py，
    但命令行里的字面 `[a]dt` 匹配不到它自己。这是标准写法。
  · 带 `-x`（整行精确匹配，长命令行不会等于关键字）。
  · 命令里写 `PGREP_SELF_MATCH_GUARD_SKIP=1`。

修法（写在 deny 文案里）：按 PID 等（`while kill -0 <PID> 2>/dev/null; do sleep 5; done`）
或按 PID 杀（`kill <PID>`）；非要按名字就用方括号写法。

fail-open：读不到输入、解析失败一律放行。
"""

# ══════════════════════════════════════════════════════════════════════════
# 用户级副本（~/.claude/hooks/）——由 Ona-dotfiles 装到**每一个**项目
#
# 来源：WY-workspace-P 仓库的 .claude/hooks/pgrep-self-match-guard.py
# 改动纪律：**以来源仓库为准**。改了那边就跑 ~/dotfiles/claude/sync-hooks.sh
# 同步过来；不要只改这一份，否则两边漂移。
#
# 为什么要有用户级副本：项目级的只跟着那个仓库走，换个项目就没了。用户明确要求
# 「以后所有规定默认跨项目、跨容器通用」（2026-08-07），所以安全网必须装在用户级。
#
# 防双响：在**同时**有项目级同名 hook 的仓库里（如 WY-workspace-P），本副本静默
# 退出、让项目级那份跑——它带着仓库自己的上下文，更准。
# ══════════════════════════════════════════════════════════════════════════
import os as _os
import sys as _sys

_proj = _os.environ.get("CLAUDE_PROJECT_DIR") or ""
if _proj and _os.path.isfile(
        _os.path.join(_proj, ".claude", "hooks", _os.path.basename(__file__))):
    _sys.exit(0)          # 项目级已装同名 hook → 让它来，避免同一件事报两遍
import json
import re
import shlex
import sys

HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?^\s*\2\s*$", re.S | re.M)
SEP_CHARS = set(";&|\n")
COND_WORDS = {"until", "while", "if", "elif"}

REASON = (
    "⛔ `{tool} -f {pat}` 会匹配到执行这条命令的 bash 自己（它的命令行里就写着「{pat}」）。\n"
    "{why}\n"
    "改法任选一个：\n"
    "  · 按 PID：`while kill -0 <PID> 2>/dev/null; do sleep 5; done`；要杀就 `kill <PID>`\n"
    "  · 非要按名字：把关键字写成方括号形式，如 `{tool} -f \"{bracket}\"`（正则不变，但匹配不到自己）\n"
    "确认不适用时在命令里写 PGREP_SELF_MATCH_GUARD_SKIP=1。"
)


def _bracket(pat: str) -> str:
    for i, ch in enumerate(pat):
        if ch.isalnum():
            return pat[:i] + "[" + ch + "]" + pat[i + 1:]
    return pat


def _segments(cmd: str):
    """先整体认引号切词，再按 ; & | 换行 do then 切小句。

    顺序不能反：先按分隔符切原始文字，会把引号里的说明文字（如提交说明里写着「pkill -f」）
    切碎成命令——2026-12-13 初版就这样误拦了自己的提交命令（卡 #41 同一个坑）。
    heredoc 正文是写进文件的文字，整段跳过。解析失败返回 None（fail-open）。"""
    body = HEREDOC.sub("<<HEREDOC", cmd)
    lex = shlex.shlex(body, posix=True, punctuation_chars=";&|()<>\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    try:
        toks = list(lex)
    except ValueError:
        return None
    segs, cur = [], []
    for t in toks:
        if (t and set(t) <= set(";&|()<>\n") and SEP_CHARS & set(t)) or t in ("do", "then"):
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        segs.append(cur)
    return segs, toks


def check(cmd: str):
    """返回 (tool, pat, why) 或 None。只看 pgrep/pkill 所在的那一小句，别让命令别处的字样误伤。"""
    if "PGREP_SELF_MATCH_GUARD_SKIP=1" in cmd:
        return None
    parsed = _segments(cmd)
    if parsed is None:
        return None
    segs, alltoks = parsed
    kills = "kill" in alltoks
    for seg in segs:
        for i, t in enumerate(seg[:-2]):   # bash -c '…' / sh -c '…'：引号里是另一条命令，递归再查
            if t.rsplit("/", 1)[-1] in ("bash", "sh", "zsh") and seg[i + 1] == "-c":
                inner = check(seg[i + 2])
                if inner:
                    return inner
        for i, t in enumerate(seg):
            base = t.rsplit("/", 1)[-1]
            if base not in ("pgrep", "pkill"):
                continue
            flags, pat = [], None
            for a in seg[i + 1:]:
                if a.startswith("-"):
                    flags.append(a)
                    continue
                if set(a) <= set("()<>"):
                    break
                pat = a
                break
            fl = "".join(f.lstrip("-") for f in flags if not f.startswith("--"))
            if not ("f" in fl or "--full" in flags) or pat is None or "x" in fl or "[" in pat:
                continue
            if base == "pkill":
                return base, pat, "pkill 会先把这条 bash 杀掉（退出码 144），后面的步骤全不执行。"
            head = [x for x in seg[:i] if x != "!"]
            devnull = any(seg[k] == "/dev/null" and ">" in seg[k - 1] for k in range(1, len(seg)))
            if (head and head[0] in COND_WORDS) or devnull or "q" in fl:
                return base, pat, "拿它的退出码当判断永远是「找到了」：等进程结束的循环会一直空转。"
            if kills and i >= 1 and seg[i - 1] == "(" and (i < 2 or seg[i - 2].endswith("$")):
                return base, pat, "它返回的 PID 里有这条 bash 自己，拿去 kill 会把自己一起杀掉。"
    return None


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0
    try:
        data = json.load(sys.stdin)
        if data.get("tool_name") != "Bash":
            return 0
        cmd = (data.get("tool_input") or {}).get("command") or ""
        hit = check(cmd)
    except Exception:
        return 0
    if not hit:
        return 0
    tool, pat, why = hit
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON.format(tool=tool, pat=pat, why=why, bracket=_bracket(pat)),
    }}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
