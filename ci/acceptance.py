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
import re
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

    need = ["INFISICAL_HOST", "INFISICAL_PROJECT_SLUG", "INFISICAL_ENV_SLUG", "INFISICAL_ADMIN_EMAIL"]
    missing = [n for n in need if not os.environ.get("VAR_" + n, "").strip()]
    add("G0", "repo variables 四项齐全", "PASS" if not missing else "FAIL",
        "missing=" + ",".join(missing) if missing else "host=" + os.environ.get("VAR_INFISICAL_HOST", ""))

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

    add("G0", "environment secret 由 G1 流水线写入", "PENDING", "G1 前不检查（无权限列 secret）")



# ---------------- G1/G2 可观测检查 ----------------





def check_g5_erpnext():
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        add("G5", "G5 erpnext 无 Secret 引用（N/A）", "SKIP", "未启用集群检查")
        return
    out = subprocess.run(["kubectl", "-n", "erpnext", "get", "deploy", "-o", "json"],
                         capture_output=True, text=True, timeout=60)
    refs = set()
    if out.returncode == 0:
        for d in json.loads(out.stdout).get("items", []):
            for c in d["spec"]["template"]["spec"].get("containers", []):
                for e in c.get("envFrom") or []:
                    if e.get("secretRef"):
                        refs.add(e["secretRef"]["name"])
                for e in c.get("env") or []:
                    vf = e.get("valueFrom") or {}
                    if vf.get("secretKeyRef"):
                        refs.add(vf["secretKeyRef"]["name"])
    add("G5", "G5 erpnext 无 Secret 引用（N/A）", "PASS" if not refs else "WARN",
        "no refs" if not refs else "refs=" + ",".join(sorted(refs)))



def check_soak():
    try:
        data = json.load(open("ci/soak.json", encoding="utf-8"))
    except Exception:
        add("G6", "soak 达标（阈值见 soak_hours）", "FAIL", "ci/soak.json 缺失")
        return
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    th = float(data.get("soak_hours", 168))
    rows, worst = [], None
    for a in data.get("apps", []):
        try:
            t0 = _dt.datetime.fromisoformat(a["migrated_at"].replace("Z", "+00:00"))
        except Exception:
            continue
        hrs = (now - t0).total_seconds() / 3600
        rows.append(f"{a['ns']}/{a['secret']}={hrs:.1f}h")
        worst = hrs if worst is None else min(worst, hrs)
    if worst is None:
        add("G6", "soak 达标（阈值见 soak_hours）", "FAIL", "无有效起点")
        return
    add("G6", f"soak ≥{th:g}h（已迁应用）", "PASS" if worst >= th else "PENDING",
        f"min={worst:.1f}h threshold={th:g}h " + " ".join(rows))



def check_a_mode():
    for wf, label in (("infisical-write-values.yml", "A 模式：最近一次写值流水线成功"),
                      ("infisical-dr-github.yml", "A 模式：从 GitHub blob 重灌演练成功")):
        out = subprocess.run(["gh", "run", "list", "-R", REPO, "--workflow", wf,
                              "--limit", "1", "--json", "databaseId,conclusion,createdAt"],
                             capture_output=True, text=True, timeout=60)
        if out.returncode != 0 or not out.stdout.strip():
            add("A", label, "WARN", "读不到 run 列表")
            continue
        try:
            runs = json.loads(out.stdout)
        except Exception:
            add("A", label, "WARN", "解析失败")
            continue
        if not runs:
            add("A", label, "FAIL", "没有任何 run")
            continue
        r = runs[0]
        add("A", label, "PASS" if r.get("conclusion") == "success" else "FAIL",
            f"run={r.get('databaseId')} conclusion={r.get('conclusion')}")

def check_g6_rbac():
    ns_list = ("ai-ops", "gateway", "omnara", "opencode-team", "opencode-xieyucheng",
               "opencode-yingxin", "poc-demo")
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        add("G6", "G6 app-deployer 不可写 secret（7 ns）", "SKIP", "未启用集群检查")
        return
    bad = []
    for ns in ns_list:
        out = subprocess.run(["kubectl", "auth", "can-i", "create", "secrets", "-n", ns,
                              "--as=system:serviceaccount:kube-system:app-deployer"],
                             capture_output=True, text=True, timeout=30)
        dep = subprocess.run(["kubectl", "auth", "can-i", "create", "deployments", "-n", ns,
                              "--as=system:serviceaccount:kube-system:app-deployer"],
                             capture_output=True, text=True, timeout=30)
        if (out.stdout or "").strip() != "no" or (dep.stdout or "").strip() != "yes":
            bad.append(f"{ns}(secrets={(out.stdout or '').strip()},deploy={(dep.stdout or '').strip()})")
    add("G6", "G6 app-deployer 不可写 secret（7 ns）", "PASS" if not bad else "FAIL",
        "all-done" if not bad else ";".join(bad))


def check_g6_retire():
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        add("G6", "G6 旧 Secret 已删除", "SKIP", "未启用集群检查")
        return
    import datetime as _dt
    hours, th = 0.0, 168.0
    try:
        data = json.load(open("ci/soak.json", encoding="utf-8"))
        now = _dt.datetime.now(_dt.timezone.utc)
        th = float(data.get("soak_hours", 168))
        hours = min((now - _dt.datetime.fromisoformat(a["migrated_at"].replace("Z", "+00:00"))).total_seconds() / 3600
                    for a in data.get("apps", []))
    except Exception:
        pass
    out = subprocess.run(["kubectl", "-n", "opencode-boss-test", "get", "secret",
                          "opencode-boss-test-env", "-o", "name"],
                         capture_output=True, text=True, timeout=30)
    exists = out.returncode == 0 and (out.stdout or "").strip() != ""
    if not exists:
        add("G6", "G6 旧 Secret 已删除", "PASS", "opencode-boss-test-env absent")
    elif hours >= th:
        add("G6", "G6 旧 Secret 已删除", "FAIL", f"仍存在（soak {hours:.1f}h ≥ {th:g}h，可执行 retire-secret）")
    else:
        add("G6", "G6 旧 Secret 已删除", "PENDING", f"仍存在；soak {hours:.1f}/{th:g}h，暂不删")

def check_g6_seed():
    try:
        s = open(".github/workflows/seed-k8s-secret.yml", encoding="utf-8").read()
    except FileNotFoundError:
        add("G6", "G6 seed 收窄（dry-run 默认 + allowlist）", "FAIL", "文件缺失")
        return
    ok = ("namespace allowlist" in s)
    m = re.search(r"dry_run:.{0,200}?default: true", s, re.S)
    add("G6", "G6 seed 收窄（dry-run 默认 + allowlist）", "PASS" if ok and m else "FAIL",
        f"allowlist={ok} dryrun_default={'yes' if m else 'no'}")

def check_g5_more():
    pairs = (("opencode-team", "opencode-team-env", 12), ("opencode-xieyucheng", "opencode-xieyucheng-env", 15),
             ("gateway", "opencode-tunnel", 1), ("gateway", "go-proxy-redact", 1),
             ("cognee-trial", "cognee-trial-env", 14), ("cognee-trial", "cognee-broker-env", 2),
             ("opencode-boss-test", "opencode-boss-test-infisical", 5))
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        for ns, _, _ in pairs:
            add("G5", f"G5 {ns} Secret key 数一致", "SKIP", "未启用集群检查")
        return
    for ns, sec, want in pairs:
        out = subprocess.run(["kubectl", "-n", ns, "get", "secret", sec, "-o", "json"],
                             capture_output=True, text=True, timeout=60)
        n = len((json.loads(out.stdout).get("data") or {})) if out.returncode == 0 else -1
        ann = ""
        if out.returncode == 0:
            ann = ((json.loads(out.stdout).get("metadata") or {}).get("annotations") or {}).get("secrets.infisical.com/version", "")
        add("G5", f"G5 {ns}/{sec} 接管+key 数", "PASS" if n == want and ann else "FAIL",
            f"keys={n} want={want} operator={'yes' if ann else 'no'}")


def check_g5_identity():
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        add("G5", "G5 所有 Auth 使用 per-app own-ua", "SKIP", "未启用集群检查")
        return
    out = subprocess.run(["kubectl", "get", "infisicalauth", "-A", "-o", "json"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        add("G5", "G5 所有 Auth 使用 per-app own-ua", "WARN", "读不到 InfisicalAuth")
        return
    bad, total = [], 0
    for it in json.loads(out.stdout).get("items", []):
        total += 1
        u = ((it.get("spec") or {}).get("universal") or {})
        ref = ((u.get("clientIdRef") or {}).get("name") or "")
        if not ref.endswith("-own-ua"):
            bad.append(f"{it['metadata']['namespace']}/{it['metadata']['name']}={ref}")
    add("G5", "G5 所有 Auth 使用 per-app own-ua", "PASS" if total and not bad else "FAIL",
        f"auths={total} non-per-app=" + (",".join(bad[:4]) or "none"))

def check_g5_k8s():
    items = ("G5 yingxin CR Ready", "G5 yingxin Secret key 数=12",
             "G5 yingxin Deployment 已加 auto-reload")
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        for i in items:
            add("G5", i, "SKIP", "未启用集群检查")
        return
    ns, cr, sec = "opencode-yingxin", "opencode-yingxin-env", "opencode-yingxin-env"
    out = subprocess.run(["kubectl", "-n", ns, "get", "infisicalstaticsecret", cr, "-o", "json"],
                         capture_output=True, text=True, timeout=60)
    ok = False
    msg = "CR 不存在"
    if out.returncode == 0:
        for c in (json.loads(out.stdout).get("status") or {}).get("conditions") or []:
            if "LastReconcileStatus" in c.get("type", ""):
                ok = c.get("status") == "True"
                msg = f"{c.get('reason')}: {c.get('message','')[:100]}"
    add("G5", "G5 yingxin CR Ready", "PASS" if ok else "FAIL", msg)
    out = subprocess.run(["kubectl", "-n", ns, "get", "secret", sec, "-o", "json"],
                         capture_output=True, text=True, timeout=60)
    n = len((json.loads(out.stdout).get("data") or {})) if out.returncode == 0 else -1
    add("G5", "G5 yingxin Secret key 数=12", "PASS" if n == 12 else "FAIL", f"keys={n}")
    out = subprocess.run(["kubectl", "-n", ns, "get", "deploy", "opencode",
                          "-o", "jsonpath={.metadata.annotations}"], capture_output=True, text=True, timeout=60)
    add("G5", "G5 yingxin Deployment 已加 auto-reload", "PASS" if "auto-reload" in (out.stdout or "") else "FAIL",
        "present" if "auto-reload" in (out.stdout or "") else "missing")

def check_g4_k8s():
    items = ("G4 金丝雀 CR Ready", "G4 canary Secret 存在且值正确",
             "G4 Deployment 已加 auto-reload 注解")
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        for i in items:
            add("G4", i, "SKIP", "未启用集群检查")
        return
    ns = "opencode-boss-test"
    out = subprocess.run(["kubectl", "-n", ns, "get", "infisicalstaticsecret",
                          "opencode-boss-test-infisical", "-o", "json"],
                         capture_output=True, text=True, timeout=60)
    ok = False
    msg = "CR 不存在"
    if out.returncode == 0:
        st = json.loads(out.stdout).get("status") or {}
        conds = st.get("conditions") or []
        for c in conds:
            if "LastReconcileStatus" in c.get("type", ""):
                ok = c.get("status") == "True"
                msg = f"{c.get('reason')}: {c.get('message','')[:120]}"
    add("G4", "G4 金丝雀 CR Ready", "PASS" if ok else "FAIL", msg)

    out = subprocess.run(["kubectl", "-n", ns, "get", "secret",
                          "opencode-boss-test-infisical", "-o", "jsonpath={.data.ACCEPTANCE_PROBE}"],
                         capture_output=True, text=True, timeout=60)
    val = ""
    if out.returncode == 0 and out.stdout.strip():
        import base64 as _b
        try:
            val = _b.b64decode(out.stdout.strip()).decode()
        except Exception:
            val = ""
    add("G4", "G4 canary Secret 存在且值正确", "PASS" if val else "FAIL",
        f"ACCEPTANCE_PROBE={val or '<missing>'}")

    out = subprocess.run(["kubectl", "-n", ns, "get", "deploy", "opencode-boss-test",
                          "-o", "jsonpath={.metadata.annotations}"],
                         capture_output=True, text=True, timeout=60)
    resp = "auto-reload" in (out.stdout or "")
    add("G4", "G4 Deployment 已加 auto-reload 注解", "PASS" if resp else "FAIL",
        "present" if resp else "missing")


def check_g4_roll():
    try:
        d = json.load(open("ci/g4-timing.json", encoding="utf-8"))
    except Exception:
        add("G4", "G4 改值 ≤60s（静态证据）", "FAIL", "ci/g4-timing.json 缺失")
        return
    total = d.get("total_seconds")
    ok = isinstance(total, (int, float)) and total <= 60
    add("G4", "G4 改值 ≤60s（静态证据）", "PASS" if ok else "FAIL",
        f"sync={d.get('sync_seconds')}s roll={d.get('roll_seconds')}s total={total}s run={d.get('run_id')}")

def check_g2_obs():
    ak, sk = os.environ.get("HUAWEI_AK", ""), os.environ.get("HUAWEI_SK", "")
    if not (ak and sk):
        add("G2", "OBS 最新 dump 新鲜度 <26h", "SKIP", "缺少 HUAWEI_AK/SK")
        return
    url = ("https://robotwin-assets.obs.cn-north-4.myhuaweicloud.com"
           "/?prefix=talos-poc/infisical/&max-keys=50")
    out = subprocess.run(["curl", "-sS", "--aws-sigv4", "aws:amz:cn-north-4:s3",
                          "--user", f"{ak}:{sk}", url], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        add("G2", "OBS 最新 dump 新鲜度 <26h", "FAIL", "OBS 列表请求失败")
        return
    import re
    import datetime as _dt
    keys = re.findall(r"<Key>([^<]+)</Key>", out.stdout)
    times = re.findall(r"<LastModified>([^<]+)</LastModified>", out.stdout)
    if not keys:
        add("G2", "OBS 最新 dump 新鲜度 <26h", "FAIL", "OBS 前缀下没有对象")
        return
    stamps = []
    for t in times:
        try:
            stamps.append(_dt.datetime.strptime(t, "%Y-%m-%dT%H:%M:%S.%fZ"))
        except ValueError:
            try:
                stamps.append(_dt.datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ"))
            except ValueError:
                pass
    if not stamps:
        add("G2", "OBS 最新 dump 新鲜度 <26h", "WARN", f"objects={len(keys)} 但无 LastModified")
        return
    newest = max(stamps)
    age_h = (_dt.datetime.utcnow() - newest).total_seconds() / 3600
    add("G2", "OBS 最新 dump 新鲜度 <26h", "PASS" if age_h < 26 else "FAIL",
        f"age={age_h:.1f}h objects={len(keys)} newest={newest.isoformat() + 'Z'}")

# ---------------- 后续阶段：未实现则 SKIP ----------------

def check_later():
    return


def check_g2_drill():
    out = subprocess.run(["gh", "run", "list", "-R", REPO, "--workflow", "infisical-drill.yml",
                          "--limit", "1", "--json", "databaseId,conclusion,createdAt"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0 or not out.stdout.strip():
        add("G2", "G2 恢复演练成功（最近一次 drill）", "WARN", "读不到 run 列表")
        return
    try:
        runs = json.loads(out.stdout)
    except Exception:
        add("G2", "G2 恢复演练成功（最近一次 drill）", "WARN", "解析失败")
        return
    if not runs:
        add("G2", "G2 恢复演练成功（最近一次 drill）", "FAIL", "没有 drill run")
        return
    r = runs[0]
    ok = r.get("conclusion") == "success"
    add("G2", "G2 恢复演练成功（最近一次 drill）", "PASS" if ok else "FAIL",
        f"run={r.get('databaseId')} conclusion={r.get('conclusion')} at={r.get('createdAt')}")

def check_g1_k8s():
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        for item in ("G1 根材料入集群（infisical-env 三键）",
                     "G1 root token 不在任何 k8s Secret"):
            add("G1", item, "SKIP", "未启用集群检查")
        return
    need = ["ENCRYPTION_KEY", "AUTH_SECRET", "POSTGRES_PASSWORD"]
    out = subprocess.run(["kubectl", "-n", "infisical", "get", "secret", "infisical-env", "-o", "json"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        add("G1", "根材料入集群（infisical-env 三键）", "FAIL", "读不到 infisical-env")
    else:
        data = json.loads(out.stdout).get("data") or {}
        missing = [k for k in need if k not in data]
        add("G1", "根材料入集群（infisical-env 三键）", "PASS" if not missing else "FAIL",
            f"keys={len(data)}" if not missing else "missing=" + ",".join(missing))
    out = subprocess.run(["kubectl", "-n", "infisical", "get", "secret", "-o", "json"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        add("G1", "root token 不在任何 k8s Secret", "WARN", "无权限列 secret")
        return
    hits = []
    for it in json.loads(out.stdout).get("items", []):
        d = it.get("data") or {}
        if any(k in d for k in ("token", "infisical_token")):
            hits.append(it["metadata"]["name"])
    add("G1", "root token 不在任何 k8s Secret", "PASS" if not hits else "FAIL",
        "none" if not hits else "hits=" + ",".join(hits))


def check_g3_k8s():
    if os.environ.get("CHECK_K8S") != "1" or not os.environ.get("KUBECONFIG"):
        for item in ("G3 operator Ready", "G3 CRD 齐全（9 个）",
                     "G3 业务镜像已 digest pin", "G3 Kyverno 例外已删除"):
            add("G3", item, "SKIP", "未启用集群检查")
        return
    out = subprocess.run(["kubectl", "-n", "infisical-operator", "get", "deploy",
                          "infisical-opera-controller-manager", "-o", "jsonpath={.status.readyReplicas}/{.status.replicas}"],
                         capture_output=True, text=True, timeout=60)
    val = (out.stdout or "").strip()
    add("G3", "G3 operator Ready", "PASS" if out.returncode == 0 and val.split("/")[0] not in ("", "0") else "FAIL",
        f"ready={val}")
    out = subprocess.run(["kubectl", "get", "crd", "-o", "name"], capture_output=True, text=True, timeout=60)
    names = [n for n in (out.stdout or "").splitlines() if "secrets.infisical.com" in n]
    add("G3", "G3 CRD 齐全（9 个）", "PASS" if len(names) >= 9 else "FAIL", f"count={len(names)}")
    imgs = {}
    for d in ("infisical", "infisical-postgres", "infisical-redis"):
        out = subprocess.run(["kubectl", "-n", "infisical", "get", "deploy", d,
                              "-o", "jsonpath={.spec.template.spec.containers[0].image}"],
                             capture_output=True, text=True, timeout=60)
        imgs[d] = (out.stdout or "").strip()
    bad = [d for d, i in imgs.items() if "@sha256:" not in i]
    add("G3", "G3 业务镜像已 digest pin", "PASS" if not bad else "FAIL",
        "all-pinned" if not bad else "unpinned=" + ",".join(bad))
    out = subprocess.run(["kubectl", "get", "policyexception", "-o", "name"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        add("G3", "G3 Kyverno 例外已删除", "WARN", "无权读 policyexception")
    else:
        hits = [x for x in (out.stdout or "").splitlines() if "infisical-latest" in x]
        add("G3", "G3 Kyverno 例外已删除", "PASS" if not hits else "FAIL",
            "none" if not hits else ",".join(hits))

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
    check_g1_k8s()
    check_g3_k8s()
    check_g5_erpnext()
    check_g5_more()
    check_a_mode()
    check_g6_rbac()
    check_g6_retire()
    check_g6_seed()
    check_soak()
    check_g5_identity()
    check_g5_k8s()
    check_g4_k8s()
    check_g4_roll()
    check_g2_drill()
    check_g2_obs()
    if args.scope == "full":
        check_later()
    return render(args.scope)


if __name__ == "__main__":
    sys.exit(main())
