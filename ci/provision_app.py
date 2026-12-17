#!/usr/bin/env python3
"""G4/G5：用 ci-writer 为一个应用建 project/identity，并落 <ns>-ua Secret；可选写探针值。

输入（env）：
  APP_NS        应用命名空间（如 opencode-boss-test）
  PROJECT_SLUG  Infisical project slug（如 platform-opencode-boss-test）
  ROLE          项目角色（viewer/admin，默认 viewer）
  WRITE_PROBE   true 时写 ACCEPTANCE_PROBE=v1
  CI_ID / CI_SECRET  ci-writer 的 UA 凭据（来自 environment secret）
只打印 ID / key 名，不打印任何 secret 值。
"""
import base64
import json
import os
import subprocess
import sys
import time

NS = os.environ.get("APP_NS", "opencode-boss-test")
SLUG = os.environ.get("PROJECT_SLUG", f"platform-{NS}")
ROLE = os.environ.get("ROLE", "viewer")
WRITE_PROBE = os.environ.get("WRITE_PROBE", "false") == "true"
API = "http://127.0.0.1:18080"
TRUSTED = [{"ipAddress": "0.0.0.0/0"}, {"ipAddress": "::/0"}]


def sh(args):
    return subprocess.run(args, capture_output=True, text=True)


def fatal(msg):
    print("FAIL: " + msg, file=sys.stderr)
    sys.exit(1)


def port_forward():
    subprocess.Popen(["kubectl", "-n", "infisical", "port-forward", "svc/infisical", "18080:8080"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        if sh(["curl", "-sf", "-m", "3", "-o", "/dev/null", API + "/api/status"]).returncode == 0:
            return True
        time.sleep(2)
    return False


def api(method, path, body=None, token=None, hdr=None):
    import urllib.error
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json",
               **({"Authorization": "Bearer " + token} if token else {})}
    headers.update(hdr or {})
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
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


def ci_login():
    cid, csec = os.environ.get("CI_ID", ""), os.environ.get("CI_SECRET", "")
    if not cid or not csec:
        fatal("CI_ID/CI_SECRET 缺失（environment secret 未注入）")
    last = None
    for path in ("/api/v1/auth/universal-auth/login",
                 "/api/v2/auth/universal-auth/login",
                 "/api/v3/auth/universal-auth/login"):
        st, body = api("POST", path, {"clientId": cid, "clientSecret": csec})
        if st == 200:
            tok = body.get("accessToken") or body.get("token") or (body.get("data") or {}).get("token") or ""
            if not tok:
                fatal(f"UA login 无 token: {sorted(body)}")
            print("::add-mask::" + tok)
            print("ci-writer login via", path)
            return tok
        last = (path, st, body)
        if st != 404:
            break
    fatal(f"ci-writer login 失败: {last}")


def admin_login():
    email = os.environ.get("ADMIN_EMAIL", "")
    pw = os.environ.get("ADMIN_PASSWORD", "")
    if not email or not pw:
        fatal("ADMIN_EMAIL/ADMIN_PASSWORD 缺失")
    last = None
    for path in ("/api/v3/auth/login", "/api/v1/auth/login", "/api/v2/auth/login"):
        st, body = api("POST", path, {"email": email, "password": pw})
        if st == 200:
            tok = body.get("accessToken") or body.get("token") or (body.get("data") or {}).get("token") or ""
            if not tok:
                fatal(f"admin login 无 token: {sorted(body)}")
            print("::add-mask::" + tok)
            print("admin login via", path)
            return tok
        last = (path, st, body)
        if st != 404:
            break
    fatal(f"admin login 失败: {last}")


def list_projects(tok):
    st, body = api("GET", "/api/v1/workspace", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st} {body}")
    return body.get("workspaces") or []


def main():
    if not port_forward():
        fatal("API 未就绪")
    tok = ci_login()
    adm = admin_login()
    works = list_projects(tok)
    proj = next((w for w in works if w.get("slug") == SLUG), None)
    org = next((w.get("orgId") for w in works if w.get("orgId")), "")
    if proj is None:
        st, p = api("POST", "/api/v1/projects",
                    {"projectName": SLUG, "slug": SLUG, "type": "secret-manager"}, tok)
        if st not in (200, 201):
            fatal(f"建 project 失败: {st} {p}")
        proj = p.get("project") or p
    pid = proj.get("id") or proj.get("_id")
    print("project:", SLUG, pid)
    print("org:", org or "<empty>")
    if works:
        print("workspace_keys:", sorted(works[0].keys()))
    if not org:
        for path in ("/api/v1/organization", "/api/v3/organization", "/api/v1/organization/overview"):
            st, body = api("GET", path, token=adm)
            print("org probe", path, st, sorted(body) if isinstance(body, dict) else type(body).__name__)
    OH = {"X-Org-Id": org}
    st, body = api("GET", f"/api/v1/identities?orgId={org}", token=adm, hdr=OH)
    exist = {}
    if st == 200:
        for i in (body.get("identities") or []):
            ident = i.get("identity") or {}
            if ident.get("name"):
                exist[ident["name"]] = ident
    name = f"{NS}-operator"
    if name in exist:
        iid = exist[name]["id"]
        print("identity: reuse", iid)
    else:
        st, ident = api("POST", "/api/v1/identities",
                        {"name": name, "organizationId": org, "role": "member"}, adm, OH)
        if st not in (200, 201):
            fatal(f"建 identity 失败: {st} {ident}")
        iid = ident["identity"]["id"]
        print("identity: created", iid)
    st, att = api("POST", f"/api/v1/auth/universal-auth/identities/{iid}",
                  {"clientSecretTrustedIps": TRUSTED, "accessTokenTrustedIps": TRUSTED,
                   "accessTokenTTL": 7200, "accessTokenMaxTTL": 7776000}, adm, OH)
    if st not in (200, 201) and "already" not in json.dumps(att).lower():
        fatal(f"附着 UA 失败: {st} {att}")
    st, cs = api("POST", f"/api/v1/auth/universal-auth/identities/{iid}/client-secrets", {}, adm, OH)
    if st not in (200, 201):
        fatal(f"建 client secret 失败: {st} {cs}")
    cid = (cs.get("clientId") or (cs.get("clientSecretData") or {}).get("clientId")
           or (att.get("identityUniversalAuth") or {}).get("clientId"))
    csec = cs.get("clientSecret") or (cs.get("data") or {}).get("clientSecret")
    if not cid or not csec:
        fatal("client 凭据解析失败")
    print("::add-mask::" + csec)
    st, mem = api("POST", f"/api/v1/projects/{pid}/memberships/identities/{iid}",
                  {"roles": [{"role": ROLE}]}, adm, OH)
    if st not in (200, 201) and "already" not in json.dumps(mem).lower():
        fatal(f"加入 project 失败: {st} {mem}")
    # 落 <ns>-ua
    out = sh(["kubectl", "-n", NS, "create", "secret", "generic", f"{NS}-ua",
              f"--from-literal=clientId={cid}", f"--from-literal=clientSecret={csec}",
              "--dry-run=client", "-o", "yaml"])
    if out.returncode != 0:
        fatal("生成 ua secret 失败")
    out2 = subprocess.run(["kubectl", "apply", "-f", "-"], input=out.stdout,
                          capture_output=True, text=True)
    if out2.returncode != 0:
        fatal("apply ua secret 失败: " + out2.stderr[:200])
    print(f"secret {NS}/{NS}-ua: applied")
    if WRITE_PROBE:
        st, body = api("POST", f"/api/v3/secrets/raw/ACCEPTANCE_PROBE",
                       {"workspaceId": pid, "environment": "prod", "secretPath": "/",
                        "secretValue": "v1", "type": "shared"}, tok)
        if st not in (200, 201):
            if st == 400 and "already" in json.dumps(body).lower():
                print("probe: already exists (skip)")
            else:
                fatal(f"写 probe 失败: {st} {body}")
        else:
            print("probe: ACCEPTANCE_PROBE=v1 written (prod)")
    print("PROVISION_OK ns=%s project=%s identity=%s" % (NS, SLUG, iid))
    return 0


if __name__ == "__main__":
    sys.exit(main())
