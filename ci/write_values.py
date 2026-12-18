#!/usr/bin/env python3
"""A 模式唯一写入口：GitHub blob → Infisical（三类 diff + 删除保护 + 回读校验）。

环境变量：
  PROJECT_SLUG  目标 project（白名单）
  BATCH         dotenv 内容（来自 environment secret INFISICAL_WRITE_BATCH）
  DRY_RUN       true/false
  ALLOW_DELETE  "" 或 CONFIRM
  CI_ID/CI_SECRET  ci-writer UA 凭据
  VERIFY_SECRET 可选 "namespace/name"，写后校验 operator 版本注解变化
只打印 key 名与 sha256 前缀，不打印值。
"""
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:18080"
ALLOWED = {
    "platform-hhti", "platform-opencode-yingxin", "platform-opencode-team",
    "platform-opencode-xieyucheng", "platform-opencode-tunnel",
    "platform-opencode-boss-test", "platform-go-proxy", "platform-cognee",
    "platform-cognee-broker",
}


def sh(a, stdin=None):
    return subprocess.run(a, input=stdin, capture_output=True, text=True)


def fatal(m):
    print("FAIL: " + m, file=sys.stderr)
    sys.exit(1)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def pf():
    subprocess.Popen(["kubectl", "-n", "infisical", "port-forward", "svc/infisical", "18080:8080"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        if sh(["curl", "-sf", "-m", "3", "-o", "/dev/null", API + "/api/status"]).returncode == 0:
            return True
        time.sleep(2)
    return False


def api(m, p, b=None, token=None):
    d = json.dumps(b).encode() if b is not None else None
    req = urllib.request.Request(API + p, data=d, method=m,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:  # noqa
        return 0, {"raw": str(e)[:200]}


def login():
    cid, csec = os.environ["CI_ID"], os.environ["CI_SECRET"]
    for p in ("/api/v1/auth/universal-auth/login", "/api/v2/auth/universal-auth/login",
              "/api/v3/auth/universal-auth/login"):
        st, b = api("POST", p, {"clientId": cid, "clientSecret": csec})
        if st == 200:
            tok = b.get("accessToken") or b.get("token") or (b.get("data") or {}).get("token")
            if tok:
                print("::add-mask::" + tok)
                return tok
        if st != 404:
            break
    fatal("ci-writer login 失败")


def parse_blob(text):
    """返回 (sections, bad)。sections: {slug: {KEY: value}}；[slug] 分段头。"""
    sections, bad, cur = {}, [], ""
    for i, line in enumerate(text.splitlines(), 1):
        line = line.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        st = line.strip()
        if st.startswith("[") and st.endswith("]"):
            cur = st[1:-1].strip()
            sections.setdefault(cur, {})
            continue
        if "=" not in line:
            bad.append(f"line {i}: missing '='")
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if not k or not k.replace("_", "").replace("-", "").isalnum():
            bad.append(f"line {i}: bad key {k!r}")
            continue
        sections.setdefault(cur, {})[k] = v
    return sections, bad


def project(tok, slug):
    st, w = api("GET", "/api/v1/workspace", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st}")
    for x in (w.get("workspaces") or []):
        if x.get("slug") == slug:
            return x.get("id") or x.get("_id")
    fatal(f"project 不存在: {slug}")


def current(tok, pid):
    st, r = api("GET", f"/api/v3/secrets/raw?workspaceId={pid}&environment=prod&secretPath=/", token=tok)
    if st != 200:
        fatal(f"读当前值失败: {st}")
    return {x["secretKey"]: sha(x.get("secretValue", "")) for x in (r.get("secrets") or []) if x.get("secretKey")}


def k8s_ver(verify):
    if not verify or verify == "-":
        return ""
    ns, name = verify.split("/", 1)
    out = sh(["kubectl", "-n", ns, "get", "secret", name,
              "-o", "jsonpath={.metadata.annotations.secrets\\.infisical\\.com/version}"])
    return (out.stdout or "").strip()


def main():
    slug = os.environ.get("PROJECT_SLUG", "")
    if slug != "__list__" and slug not in ALLOWED:
        fatal(f"project_slug 不在白名单: {slug}")
    dry = os.environ.get("DRY_RUN", "true") == "true"
    allow_delete = os.environ.get("ALLOW_DELETE", "")
    sections, bad = parse_blob(os.environ.get("BATCH", ""))
    if bad:
        fatal("blob 解析错误: " + "; ".join(bad))
    if slug == "__list__":
        if not pf():
            fatal("API 未就绪")
        tok = login()
        st, w = api("GET", "/api/v1/workspace", token=tok)
        if st != 200:
            fatal(f"列 project 失败: {st}")
        for x in sorted((w.get("workspaces") or []), key=lambda y: y.get("slug", "")):
            print(f"{x.get('slug')}  keys_project={x.get('name')}")
        return 0
    if slug not in sections:
        fatal(f"blob 缺少分段 [{slug}]（A 模式要求按 project 分段）")
    batch = sections[slug]
    desired = {k: sha(v) for k, v in batch.items()}
    print("blob keys:", sorted(batch))
    if not pf():
        fatal("API 未就绪")
    tok = login()
    pid = project(tok, slug)
    cur = current(tok, pid)
    added = sorted(set(desired) - set(cur))
    removed = sorted(set(cur) - set(desired))
    changed = sorted(k for k in set(cur) & set(desired) if cur[k] != desired[k])
    print(f"project={slug} current={len(cur)} desired={len(desired)}")
    print("added:", added)
    print("changed:", changed)
    print("removed:", removed)
    for k in added + changed + removed:
        print(f"  {k}: old={cur.get(k, '-')[:8]} new={desired.get(k, '-')[:8]}")
    if dry:
        print("DRY_RUN: no writes")
        return 0
    if removed and allow_delete != "CONFIRM":
        fatal("存在待删除 key，但未提供 allow_delete=CONFIRM，拒绝执行")
    ver_before = k8s_ver(os.environ.get("VERIFY_SECRET", ""))
    wrote = 0
    for k in changed:
        st, b = api("PATCH", f"/api/v4/secrets/{k}",
                    {"projectId": pid, "environment": "prod", "secretPath": "/",
                     "secretValue": batch[k], "type": "shared"}, tok)
        if st not in (200, 201):
            fatal(f"更新 {k} 失败: {st} {b}")
        wrote += 1
    for k in added:
        st, b = api("POST", f"/api/v3/secrets/raw/{k}",
                    {"workspaceId": pid, "environment": "prod", "secretPath": "/",
                     "secretValue": batch[k], "type": "shared"}, tok)
        if st not in (200, 201):
            fatal(f"新建 {k} 失败: {st} {b}")
        wrote += 1
    for k in removed:
        st, b = api("DELETE", f"/api/v3/secrets/raw/{k}",
                    {"workspaceId": pid, "environment": "prod", "secretPath": "/"}, tok)
        if st not in (200, 204):
            fatal(f"删除 {k} 失败: {st} {b}")
        wrote += 1
    after = current(tok, pid)
    mismatch = [k for k in desired if after.get(k) != desired[k]]
    for k in removed:
        if k in after:
            mismatch.append(k)
    print("readback:", "MATCH" if not mismatch else "MISMATCH " + ",".join(mismatch))
    if mismatch:
        return 1
    verify = os.environ.get("VERIFY_SECRET", "")
    if verify in ("", "-"):
        print("verify_secret skipped")
        verify = ""
    if verify and wrote:
        for _ in range(24):
            if k8s_ver(verify) and k8s_ver(verify) != ver_before:
                print(f"k8s {verify}: version changed -> sync ok")
                break
            time.sleep(2.5)
        else:
            fatal(f"k8s {verify} 版本未在 60s 内变化")
    elif verify:
        print(f"k8s {verify}: no value change, skip version check")
    print("WRITE_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
