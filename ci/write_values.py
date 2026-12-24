#!/usr/bin/env python3
"""A 模式唯一写入口：GitHub blob → Infisical（三类 diff + 删除保护 + 回读校验）。

环境变量：
  PROJECT_SLUG  目标 project（白名单）；all=blob 里全部段；__list__=只列 project
  BATCH         dotenv 内容（来自 environment secret INFISICAL_WRITE_BATCH）
  DRY_RUN       true/false
  ALLOW_DELETE  "" 或 CONFIRM（all 模式下任一 project 有删除都会整体拒绝）
  INFISICAL_AUTH_JWT + INFISICAL_OIDC_IDENTITY_ID  GitHub OIDC → Infisical（现用）
  CI_ID/CI_SECRET  旧 Universal Auth（过渡兼容）
  VERIFY_SECRET 可选 "namespace/name"，逗号分隔多个；写后校验 operator 版本注解变化
只打印 key 名与 sha256 前缀，不打印值。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:18080"
ALLOWED = {
    "platform-opencode-yingxin", "platform-opencode-team",
    "platform-opencode-xieyucheng", "platform-opencode-tunnel",
    "platform-opencode-boss-test", "platform-go-proxy", "platform-cognee",
    "platform-cognee-broker",
}
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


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
    """GitHub OIDC → Infisical token（INFISICAL_AUTH_JWT + INFISICAL_OIDC_IDENTITY_ID）。
    过渡期兼容旧 Universal Auth（CI_ID/CI_SECRET）。"""
    jwt = os.environ.get("INFISICAL_AUTH_JWT", "")
    iid = os.environ.get("INFISICAL_OIDC_IDENTITY_ID", "")
    if not iid and os.path.exists("/tmp/oidc-identity-id"):
        iid = open("/tmp/oidc-identity-id").read().strip()
    if jwt and iid:
        st, b = api("POST", "/api/v1/auth/oidc-auth/login", {"identityId": iid, "jwt": jwt})
        if st == 200:
            tok = b.get("accessToken") or b.get("token") or (b.get("data") or {}).get("token")
            if tok:
                print("::add-mask::" + tok)
                return tok
        fatal(f"OIDC 登录失败: {st} {str(b)[:200]}")
    cid, csec = os.environ.get("CI_ID", ""), os.environ.get("CI_SECRET", "")
    if not cid or not csec:
        fatal("缺少 Infisical 凭据（需 INFISICAL_AUTH_JWT + INFISICAL_OIDC_IDENTITY_ID）")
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


def unescape_value(v):
    """blob 里值单行存储：\\ -> \\、\\n -> 换行、\\r -> CR。format 见 escape_value。"""
    out, i = [], 0
    while i < len(v):
        c = v[i]
        if c == "\\" and i + 1 < len(v):
            n = v[i + 1]
            if n == "n":
                out.append("\n"); i += 2; continue
            if n == "r":
                out.append("\r"); i += 2; continue
            if n == "\\":
                out.append("\\"); i += 2; continue
        out.append(c); i += 1
    return "".join(out)


def escape_value(v):
    return v.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")


def parse_blob(text):
    """返回 (sections, bad)。sections: {slug: {KEY: value}}；[slug] 分段头。
    值用 escape_value/unescape_value 单行编码（支持多行值，如 PEM/JSON）。"""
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
        if not KEY_RE.match(k):
            bad.append(f"line {i}: bad key {k!r}")
            continue
        sections.setdefault(cur, {})[k] = unescape_value(v)
    return sections, bad


def validate(sections, require_all=False):
    """写前轻校验：分段齐套、白名单、非空、长度、控制字符。返回问题列表。"""
    bad = []
    if require_all:
        missing = sorted(ALLOWED - set(sections))
        if missing:
            bad.append("blob 缺少全部声明段: " + ",".join(f"[{s}]" for s in missing))
    for slug, kv in sections.items():
        if slug not in ALLOWED:
            bad.append(f"[{slug}] 不在白名单")
            continue
        for k, v in kv.items():
            if not v.strip():
                bad.append(f"[{slug}] {k}: 空值")
            if len(v) > 32768:
                bad.append(f"[{slug}] {k}: 值过长 {len(v)}")
            if any(ord(c) < 32 and c not in "\n\r\t" for c in v):
                bad.append(f"[{slug}] {k}: 含控制字符")
    return bad


def project(tok, slug):
    # GET /api/v1/projects：org 内全部 project（/api/v1/workspace 只返回已加入/默认的少数）
    st, w = api("GET", "/api/v1/projects", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st} {str(w)[:200]}")
    works = w.get("projects") or w.get("workspaces") or []
    for x in works:
        if x.get("slug") == slug:
            return x.get("id") or x.get("_id")
    fatal(f"project 不存在: {slug}; visible({len(works)})={sorted(str(x.get('slug')) for x in works)[:20]}")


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


def diff_one(tok, slug, batch):
    pid = project(tok, slug)
    cur = current(tok, pid)
    desired = {k: sha(v) for k, v in batch.items()}
    added = sorted(set(desired) - set(cur))
    removed = sorted(set(cur) - set(desired))
    changed = sorted(k for k in set(cur) & set(desired) if cur[k] != desired[k])
    return {"slug": slug, "pid": pid, "cur": cur, "desired": desired,
            "added": added, "removed": removed, "changed": changed}


def apply_one(tok, plan, batch):
    wrote = 0
    for k in plan["changed"]:
        st, b = api("PATCH", f"/api/v4/secrets/{k}",
                    {"projectId": plan["pid"], "environment": "prod", "secretPath": "/",
                     "secretValue": batch[k], "type": "shared"}, tok)
        if st not in (200, 201):
            fatal(f"[{plan['slug']}] 更新 {k} 失败: {st} {b}")
        wrote += 1
    for k in plan["added"]:
        st, b = api("POST", f"/api/v3/secrets/raw/{k}",
                    {"workspaceId": plan["pid"], "environment": "prod", "secretPath": "/",
                     "secretValue": batch[k], "type": "shared"}, tok)
        if st not in (200, 201):
            fatal(f"[{plan['slug']}] 新建 {k} 失败: {st} {b}")
        wrote += 1
    for k in plan["removed"]:
        st, b = api("DELETE", f"/api/v3/secrets/raw/{k}",
                    {"workspaceId": plan["pid"], "environment": "prod", "secretPath": "/"}, tok)
        if st not in (200, 204):
            fatal(f"[{plan['slug']}] 删除 {k} 失败: {st} {b}")
        wrote += 1
    return wrote


def main():
    slug = os.environ.get("PROJECT_SLUG", "all").strip()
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

    if slug in ("", "all"):
        targets = sorted(sections)
        if not targets:
            fatal("blob 为空（没有任何 [project] 分段）")
        problems = validate(sections, require_all=True)
    else:
        if slug not in ALLOWED:
            fatal(f"project_slug 不在白名单: {slug}")
        if slug not in sections:
            fatal(f"blob 缺少分段 [{slug}]（A 模式要求按 project 分段）")
        targets = [slug]
        problems = validate({slug: sections[slug]})
    if problems:
        fatal("blob 校验失败: " + "; ".join(problems[:10]))

    if not pf():
        fatal("API 未就绪")
    tok = login()
    idx = {s: sections[s] for s in targets}
    plans = []
    for s in targets:
        p = diff_one(tok, s, idx[s])
        plans.append(p)
        print(f"project={s} current={len(p['cur'])} desired={len(p['desired'])} "
              f"added={len(p['added'])} changed={len(p['changed'])} removed={len(p['removed'])}")
        for k in p["added"]:
            print(f"  + {k}")
        for k in p["changed"]:
            print(f"  ~ {k} old={p['cur'][k][:8]} new={p['desired'][k][:8]}")
        for k in p["removed"]:
            print(f"  - {k}")

    pend = [(p["slug"], k) for p in plans for k in p["removed"]]
    if dry:
        print(f"DRY_RUN: no writes; projects={len(targets)} pending_delete={len(pend)}")
        return 0
    if pend and allow_delete != "CONFIRM":
        fatal("存在待删除 key，但未提供 allow_delete=CONFIRM，拒绝执行: "
              + ", ".join(f"{s}/{k}" for s, k in pend))

    ver_before = {}
    for v in verified():
        ver_before[v] = k8s_ver(v)
    wrote = 0
    for p in plans:
        wrote += apply_one(tok, p, idx[p["slug"]])

    mismatch = []
    for p in plans:
        after = current(tok, p["pid"])
        mismatch += [f"{p['slug']}/{k}" for k in p["desired"] if after.get(k) != p["desired"][k]]
        mismatch += [f"{p['slug']}/{k}" for k in p["removed"] if k in after]
    print("readback:", "MATCH" if not mismatch else "MISMATCH " + ",".join(mismatch[:20]))
    if mismatch:
        return 1

    if wrote:
        for _ in range(24):
            cur_ver = {v: k8s_ver(v) for v in ver_before}
            done = [v for v in ver_before if cur_ver[v] and cur_ver[v] != ver_before[v]]
            if done:
                print(f"k8s 版本已变: {','.join(done)}")
                break
            time.sleep(2.5)
        else:
            left = [v for v in ver_before if cur_ver[v] == ver_before[v]]
            if left:
                fatal(f"k8s 版本未在 60s 内变化: {','.join(left)}")
            print("k8s 校验跳过（未指定 verify_secret）")
    else:
        print("no value change, skip k8s version check")
    print(f"WRITE_OK projects={len(targets)} wrote={wrote}")
    return 0


def verified():
    return [v.strip() for v in os.environ.get("VERIFY_SECRET", "").split(",")
            if v.strip() and v.strip() != "-"]


if __name__ == "__main__":
    sys.exit(main())
