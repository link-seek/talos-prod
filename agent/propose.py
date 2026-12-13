#!/usr/bin/env python3
"""提案 agent：把 triage 结果变成一个经过校验的 PR。

与 triage 的边界：
  * 这里**没有集群访问**：一旦发现 TALOSCONFIG/KUBECONFIG 就拒绝运行；
  * 输入只有 triage 的结构化 JSON，看不到原始日志；
  * 产物只有 edits 或 diff，且必须通过路径白名单 + 仓内校验。

为什么默认让模型输出 search/replace（edits）而不是 unified diff：
  LLM 对行号不可靠，diff 经常 apply 失败；`old` 精确唯一匹配 + 本地生成
  diff，可以把"编辑意图"和"补丁正确性"分开。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import llm, schema  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROMPT_PATH = os.path.join(ROOT, "agent", "prompts", "propose.md")

ALLOWED_PREFIXES = ("talos/", "docs/")
DENIED_PREFIXES = (".github/", "agent/", "clusters/poc/flux-system/")
DENIED_FRAGMENTS = ("secret", "credential", ".env", "kubeconfig", "talosconfig")
MAX_EDIT_CHARS = 200_000


class ProposeError(Exception):
    pass


def ensure_no_cluster_credentials() -> None:
    for key in ("TALOSCONFIG", "KUBECONFIG"):
        if os.environ.get(key):
            raise ProposeError(
                f"检测到 {key}：propose 必须零集群权限，请从环境里移除"
            )


def extract_diff(text: str) -> str:
    if not isinstance(text, str):
        raise ProposeError("模型回复不是文本")
    match = re.search(r"```diff\s*\n(.*?)```", text, re.S)
    if not match:
        raise ProposeError("模型回复里没有 ```diff 代码块")
    diff = match.group(1)
    if not diff.strip():
        raise ProposeError("空 diff：提案放弃，交给人类")
    return diff


def diff_paths(diff: str) -> list[str]:
    paths = []
    for line in diff.splitlines():
        if line.startswith("+++ ") or line.startswith("--- "):
            path = line[4:].strip()
            if path == "/dev/null":
                continue
            if path.startswith("a/") or path.startswith("b/"):
                path = path[2:]
            paths.append(path)
    return sorted(set(paths))


def check_paths(paths: list[str]) -> None:
    if not paths:
        raise ProposeError("diff/edits 里没有文件路径")
    for path in paths:
        if ".." in path or path.startswith("/"):
            raise ProposeError(f"非法路径: {path}")
        if path.startswith(DENIED_PREFIXES):
            raise ProposeError(f"禁止修改: {path}")
        low = path.lower()
        if any(fragment in low for fragment in DENIED_FRAGMENTS):
            raise ProposeError(f"路径疑似凭证: {path}")
        if not path.startswith(ALLOWED_PREFIXES):
            raise ProposeError(f"不在允许目录 {ALLOWED_PREFIXES}: {path}")


def extract_edits(text: str) -> list[dict]:
    obj = schema.extract_json(text)
    edits = obj.get("edits")
    if not isinstance(edits, list):
        raise ProposeError("模型回复缺少 edits 数组")
    out = []
    for idx, edit in enumerate(edits):
        if not isinstance(edit, dict):
            raise ProposeError(f"edits[{idx}] 不是对象")
        path = edit.get("file")
        old = edit.get("old")
        new = edit.get("new")
        if not isinstance(path, str) or not path:
            raise ProposeError(f"edits[{idx}].file 必须是非空字符串")
        if not isinstance(old, str) or not old:
            raise ProposeError(f"edits[{idx}].old 必须是非空字符串")
        if not isinstance(new, str):
            raise ProposeError(f"edits[{idx}].new 必须是字符串")
        if len(old) + len(new) > MAX_EDIT_CHARS:
            raise ProposeError(f"edits[{idx}] 过大")
        out.append({"file": path, "old": old, "new": new})
    return out


def apply_edits(repo: str, edits: list[dict]) -> str:
    """精确替换唯一子串，然后由 git 生成 diff（不再依赖模型行号）。"""
    check_paths([e["file"] for e in edits])
    for edit in edits:
        path = os.path.join(repo, edit["file"])
        if not os.path.isfile(path):
            raise ProposeError(f"目标文件不存在: {edit['file']}")
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        count = text.count(edit["old"])
        if count != 1:
            raise ProposeError(
                f"{edit['file']}: old 出现 {count} 次，必须唯一；请扩大上下文"
            )
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace(edit["old"], edit["new"], 1))
    return git(repo, "diff", "--no-color").stdout


def git(repo: str, *args: str, input_text: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    cp = subprocess.run(
        ["git", "-C", repo, *args],
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and cp.returncode != 0:
        raise ProposeError(f"git {' '.join(args)} 失败: {(cp.stderr or cp.stdout)[:600]}")
    return cp


def validate_repo(repo: str) -> str:
    checks = [
        ("nodes", [sys.executable, "talos/check_nodes.py"]),
    ]
    output = []
    for name, cmd in checks:
        cp = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=False)
        output.append(f"$ {' '.join(cmd)}\n{cp.stdout}{cp.stderr}")
        if cp.returncode != 0:
            raise ProposeError(f"仓内校验 {name} 失败:\n{cp.stdout}{cp.stderr}")
    return "\n".join(output)


def fetch_triage_from_issue(repo: str, issue: int) -> dict:
    cp = subprocess.run(
        ["gh", "issue", "view", str(issue), "-R", repo, "--json", "comments"],
        capture_output=True,
        text=True,
        check=False,
    )
    if cp.returncode != 0:
        raise ProposeError(f"读取 issue 失败: {(cp.stderr or cp.stdout)[:400]}")
    comments = json.loads(cp.stdout).get("comments") or []
    for comment in reversed(comments):
        match = re.search(r"<!-- ai-triage-b64:([A-Za-z0-9+/=]+) -->", comment.get("body") or "")
        if match:
            raw = base64.b64decode(match.group(1)).decode("utf-8")
            return schema.validate_result(json.loads(raw))
    raise ProposeError(f"issue #{issue} 里没有 ai-triage 结果")


def build_prompt(triage: dict, repo_dir: str = ".") -> str:
    with open(PROMPT_PATH, encoding="utf-8") as fh:
        system = fh.read()
    prompt = (
        system
        + "\n\n## 本次 triage 结果\n\n```json\n"
        + json.dumps(triage, ensure_ascii=False, indent=2)
        + "\n```\n"
    )
    change = triage.get("suggested_change") or {}
    target = change.get("target_file")
    if target:
        path = os.path.join(repo_dir, target)
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                content = fh.read()[:8000]
            prompt += (
                f"\n\n## 目标文件当前内容（{target}）\n\n```\n"
                + content
                + "\n```\n\n请基于以上内容输出 search/replace edits。"
            )
    return prompt


def stage_all(repo_dir: str) -> None:
    """暂存改动，但排除 Python 字节码（import 会生成 __pycache__）。"""
    git(
        repo_dir, "add", "-A", "--", ".",
        ":(exclude)**/__pycache__/**",
        ":(exclude)**/*.pyc",
    )


def finalize_pr(repo_dir: str, repo: str, branch: str, triage: dict, issue: int) -> str:
    validation = validate_repo(repo_dir)
    stage_all(repo_dir)
    git(
        repo_dir,
        "-c", "user.name=ai-ops-bot",
        "-c", "user.email=ai-ops-bot@users.noreply.github.com",
        "commit", "-m", f"ai: propose fix for #{issue}",
    )
    git(repo_dir, "push", "-u", "origin", branch)
    body = (
        f"AI 提案，来自 #{issue} 的只读 triage。\n\n"
        f"## triage\n\n```json\n{json.dumps(triage, ensure_ascii=False, indent=2)}\n```\n\n"
        f"## 仓内校验\n\n```\n{validation}\n```\n\n"
        "> 合并前必须人工 review；合并后由 `artifact-push` + Flux 投递。"
    )
    cp = subprocess.run(
        ["gh", "pr", "create", "-R", repo, "--head", branch,
         "--title", f"ai: {triage['root_cause'][:60]}",
         "--body-file", "-"],
        input=body,
        capture_output=True,
        text=True,
        check=False,
    )
    if cp.returncode != 0:
        raise ProposeError(f"创建 PR 失败: {(cp.stderr or cp.stdout)[:600]}")
    return cp.stdout.strip()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-dir", default=".")
    parser.add_argument("--triage-file", default="")
    parser.add_argument("--from-issue", type=int, default=0)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--issue", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--branch", default="")
    parser.add_argument("--stub-diff", default="", help="离线模式：直接从文件/字符串读 diff，不调模型")
    args = parser.parse_args(argv[1:])

    ensure_no_cluster_credentials()

    if args.triage_file:
        with open(args.triage_file, encoding="utf-8") as fh:
            triage = schema.validate_result(json.load(fh))
        issue = args.issue or 0
    elif args.from_issue:
        if not args.repo:
            raise ProposeError("--from-issue 需要 --repo 或 GITHUB_REPOSITORY")
        triage = fetch_triage_from_issue(args.repo, args.from_issue)
        issue = args.from_issue
    else:
        raise ProposeError("需要 --triage-file 或 --from-issue")

    branch = args.branch or f"ai/propose-{issue or 'manual'}-{int(time.time())}"

    # 离线 diff 通道（测试/兜底）
    if args.stub_diff:
        if os.path.exists(args.stub_diff):
            with open(args.stub_diff, encoding="utf-8") as fh:
                text = fh.read()
        else:
            text = args.stub_diff
        diff = extract_diff(text) if text.lstrip().startswith("```") else text
        check_paths(diff_paths(diff))
        git(args.repo_dir, "apply", "--check", "-", input_text=diff)
        if args.dry_run:
            print(diff)
            return 0
        git(args.repo_dir, "checkout", "-B", branch)
        git(args.repo_dir, "apply", "--index", "-", input_text=diff)
        print(f"created PR: {finalize_pr(args.repo_dir, args.repo, branch, triage, issue)}")
        return 0

    prompt = build_prompt(triage, args.repo_dir)
    message = llm.chat([
        {"role": "system", "content": prompt},
        {"role": "user", "content": "请输出最小 search/replace edits。"},
    ])
    content = message.get("content") or ""
    if "```diff" in content:
        # 兼容模型直接给 diff 的情况
        diff = extract_diff(content)
        check_paths(diff_paths(diff))
        git(args.repo_dir, "apply", "--check", "-", input_text=diff)
        if args.dry_run:
            print(diff)
            return 0
        git(args.repo_dir, "checkout", "-B", branch)
        git(args.repo_dir, "apply", "--index", "-", input_text=diff)
        print(f"created PR: {finalize_pr(args.repo_dir, args.repo, branch, triage, issue)}")
        return 0

    edits = extract_edits(content)
    if not edits:
        raise ProposeError("空 edits：提案放弃，交给人类")
    check_paths([e["file"] for e in edits])

    if args.dry_run:
        diff = apply_edits(args.repo_dir, edits)
        git(args.repo_dir, "checkout", "--", ".")
        print(diff)
        return 0

    git(args.repo_dir, "checkout", "-B", branch)
    apply_edits(args.repo_dir, edits)
    print(f"created PR: {finalize_pr(args.repo_dir, args.repo, branch, triage, issue)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (ProposeError, schema.SchemaError, llm.LLMError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
