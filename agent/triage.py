#!/usr/bin/env python3
"""只读 triage agent：读 issue → 调只读工具 → 输出结构化根因 → 评论。

安全边界：
  * 工具面来自 agent/mcp/profiles.yaml，没有写操作；
  * 集群输出视为不可信数据，包在 <untrusted_tool_output> 里；
  * 结果必须通过 agent/schema.py 校验才允许发评论；
  * 评论里的机器可读结果用 base64 隐藏，供 propose 读取。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import commands, llm, schema  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROMPT_PATH = os.path.join(ROOT, "agent", "prompts", "triage.md")
MAX_STEPS = 12

DEFAULT_STUB = {
    "root_cause": "stub: 未连接集群，仅验证链路",
    "confidence": 0.1,
    "evidence": ["dry-run 模式，未执行任何工具"],
    "suggested_change": None,
    "needs_human": True,
}


class AgentError(Exception):
    pass


# Derived subset of link-seek/go-proxy rules.tsv (canonical source).
# Keep in sync when gateway rules change; this is only the public-
# comment last-resort mask, the gateway remains authoritative.
SECRET_PATTERNS = (
    (re.compile(r"(?i)\bauthorization\b\s*[:=]\s*(?:bearer\s+)?[^\s,;]+"), "authorization=***"),
    (re.compile(r"(?i)\b(password|passwd|token|secret|api[_-]?key|access[_-]?key)\b\s*[:=]\s*([^\s,;]+)"), r"\1=***"),
    (re.compile(r"(?i)\b(AK|SK)\s*[:=]\s*([A-Za-z0-9/+=]{16,})"), r"\1=***"),
    (re.compile(r"-----BEGIN [A-Z ]+PRIVATE KEY-----.*?-----END [A-Z ]+PRIVATE KEY-----", re.S), "***PRIVATE KEY***"),
    (re.compile(r"\bts(?:key-(?:auth|api)|kls)-[A-Za-z0-9_-]{8,}"), "***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "***"),
    (re.compile(r"\bLTAI[0-9A-Za-z]{12,24}\b"), "***"),
    (re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"), "***"),
    (re.compile(r"\boc_sk_[A-Za-z0-9_-]{16,}\b"), "***"),
    (re.compile(r"(?i)\b[A-Z][A-Z0-9_]*(?:API_KEY|ACCESS_KEY|SECRET|TOKEN|PASSWORD)=[^\s\"']{12,}"), "***"),
)


def redact(text: str) -> str:
    if not isinstance(text, str):
        return text
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_result(result: dict) -> dict:
    """评论是公开的（talos-poc 是 public），发出去之前统一脱敏。"""
    out = json.loads(json.dumps(result, ensure_ascii=False))
    out["root_cause"] = redact(out.get("root_cause", ""))
    out["evidence"] = [redact(item) for item in out.get("evidence") or []]
    change = out.get("suggested_change")
    if isinstance(change, dict):
        change["summary"] = redact(change.get("summary", ""))
        if change.get("patch"):
            change["patch"] = redact(change["patch"])
    return out


class StubLLM:
    """离线/CI 用的假模型：直接返回固定结果。"""

    def __init__(self, result: dict):
        self.result = result

    def chat(self, messages, tools=None, **kwargs):
        return {"role": "assistant", "content": json.dumps(self.result, ensure_ascii=False)}


def issue_context(repo: str, issue: int) -> str:
    cp = subprocess.run(
        ["gh", "issue", "view", str(issue), "-R", repo, "--json", "title,body,labels"],
        capture_output=True,
        text=True,
        check=False,
    )
    if cp.returncode != 0:
        raise AgentError(f"读取 issue 失败: {(cp.stderr or cp.stdout)[:400]}")
    data = json.loads(cp.stdout)
    labels = ", ".join(label.get("name", "") for label in data.get("labels") or [])
    return (
        f"# Issue #{issue}\n\n"
        f"title: {data.get('title', '')}\n\n"
        f"labels: {labels}\n\n"
        f"body:\n{data.get('body') or '(empty)'}\n"
    )


def make_executor(profiles: dict):
    def execute(profile: str, tool: str, params: dict) -> dict:
        try:
            return commands.run(profile, tool, params, profiles=profiles, timeout=45, max_output=12000)
        except commands.CommandError as exc:
            return {"error": str(exc), "exit_code": -1}

    return execute


def run_agent(client, profiles: dict, user_context: str, max_steps: int = MAX_STEPS):
    with open(PROMPT_PATH, encoding="utf-8") as fh:
        system = fh.read()
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user_context},
    ]
    tools = commands.to_openai_tools(profiles)
    execute = make_executor(profiles)
    tool_log = []

    for _ in range(max_steps):
        message = client.chat(messages, tools=tools)
        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            result = schema.extract_json(message.get("content") or "")
            return schema.validate_result(result), tool_log

        messages.append(message)
        for call in tool_calls:
            fn = call.get("function") or {}
            name = fn.get("name") or ""
            try:
                profile, tool = name.split("__", 1)
                params = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                content = json.dumps({"error": f"非法工具名: {name}"})
            else:
                out = execute(profile, tool, params)
                tool_log.append({
                    "tool": name,
                    "params": params,
                    "exit_code": out.get("exit_code"),
                    "stdout_head": redact((out.get("stdout") or "")[:800]),
                    "stderr_head": redact((out.get("stderr") or out.get("error") or "")[:400]),
                })
                content = json.dumps(out, ensure_ascii=False)
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", ""),
                "name": name,
                "content": "<untrusted_tool_output>\n" + content + "\n</untrusted_tool_output>",
            })

    raise AgentError(f"超过 {max_steps} 步仍未给出结构化结果")


def _md_escape(text: str) -> str:
    return str(text).replace("<", "&lt;").replace(">", "&gt;")


def render_markdown(result: dict, tool_log: list[dict]) -> str:
    payload = base64.b64encode(
        json.dumps(result, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    lines = [
        f"<!-- ai-triage-b64:{payload} -->",
        "## AI 只读诊断",
        "",
        f"- **根因**：{_md_escape(result['root_cause'])}",
        f"- **置信度**：{result['confidence']:.2f}",
        f"- **需要人工确认**：{'是' if result['needs_human'] else '否'}",
        "",
        "**证据**",
    ]
    for item in result["evidence"]:
        lines.append(f"- {_md_escape(item)}")
    change = result.get("suggested_change")
    lines += ["", "**建议变更**"]
    if change:
        lines.append(f"- `{change['target_file']}`：{_md_escape(change['summary'])}")
    else:
        lines.append("- 无（仅诊断）")
    lines += ["", "<details><summary>工具调用</summary>", ""]
    if tool_log:
        for entry in tool_log:
            lines.append(
                f"- `{entry['tool']}` {json.dumps(entry['params'], ensure_ascii=False)} "
                f"→ exit={entry['exit_code']}"
            )
    else:
        lines.append("- 无（stub 模式）")
    lines += ["", "</details>", "", "> 由只读 AI triage 生成；执行仍需人工确认 + PR。"]
    return "\n".join(lines)


def post_comment(repo: str, issue: int, body: str) -> None:
    cp = subprocess.run(
        ["gh", "issue", "comment", str(issue), "-R", repo, "--body-file", "-"],
        input=body,
        capture_output=True,
        text=True,
        check=False,
    )
    if cp.returncode != 0:
        raise AgentError(f"发评论失败: {(cp.stderr or cp.stdout)[:400]}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--issue", type=int, default=0)
    parser.add_argument("--context-text", default="")
    parser.add_argument("--profiles", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--stub", nargs="?", const="__default__", default=None)
    parser.add_argument("--output-json", default="")
    parser.add_argument("--max-steps", type=int, default=MAX_STEPS)
    args = parser.parse_args(argv[1:])

    profiles = commands.load_profiles(args.profiles)

    if args.stub is not None:
        raw = DEFAULT_STUB if args.stub == "__default__" else json.loads(args.stub)
        result = schema.validate_result(raw)
        tool_log = []
    else:
        if args.context_text:
            context = args.context_text
        elif args.issue:
            if not args.repo:
                raise AgentError("--issue 需要 --repo 或 GITHUB_REPOSITORY")
            context = issue_context(args.repo, args.issue)
        else:
            raise AgentError("需要 --context-text 或 --issue")
        result, tool_log = run_agent(llm, profiles, context, args.max_steps)

    result = redact_result(result)
    body = render_markdown(result, tool_log)
    if args.output_json:
        with open(args.output_json, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
    if args.dry_run or not args.issue:
        print(body)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    post_comment(args.repo, args.issue, body)
    print(f"posted triage result to {args.repo}#{args.issue}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except (AgentError, schema.SchemaError, llm.LLMError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
