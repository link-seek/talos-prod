#!/usr/bin/env python3
"""G5 迁移：把一个 ns 的既有 k8s Secret 值写入 Infisical 项目，并落 <ns>-ua。

- 值只在 runner 内存里；输出仅 key 名/计数。
- 写库用 ci-writer；project 创建与成员授权用 ci-writer + operator-reader（共享）。
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

NS = os.environ["APP_NS"]
SECRET = os.environ["SECRET_NAME"]
SLUG = os.environ["PROJECT_SLUG"]
API = "http://127.0.0.1:18080"


def sh(a, stdin=None):
    return subprocess.run(a, input=stdin, capture_output=True, text=True)


def fatal(m):
    print("FAIL: " + m, file=sys.stderr)
    sys.exit(1)


def port_forward():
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
    out = sh(["kubectl", "-n", NS, "get", "secret", SECRET, "-o", "json"])
    if out.returncode != 0:
        fatal("读不到源 Secret")
    data = json.loads(out.stdout).get("data") or {}
    keys = sorted(data.keys())
    print("source keys:", len(keys))
    vals = {k: base64.b64decode(data[k]).decode() for k in keys}

    if not port_forward():
        fatal("API 未就绪")
    tok = login()
    st, w = api("GET", "/api/v1/workspace", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st}")
    proj = next((x for x in (w.get("workspaces") or []) if x.get("slug") == SLUG), None)
    if proj is None:
        st, p = api("POST", "/api/v1/projects",
                    {"projectName": SLUG, "slug": SLUG, "type": "secret-manager"}, tok)
        if st not in (200, 201):
            fatal(f"建 project 失败: {st} {p}")
        proj = p.get("project") or p
    pid = proj.get("id") or proj.get("_id")
    print("project:", SLUG, pid)

    rid = os.environ.get("READER_ID", "")
    if rid:
        st, mem = api("POST", f"/api/v1/projects/{pid}/memberships/identities/{rid}",
                      {"roles": [{"role": "viewer"}]}, tok)
        if st not in (200, 201) and "already" not in json.dumps(mem).lower():
            fatal(f"授权 reader 失败: {st} {mem}")
        print("membership: operator-reader viewer")

    ok = 0
    for k, v in vals.items():
        st, body = api("PATCH", f"/api/v4/secrets/{k}",
                       {"projectId": pid, "environment": "prod", "secretPath": "/",
                        "secretValue": v, "type": "shared"}, tok)
        if st not in (200, 201):
            st2, b2 = api("POST", f"/api/v3/secrets/raw/{k}",
                          {"workspaceId": pid, "environment": "prod", "secretPath": "/",
                           "secretValue": v, "type": "shared"}, tok)
            if st2 not in (200, 201):
                fatal(f"写 {k} 失败: {st}/{st2} {b2}")
        ok += 1
    print(f"written: {ok}/{len(keys)} keys")

    st, rc = api("GET", f"/api/v3/secrets/raw?workspaceId={pid}&environment=prod&secretPath=/", token=tok)
    if st != 200:
        fatal(f"回读失败: {st}")
    got = sorted(x.get("secretKey") for x in (rc.get("secrets") or []) if x.get("secretKey"))
    missing = [k for k in keys if k not in got]
    if missing:
        fatal("回读缺 key: " + ",".join(missing))
    print("readback keys:", len(got), "(match)")

    ua = sh(["kubectl", "-n", NS, "create", "secret", "generic", f"{NS}-ua",
             f"--from-literal=clientId={os.environ['READER_CLIENT_ID']}",
             f"--from-literal=clientSecret={os.environ['READER_CLIENT_SECRET']}",
             "--dry-run=client", "-o", "yaml"])
    if ua.returncode != 0:
        fatal("生成 ua secret 失败")
    ap = subprocess.run(["kubectl", "apply", "-f", "-"], input=ua.stdout, capture_output=True, text=True)
    if ap.returncode != 0:
        fatal("apply ua secret 失败: " + ap.stderr[:200])
    print(f"secret {NS}/{NS}-ua: applied")
    print("MIGRATE_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
