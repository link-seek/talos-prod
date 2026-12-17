#!/usr/bin/env python3
"""G4 改值验收：用 ci-writer 改 ACCEPTANCE_PROBE，测 Secret 同步与 Pod 滚动时间。"""
import json
import os
import subprocess
import sys
import time

API = "http://127.0.0.1:18080"
NS = "opencode-boss-test"
KEY = "ACCEPTANCE_PROBE"
SLUG = "platform-opencode-boss-test"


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
    import urllib.error
    import urllib.request
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(API + p, data=d, method=m,
                               headers={"Content-Type": "application/json",
                                        **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(r, timeout=30) as x:
            return x.status, json.loads(x.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:  # noqa
        return 0, {"raw": str(e)[:200]}


def login():
    cid = os.environ.get("CI_ID", "")
    csec = os.environ.get("CI_SECRET", "")
    if not cid or not csec:
        fatal("CI 凭据缺失")
    for p in ("/api/v1/auth/universal-auth/login", "/api/v2/auth/universal-auth/login",
              "/api/v3/auth/universal-auth/login"):
        st, b = api("POST", p, {"clientId": cid, "clientSecret": csec})
        if st == 200:
            tok = b.get("accessToken") or b.get("token") or (b.get("data") or {}).get("token")
            if not tok:
                fatal("login 无 token")
            print("::add-mask::" + tok)
            return tok
        if st != 404:
            break
    fatal("ci-writer login 失败")


def project_id(tok):
    st, b = api("GET", "/api/v1/workspace", token=tok)
    if st != 200:
        fatal(f"列 project 失败 {st}")
    for w in b.get("workspaces") or []:
        if w.get("slug") == SLUG:
            return w.get("id") or w.get("_id")
    fatal("project 不存在")


def secret_value():
    out = sh(["kubectl", "-n", NS, "get", "secret", "opencode-boss-test-infisical",
              "-o", "jsonpath={.data.ACCEPTANCE_PROBE}"])
    if out.returncode != 0 or not out.stdout.strip():
        return ""
    import base64
    return base64.b64decode(out.stdout.strip()).decode()


def pod_uid():
    out = sh(["kubectl", "-n", NS, "get", "pod", "-l", "app=opencode-boss-test",
              "-o", "jsonpath={.items[0].metadata.uid}"])
    return (out.stdout or "").strip()


def main():
    value = os.environ.get("PROBE_VALUE", "v2")
    if not port_forward():
        fatal("API 未就绪")
    tok = login()
    pid = project_id(tok)
    uid0 = pod_uid()
    print("pod-uid-before:", uid0)
    t0 = time.time()
    st, body = api("PATCH", f"/api/v4/secrets/{KEY}",
                   {"projectId": pid, "environment": "prod", "secretPath": "/",
                    "secretValue": value, "type": "shared"}, tok)
    if st not in (200, 201):
        fatal(f"PATCH 失败: {st} {body}")
    t1 = None
    for _ in range(24):
        if secret_value() == value:
            t1 = time.time()
            break
        time.sleep(2.5)
    if t1 is None:
        fatal("Secret 未在 60s 内更新")
    sync_s = t1 - t0
    uid1 = ""
    t2 = None
    for _ in range(36):
        uid1 = pod_uid()
        if uid1 and uid1 != uid0:
            t2 = time.time()
            break
        time.sleep(2.5)
    if t2 is None:
        fatal("Pod 未在 90s 内滚动")
    roll_s = t2 - t1
    print(f"SYNC={sync_s:.1f}s ROLL={roll_s:.1f}s TOTAL={t2 - t0:.1f}s")
    print("pod-uid-after:", uid1)
    if sync_s > 60:
        fatal(f"同步超 60s: {sync_s:.1f}s")
    print("CANARY_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
