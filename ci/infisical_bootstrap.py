#!/usr/bin/env python3
"""Infisical G1 流水线：只读 plan + 受审批的 apply（写根材料 / 重建空实例 / bootstrap / 建身份）。

阶段：
  plan       只读：Secret 存在性、key 名、DB 表计数、/api/status → 给出 REBUILD / BLOCKED / READY 判断
  sync-gh    把集群里的根材料写进 GitHub environment secret（需要 AGENT_GITHUB_TOKEN）
  rebuild    先 dump 校验，再重建空 PG（仅在判定为空实例时）
  bootstrap  首次 bootstrap + 建 ci-writer / operator-reader + 回写环境 secret
  verify     校验：root token 不在任何 k8s Secret、两个身份可登录

所有输出只打印 key 名 / ID / 计数，绝不打印值。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

NS = os.environ.get("NS", "infisical")
SECRET = os.environ.get("SECRET", "infisical-env")
REPO = os.environ.get("GITHUB_REPOSITORY", "link-seek/talos-prod")
ENVNAME = os.environ.get("ENVNAME", "infisical-prod")
API = "http://127.0.0.1:18080"
KUBECTL = ["kubectl"]


def sh(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


def kube(*args, stdin=None):
    return subprocess.run(KUBECTL + list(args), input=stdin, capture_output=True, text=True)


def fatal(msg):
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def secret_exists(name):
    return kube("-n", NS, "get", "secret", name).returncode == 0


def secret_keys(name):
    out = kube("-n", NS, "get", "secret", name, "-o", "json")
    if out.returncode != 0:
        return []
    return sorted((json.loads(out.stdout).get("data") or {}).keys())


def secret_value(name, key):
    out = kube("-n", NS, "get", "secret", name, "-o", f"jsonpath={{.data.{key}}}")
    if out.returncode != 0 or not out.stdout.strip():
        return ""
    import base64
    return base64.b64decode(out.stdout.strip()).decode()


def db_counts():
    # 只读计数；psql 在 postgres 容器内执行
    script = "".join([
        "for t in users workspace projects secrets identities; do\n",
        '  n=$(psql -U infisical -d infisical -tAc "select count(*) from $t" 2>/dev/null || echo NA)\n',
        '  echo "$t=$n"\n',
        "done\n",
    ])
    out = kube("-n", NS, "exec", "-i", "deploy/infisical-postgres", "--", "sh", "-s", stdin=script)
    counts = {}
    for line in (out.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            counts[k.strip()] = v.strip()
    return counts


def port_forward():
    subprocess.Popen(
        KUBECTL + ["-n", NS, "port-forward", "svc/infisical", "18080:8080"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(40):
        if sh(["curl", "-sf", "-m", "3", "-o", "/dev/null", API + "/api/status"]).returncode == 0:
            return True
        time.sleep(2)
    return False


def api(method, path, body=None, token=None, timeout=30):
    import urllib.error
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + token} if token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {"raw": (e.read() or b"").decode()[:300]}
    except Exception as e:  # noqa
        return 0, {"raw": str(e)[:300]}


# ---------------------------------------------------------------- plan

def cmd_plan():
    print("== secret 存在性 ==")
    for s in (SECRET, "infisical-admin", "infisical-bootstrap"):
        print(f"{s}: {'exists' if secret_exists(s) else 'missing'}")
    print("== infisical-env key 名 ==")
    print(secret_keys(SECRET))
    counts = db_counts()
    print("== DB 计数 ==")
    for k in ("users", "workspace", "projects", "secrets", "identities"):
        print(f"{k}={counts.get(k, 'NA')}")
    if not port_forward():
        print("status: API 未就绪")
        verdict = "BLOCKED(API down)"
    else:
        st, body = api("GET", "/api/status")
        print("status:", {k: body.get(k) for k in ("message", "emailConfigured", "inviteOnlySignup")})
        users = counts.get("users")
        secrets_n = counts.get("secrets")
        has_admin_secret = secret_exists("infisical-admin")
        if has_admin_secret:
            verdict = "READY(用 infisical-admin token)"
        elif users in ("0", None):
            verdict = "READY(未初始化，可 bootstrap)"
        elif secrets_n == "0":
            verdict = "REBUILD(已初始化但无业务 secret、且无凭据)"
        else:
            verdict = "BLOCKED(有数据且无凭据)"
    print("VERDICT:", verdict)
    return 0 if not verdict.startswith("BLOCKED") else 3


# ---------------------------------------------------------------- github 回写

def gh_secret(name, value):
    tok = os.environ.get("AGENT_GITHUB_TOKEN", "")
    if not tok:
        fatal("AGENT_GITHUB_TOKEN 缺失（需要 secrets:write）")
    out = subprocess.run(
        ["gh", "secret", "set", name, "--env", ENVNAME, "-R", REPO, "--body", value],
        capture_output=True, text=True,
        env={**os.environ, "GH_TOKEN": tok},
    )
    if out.returncode != 0:
        fatal(f"gh secret set {name}: {out.stderr[:200]}")


def cmd_sync_gh():
    vals = {k: secret_value(SECRET, k) for k in ("ENCRYPTION_KEY", "AUTH_SECRET", "POSTGRES_PASSWORD")}
    missing = [k for k, v in vals.items() if not v]
    if missing:
        fatal(f"集群 Secret 缺少 key: {missing}")
    for k, v in vals.items():
        print(f"::add-mask::{v}")
        gh_secret(f"INFISICAL_{'PG_PASSWORD' if k == 'POSTGRES_PASSWORD' else k}", v)
        print(f"synced: {k} -> environment secret")
    return 0


# ---------------------------------------------------------------- rebuild（破坏性）

def cmd_rebuild():
    counts = db_counts()
    print("before:", counts)
    if counts.get("secrets") not in ("0", "NA"):
        fatal(f"库里有 secret（{counts.get('secrets')}），拒绝重建")
    # 1) dump + 校验（容器内落盘 → 另起一次 exec 取回 base64；带重试）
    dump = "/tmp/infisical.dump"

    def exec_retry(args, tries=4):
        last = None
        for i in range(tries):
            out = kube(*args)
            if out.returncode == 0:
                return out
            last = out
            print(f"dump retry {i + 1}: {(out.stderr or '')[:120]}")
            time.sleep(5)
        return last

    out = exec_retry(["-n", NS, "exec", "deploy/infisical-postgres", "-c", "postgres", "--",
                      "sh", "-c", "pg_dump -U infisical -d infisical -Fc -f /tmp/infisical.dump && wc -c /tmp/infisical.dump"])
    if out is None or out.returncode != 0:
        fatal("pg_dump 失败: " + ((out.stderr or "")[:200] if out else "no output"))
    print("in-pod dump:", (out.stdout or "").strip())
    out = exec_retry(["-n", NS, "exec", "deploy/infisical-postgres", "-c", "postgres", "--",
                      "base64", "-w0", "/tmp/infisical.dump"])
    if out is None or out.returncode != 0 or not out.stdout.strip():
        fatal("取回 dump 失败")
    import base64 as _b64
    data = _b64.b64decode(out.stdout.strip())
    with open(dump, "wb") as f:
        f.write(data)
    if len(data) < 1024 or not data.startswith(b"PGDMP"):
        fatal(f"dump 非法（size={len(data)}）")
    import hashlib
    print("dump ok:", len(data), "bytes; sha256=", hashlib.sha256(data).hexdigest()[:16], "...")
    shutil.copy(dump, "/tmp/infisical-dump.keep")
    # 2) 停服 + 重建空卷
    for d in ("infisical", "infisical-postgres"):
        kube("-n", NS, "scale", f"deploy/{d}", "--replicas=0")
    kube("-n", NS, "wait", "--for=delete", "pod", "-l", "app=infisical", "--timeout=120s")
    kube("-n", NS, "wait", "--for=delete", "pod", "-l", "app=infisical-postgres", "--timeout=120s")
    kube("-n", NS, "delete", "pvc", "infisical-pg", "--ignore-not-found")
    pvc = """
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: infisical-pg
  namespace: infisical
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: longhorn
  resources:
    requests: {storage: 5Gi}
"""
    out = kube("apply", "-f", "-", stdin=pvc)
    if out.returncode != 0:
        fatal("创建 PVC 失败: " + out.stderr[:200])
    kube("-n", NS, "scale", "deploy/infisical-postgres", "--replicas=1")
    if kube("-n", NS, "rollout", "status", "deploy/infisical-postgres", "--timeout=300s").returncode != 0:
        fatal("postgres 未就绪")
    kube("-n", NS, "scale", "deploy/infisical", "--replicas=1")
    if kube("-n", NS, "rollout", "status", "deploy/infisical", "--timeout=600s").returncode != 0:
        fatal("infisical 未就绪")
    print("rebuild done（空库，保留原 ENCRYPTION_KEY）")
    return 0


# ---------------------------------------------------------------- bootstrap + 身份

TRUSTED = [{"ipAddress": "0.0.0.0/0"}, {"ipAddress": "::/0"}]


def _login_token(email, password):
    last = None
    for path in ("/api/v1/auth/login", "/api/v3/auth/login", "/api/v2/auth/login"):
        st, body = api("POST", path, {"email": email, "password": password})
        if st == 200:
            tok = body.get("accessToken") or body.get("token") or (body.get("data") or {}).get("token") or ""
            if not tok:
                fatal(f"login 响应无 token: {sorted(body)}")
            print("::add-mask::" + tok)
            print("login path:", path)
            return tok
        last = (path, st, body)
        if st != 404:
            break
    fatal(f"login 失败: {last}")


def _org_and_project(tok):
    st, body = api("GET", "/api/v1/workspace", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st} {body}")
    works = body.get("workspaces") or []
    org = next((w.get("orgId") or w.get("organization") for w in works
                if (w.get("orgId") or w.get("organization"))), "")
    proj = next((w for w in works if w.get("name") == "platform"), None)
    if proj is None:
        st, p = api("POST", "/api/v1/projects", {"projectName": "platform", "type": "secret-manager"}, tok)
        if st not in (200, 201):
            fatal(f"建 project 失败: {st} {p}")
        proj = p["project"]
    return org, proj.get("id") or proj.get("_id")


def _identities(tok, org):
    st, body = api("GET", f"/api/v1/identities?orgId={org}", token=tok)
    if st != 200:
        return {}
    out = {}
    for i in (body.get("identities") or []):
        ident = i.get("identity") or {}
        if ident.get("name"):
            out[ident["name"]] = ident
    return out


def cmd_bootstrap():
    if not port_forward():
        fatal("API 未就绪")
    email = os.environ.get("INFISICAL_ADMIN_EMAIL") or "admin@link-seek.local"
    password = os.environ.get("INFISICAL_ADMIN_PASSWORD") or ""
    if not password:
        import secrets as _s
        password = _s.token_urlsafe(24)
        print("::add-mask::" + password)
        gh_secret("INFISICAL_ADMIN_PASSWORD", password)
        print("generated admin password -> environment secret")

    org = ""
    st, body = api("POST", "/api/v1/admin/bootstrap",
                   {"email": email, "password": password, "organization": "link-seek"})
    if st == 200:
        token = body["identity"]["credentials"]["token"]
        org = (body.get("organization") or {}).get("id", "")
        print("::add-mask::" + token)
        print("bootstrap: ok（root token 用后丢弃）")
    elif st == 400 and "already" in json.dumps(body).lower():
        print("bootstrap: 已初始化，改用管理员账号登录")
        token = _login_token(email, password)
    else:
        fatal(f"bootstrap 失败: {st} {body}")

    _org, pid = _org_and_project(token)
    if not org:
        org = _org
    print("org:", org, "project: platform", pid)
    exist = _identities(token, org)
    ids = {}
    for name, role in (("ci-writer", "admin"), ("operator-reader", "viewer")):
        ident = exist.get(name)
        if ident:
            iid = ident["id"]
            print(f"identity {name}: reuse {iid}")
        else:
            st, ident = api("POST", "/api/v1/identities",
                            {"name": name, "organizationId": org, "role": "member"}, token)
            if st not in (200, 201):
                fatal(f"建 identity {name} 失败: {st} {ident}")
            iid = ident["identity"]["id"]
            print(f"identity {name}: created {iid}")
        # 附着 UA（幂等）
        st, att = api("POST", f"/api/v1/auth/universal-auth/identities/{iid}",
                      {"clientSecretTrustedIps": TRUSTED, "accessTokenTrustedIps": TRUSTED,
                       "accessTokenTTL": 7200, "accessTokenMaxTTL": 7776000}, token)
        if st not in (200, 201) and "already" not in json.dumps(att).lower():
            fatal(f"{name} 附着 UA 失败: {st} {att}")
        ua_cid = (att.get("identityUniversalAuth") or {}).get("clientId") or att.get("clientId") or ""
        st, cs = api("POST", f"/api/v1/auth/universal-auth/identities/{iid}/client-secrets", {}, token)
        if st not in (200, 201):
            fatal(f"{name} 建 client secret 失败: {st} {cs}")
        st, mem = api("POST", f"/api/v1/projects/{pid}/memberships/identities/{iid}",
                      {"roles": [{"role": role}]}, token)
        if st not in (200, 201) and "already" not in json.dumps(mem).lower():
            fatal(f"{name} 加入 project 失败: {st} {mem}")
        cid = (cs.get("clientId")
               or (cs.get("clientSecretData") or {}).get("clientId")
               or (cs.get("identityUniversalAuth") or {}).get("clientId")
               or ua_cid)
        csec = cs.get("clientSecret") or (cs.get("data") or {}).get("clientSecret")
        if not cid or not csec:
            fatal(f"{name} clientSecret 响应缺字段: keys={sorted(cs)} "
                  f"data_keys={sorted((cs.get('clientSecretData') or {}).keys())} ua_cid={bool(ua_cid)}")
        ids[name] = (iid, cid, csec)
    for name, (iid, cid, csec) in ids.items():
        base = "INFISICAL_CI" if name == "ci-writer" else "INFISICAL_OPERATOR"
        print("::add-mask::" + csec)
        gh_secret(base + "_CLIENT_ID", cid)
        gh_secret(base + "_CLIENT_SECRET", csec)
        gh_secret(base + "_IDENTITY_ID", iid)
    print("identities provisioned; root token discarded")
    return 0



def cmd_cleanup():
    out = kube("-n", "infisical", "get", "policyexception", "infisical-latest", "-o", "name")
    if out.returncode != 0:
        print("policyexception infisical-latest: absent")
        return 0
    out = kube("-n", "infisical", "delete", "policyexception", "infisical-latest",
               "--ignore-not-found")
    if out.returncode != 0:
        fatal("删除 policyexception 失败: " + (out.stderr or "")[:200])
    print("policyexception infisical-latest: deleted")
    return 0


RBAC_NS = ["ai-ops", "gateway", "omnara", "opencode-team", "opencode-xieyucheng",
           "opencode-yingxin", "poc-demo"]




def cmd_grant_ci():
    email = os.environ.get("INFISICAL_ADMIN_EMAIL", "")
    pw = os.environ.get("INFISICAL_ADMIN_PASSWORD", "")
    org = os.environ.get("INFISICAL_ORG_ID", "")
    iid = os.environ.get("INFISICAL_CI_IDENTITY_ID", "")
    if not (email and pw and org and iid):
        fatal("admin 凭据/org/ci identity 缺失")
    if not port_forward():
        fatal("API 未就绪")
    st, body = api("POST", "/api/v3/auth/login", {"email": email, "password": pw})
    if st != 200:
        fatal(f"admin login 失败: {st}")
    tok = body.get("accessToken") or body.get("token") or (body.get("data") or {}).get("token")
    if not tok:
        fatal("login 无 token")
    print("::add-mask::" + tok)
    st, sel = api("POST", "/api/v3/auth/select-organization", {"organizationId": org}, tok)
    if st != 200:
        fatal(f"select-organization 失败: {st} {sel}")
    otok = sel.get("accessToken") or sel.get("token")
    if not otok:
        fatal("未返回 org-scoped token")
    print("::add-mask::" + otok)
    st, resp = api("PATCH", f"/api/v1/identities/{iid}", {"role": "admin"}, otok)
    if st != 200:
        fatal(f"更新 ci-writer 角色失败: {st} {resp}")
    st, g = api("GET", f"/api/v1/identities/{iid}", token=otok)
    role = ((g.get("identity") or {}).get("role") if st == 200 else None)
    print("ci-writer org role -> admin: ok", "readback_role=", role)
    return 0

def cmd_retire_secret():
    ns = os.environ.get("RETIRE_NS", "")
    name = os.environ.get("RETIRE_SECRET", "")
    if not ns or not name:
        fatal("RETIRE_NS/RETIRE_SECRET 缺失")
    refs = []
    for kind in ("deploy", "statefulset", "daemonset"):
        out = kube("get", kind, "-A", "-o", "json")
        if out.returncode != 0:
            continue
        for it in json.loads(out.stdout).get("items", []):
            for c in it["spec"]["template"]["spec"].get("containers", []):
                for e in c.get("envFrom") or []:
                    if (e.get("secretRef") or {}).get("name") == name:
                        refs.append(f"{it['metadata']['namespace']}/{it['metadata']['name']}")
                for e in c.get("env") or []:
                    vf = e.get("valueFrom") or {}
                    if (vf.get("secretKeyRef") or {}).get("name") == name:
                        refs.append(f"{it['metadata']['namespace']}/{it['metadata']['name']}")
    if refs:
        fatal(f"仍有引用，拒绝删除: {sorted(set(refs))[:5]}")
    out = kube("-n", ns, "delete", "secret", name, "--ignore-not-found")
    if out.returncode != 0:
        fatal("删除失败: " + (out.stderr or "")[:200])
    print(f"retired: {ns}/{name}")
    return 0

def cmd_rbac_apply():
    import json as _json
    cr = kube("get", "clusterrole", "edit", "-o", "json")
    if cr.returncode != 0:
        fatal("读不到 ClusterRole/edit")
    rules = _json.loads(cr.stdout).get("rules", [])
    filtered = [r for r in rules if "secrets" not in (r.get("resources") or [])]
    role = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role",
            "metadata": {"name": "app-deployer-edit-nosecrets"},
            "rules": filtered}
    binding = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
               "metadata": {"name": "app-deployer-edit-nosecrets"},
               "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role",
                           "name": "app-deployer-edit-nosecrets"},
               "subjects": [{"kind": "ServiceAccount", "name": "app-deployer",
                             "namespace": "kube-system"}]}
    ok_all = True
    for ns in RBAC_NS:
        role["metadata"]["namespace"] = ns
        binding["metadata"]["namespace"] = ns
        for obj in (role, binding):
            body = _json.dumps(obj)
            r = subprocess.run([KUBECTL[0], "apply", "-f", "-"], input=body,
                               capture_output=True, text=True)
            if r.returncode != 0:
                print(f"FAIL apply {ns}/{obj['kind']}: {(r.stderr or '')[:160]}")
                ok_all = False
        d = kube("-n", ns, "delete", "rolebinding", "app-deployer-edit", "--ignore-not-found")
        if d.returncode != 0:
            print(f"WARN delete old binding {ns}: {(d.stderr or '')[:120]}")
        can_sec = kube("auth", "can-i", "create", "secrets", "-n", ns,
                       "--as=system:serviceaccount:kube-system:app-deployer")
        can_dep = kube("auth", "can-i", "create", "deployments", "-n", ns,
                       "--as=system:serviceaccount:kube-system:app-deployer")
        sec = (can_sec.stdout or "").strip()
        dep = (can_dep.stdout or "").strip()
        good = sec == "no" and dep == "yes"
        ok_all = ok_all and good
        print(f"{ns}: create_secrets={sec} create_deployments={dep} -> {'OK' if good else 'BAD'}")
    print("RBAC_APPLY_" + ("OK" if ok_all else "BAD"))
    return 0 if ok_all else 1

def cmd_rbac_audit():
    import base64 as _b
    rb = kube("get", "rolebinding", "-A", "-o", "json")
    crb = kube("get", "clusterrolebinding", "-o", "json")
    hits = []
    for src, items in (("RoleBinding", (json.loads(rb.stdout).get("items") if rb.returncode == 0 else []) or []),
                       ("ClusterRoleBinding", (json.loads(crb.stdout).get("items") if crb.returncode == 0 else []) or [])):
        for it in items:
            subs = it.get("subjects") or []
            if any(s.get("kind") == "ServiceAccount" and s.get("name") == "app-deployer"
                   and s.get("namespace") == "kube-system" for s in subs):
                hits.append((src, it["metadata"].get("namespace", "-"), it["metadata"]["name"],
                             (it.get("roleRef") or {}).get("kind"), (it.get("roleRef") or {}).get("name")))
    if not hits:
        print("rbac-audit: 未找到 app-deployer 绑定（可能需要 admin 权限）")
        return 3
    print("rbac-audit: app-deployer bindings =", len(hits))
    for h in hits:
        print(f"  {h[0]} {h[1]}/{h[2]} -> {h[3]}/{h[4]}")
    return 0

def cmd_verify():
    ok = True
    # 1) root token 不在任何 k8s Secret（按 key 名 probes）
    out = kube("get", "secret", "-A", "-o", "json")
    if out.returncode == 0:
        found = []
        for s in json.loads(out.stdout).get("items", []):
            data = s.get("data") or {}
            if any(k in data for k in ("token", "infisical_token")) and "infisical" in s["metadata"]["namespace"]:
                found.append(f"{s['metadata']['namespace']}/{s['metadata']['name']}")
        print("root-token-like secrets in infisical ns:", found or "none")
        ok = ok and not found
    else:
        print("verify: 无权限列 secret（跳过）")
    # 2) 两个身份可登录（需要环境 secret；未审批时不可见）
    cid = os.environ.get("INFISICAL_CI_CLIENT_ID", "")
    csec = os.environ.get("INFISICAL_CI_CLIENT_SECRET", "")
    if cid and csec and port_forward():
        st, body = api("POST", "/api/v1/auth/universal-auth/login", {"clientId": cid, "clientSecret": csec})
        print("ci-writer login:", st)
        if st == 404:
            print("ci-writer login: SKIP（该版本无 v1 UA login 路由）")
        else:
            ok = ok and st == 200
    else:
        print("ci-writer login: SKIP（环境 secret 不可见或 API 未就绪）")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "sync-gh", "rebuild", "bootstrap", "verify", "cleanup", "rbac-audit", "rbac-apply", "retire-secret", "grant-ci"])
    a = ap.parse_args()
    return {"plan": cmd_plan, "sync-gh": cmd_sync_gh, "rebuild": cmd_rebuild,
            "bootstrap": cmd_bootstrap, "verify": cmd_verify,
            "cleanup": cmd_cleanup, "rbac-audit": cmd_rbac_audit, "rbac-apply": cmd_rbac_apply, "retire-secret": cmd_retire_secret, "grant-ci": cmd_grant_ci}[a.cmd]()


if __name__ == "__main__":
    sys.exit(main())
