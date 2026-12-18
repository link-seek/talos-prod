#!/usr/bin/env python3
"""为单个应用创建独立 machine identity（per-app），并落 <ns>-own-ua Secret。"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

NS = os.environ["APP_NS"]
SLUG = os.environ["PROJECT_SLUG"]
API = "http://127.0.0.1:18080"
TRUSTED = [{"ipAddress": "0.0.0.0/0"}, {"ipAddress": "::/0"}]


def sh(a, stdin=None):
    return subprocess.run(a, input=stdin, capture_output=True, text=True)


def fatal(m):
    print("FAIL: " + m, file=sys.stderr)
    sys.exit(1)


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


def main():
    if not pf():
        fatal("API 未就绪")
    tok = login()
    st, w = api("GET", "/api/v1/workspace", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st} {w}")
    works = w.get("workspaces") or []
    org = next((x.get("orgId") for x in works if x.get("orgId")), "")
    proj = next((x for x in works if x.get("slug") == SLUG), None)
    if not proj or not org:
        fatal("project/org 不存在")
    pid = proj.get("id") or proj.get("_id")
    secret = os.environ.get("UA_SECRET") or f"{NS}-own-ua"
    name = secret.replace("-own-ua", "-operator")
    st, lst = api("GET", f"/api/v1/identities?orgId={org}", token=tok)
    ident = None
    if st == 200:
        for i in (lst.get("identities") or []):
            x = i.get("identity") or {}
            if x.get("name") == name:
                ident = x
    if ident:
        iid = ident["id"]
        print("identity reuse:", iid)
    else:
        st, ir = api("POST", "/api/v1/identities", {"name": name, "organizationId": org, "role": "member"}, tok)
        if st not in (200, 201):
            fatal(f"建 identity 失败: {st} {ir}")
        iid = ir["identity"]["id"]
        print("identity created:", iid)
    st, att = api("POST", f"/api/v1/auth/universal-auth/identities/{iid}",
                  {"clientSecretTrustedIps": TRUSTED, "accessTokenTrustedIps": TRUSTED,
                   "accessTokenTTL": 7200, "accessTokenMaxTTL": 7776000}, tok)
    if st not in (200, 201) and "already" not in json.dumps(att).lower():
        fatal(f"附着 UA 失败: {st} {att}")
    st, cs = api("POST", f"/api/v1/auth/universal-auth/identities/{iid}/client-secrets", {}, tok)
    if st not in (200, 201):
        fatal(f"建 client secret 失败: {st} {cs}")
    cid = cs.get("clientId") or (cs.get("clientSecretData") or {}).get("clientId") or (att.get("identityUniversalAuth") or {}).get("clientId")
    csec = cs.get("clientSecret") or (cs.get("data") or {}).get("clientSecret")
    if not cid or not csec:
        fatal("凭据解析失败")
    print("::add-mask::" + csec)
    st, mem = api("POST", f"/api/v1/projects/{pid}/memberships/identities/{iid}",
                  {"roles": [{"role": "viewer"}]}, tok)
    if st not in (200, 201) and "already" not in json.dumps(mem).lower():
        fatal(f"加入 project 失败: {st} {mem}")
    secret = os.environ.get("UA_SECRET") or f"{NS}-own-ua"
    y = sh(["kubectl", "-n", NS, "create", "secret", "generic", secret,
            f"--from-literal=clientId={cid}", f"--from-literal=clientSecret={csec}",
            "--dry-run=client", "-o", "yaml"])
    if y.returncode != 0:
        fatal("生成 secret 失败")
    ap = subprocess.run(["kubectl", "apply", "-f", "-"], input=y.stdout, capture_output=True, text=True)
    if ap.returncode != 0:
        fatal("apply secret 失败: " + ap.stderr[:150])
    print(f"secret {NS}/{secret}: applied")
    print("IDENTITY_OK", iid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
