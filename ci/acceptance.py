#!/usr/bin/env python3
"""平台 Secret 主干道验收：只读检查，输出 PASS/FAIL 表。

用法：python3 ci/acceptance.py --scope g0|full
- g0   ：治理底座（environment / variables / ruleset / 漂移基线）
- full ：g0 + 后续阶段（未实现的阶段显式 SKIP，不会假绿）

输出：
- stdout 表格
- $GITHUB_STEP_SUMMARY（若存在）追加 Markdown 表
- /tmp/acceptance.json 机器可读结果
任何 FAIL → 退出码 1（CI 红）。SKIP/PENDING 不算失败。
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

REPO = os.environ.get("GITHUB_REPOSITORY", "link-seek/talos-prod")
WS = ".github/workflows"
BASE = "ci/workflow-baseline.json"

results = []  # (group, item, status, evidence)


def add(group, item, status, evidence=""):
    results.append((group, item, status, evidence))


def gh_api(path):
    try:
        out = subprocess.run(
            ["gh", "api", path],
            capture_output=True, text=True, timeout=30,
        )
        if out.returncode != 0:
            return None
        return json.loads(out.stdout or "{}")
    except Exception:
        return None


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------- G0：治理底座 ----------------

def check_g0():
    env = gh_api(f"repos/{REPO}/environments/infisical-prod")
    add("G0", "environment infisical-prod 存在", "PASS" if env else "FAIL",
        "api: environments/infisical-prod")

    if env:
        revs = [
            r["reviewer"]["login"]
            for rule in env.get("protection_rules", [])
            if rule.get("type") == "required_reviewers"
            for r in rule.get("reviewers", [])
        ]
        add("G0", "environment 有 required reviewer", "PASS" if revs else "FAIL",
            "reviewer=" + ",".join(revs))
    else:
        add("G0", "environment 有 required reviewer", "FAIL", "environment 不存在")

    pol = gh_api(f"repos/{REPO}/environments/infisical-prod/deployment-branch-policies")
    names = [p.get("name") for p in (pol or {}).get("branch_policies", [])]
    add("G0", "environment 仅允许 main 部署", "PASS" if "main" in names else "FAIL",
        "policies=" + ",".join(names or ["<none>"]))

    vars_repo = {}
    out = subprocess.run(["gh", "variable", "list", "-R", REPO, "--json", "name,value"],
                         capture_output=True, text=True)
    if out.returncode == 0:
        vars_repo = {v["name"]: v["value"] for v in json.loads(out.stdout or "[]")}
    need = ["INFISICAL_HOST", "INFISICAL_PROJECT_SLUG", "INFISICAL_ENV_SLUG"]
    missing = [n for n in need if n not in vars_repo]
    add("G0", "repo variables 三项齐全", "PASS" if not missing else "FAIL",
        "missing=" + ",".join(missing) if missing else "host=" + vars_repo.get("INFISICAL_HOST", ""))

    out = subprocess.run(["gh", "variable", "list", "--env", "infisical-prod", "-R", REPO,
                          "--json", "name,value"], capture_output=True, text=True)
    envvars = {}
    if out.returncode == 0:
        envvars = {v["name"]: v["value"] for v in json.loads(out.stdout or "[]")}
    add("G0", "environment variable INFISICAL_ADMIN_EMAIL", "PASS" if "INFISICAL_ADMIN_EMAIL" in envvars else "WARN",
        envvars.get("INFISICAL_ADMIN_EMAIL", "<missing>"))

    rss = gh_api(f"repos/{REPO}/rulesets") or []
    hit = None
    for r in rss if isinstance(rss, list) else []:
        if r.get("name") == "protect-main" and r.get("enforcement") == "active":
            hit = gh_api(f"repos/{REPO}/rulesets/{r['id']}")
    rules = [x.get("type") for x in (hit or {}).get("rules", [])]
    need_rules = {"deletion", "non_fast_forward", "pull_request", "required_status_checks"}
    add("G0", "ruleset protect-main 生效且含 4 条规则",
        "PASS" if hit and need_rules.issubset(set(rules)) else "FAIL",
        "rules=" + ",".join(rules or ["<none>"]))

    # 漂移基线
    if not os.path.exists(BASE):
        add("G0", "漂移基线存在且与现状一致", "FAIL", "基线文件缺失")
    else:
        base = json.load(open(BASE, encoding="utf-8")).get("_files", {})
        cur = {n: sha256(os.path.join(WS, n)) for n in sorted(os.listdir(WS))
               if n.endswith((".yml", ".yaml"))}
        diff = [n for n in cur if base.get(n) != cur[n]] + [n for n in base if n not in cur]
        add("G0", "漂移基线存在且与现状一致", "PASS" if not diff else "FAIL",
            "一致" if not diff else "diff=" + ",".join(sorted(set(diff))[:5]))

    sec = subprocess.run(["gh", "secret", "list", "--env", "infisical-prod", "-R", REPO],
                         capture_output=True, text=True)
    cnt = len([l for l in sec.stdout.splitlines() if l.strip()]) if sec.returncode == 0 else -1
    add("G0", "environment secret 数量（G1 前应为 0）",
        "PASS" if cnt == 0 else ("FAIL" if cnt > 0 else "WARN"), f"count={cnt}")


# ---------------- 后续阶段：未实现则 SKIP ----------------

def check_later():
    for item, reason in [
        ("G1 根材料入集群（infisical-env 三键）", "待 G1 实施"),
        ("G1 ci-writer / operator-reader 可登录", "待 G1 实施"),
        ("G1 root token 不在任何 k8s Secret", "待 G1 实施"),
        ("G2 pg_dump 备份新鲜度 <26h", "待 G2 实施"),
        ("G2 恢复演练可读回 secret", "待 G2 实施"),
        ("G3 operator Ready + CRD 齐全", "待 G3 实施"),
        ("G3 镜像 digest 与清单一致", "待 G3 实施"),
        ("G4 canary 改值 ≤60s + auto-reload", "待 G4 实施"),
        ("G5 迁移后 key 集合一致", "待 G5 实施"),
        ("G6 命令式 Secret 引用数=0（排除 SOPS）", "待 G6 实施"),
        ("G6 app-deployer 应用 ns 不可写 secret", "待 G6 实施"),
    ]:
        add("LATER", item, "SKIP", reason)


def render(scope):
    order = {"FAIL": 0, "WARN": 1, "PENDING": 2, "PASS": 3, "SKIP": 4}
    w1 = max(len(r[1]) for r in results) if results else 10
    lines = []
    lines.append(f"{'group':<6} {'item':<{w1}}  status   evidence")
    for g, i, s, e in results:
        lines.append(f"{g:<6} {i:<{w1}}  {s:<7}  {e}")
    table = "\n".join(lines)
    print(table)

    md = ["## 平台 Secret 主干道验收报告", "",
          f"scope=`{scope}` · repo=`{REPO}`", "",
          "| 组 | 检查项 | 结果 | 证据 |", "|---|---|---|---|"]
    for g, i, s, e in results:
        md.append(f"| {g} | {i} | **{s}** | {e} |")
    fails = [r for r in results if r[2] == "FAIL"]
    md += ["", f"**结论：{'不通过（' + str(len(fails)) + ' 项 FAIL）' if fails else '通过'}**", ""]
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n".join(md))
    with open("/tmp/acceptance.json", "w", encoding="utf-8") as f:
        json.dump({"scope": scope, "results": [
            {"group": g, "item": i, "status": s, "evidence": e} for g, i, s, e in results
        ]}, f, ensure_ascii=False, indent=2)
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", choices=["g0", "full"], default="g0")
    args = ap.parse_args()
    check_g0()
    if args.scope == "full":
        check_later()
    return render(args.scope)


if __name__ == "__main__":
    sys.exit(main())
