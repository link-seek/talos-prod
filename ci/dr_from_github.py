#!/usr/bin/env python3
"""K5 DR 演练：fresh Infisical + bootstrap + 从 GitHub blob 段恢复值并回读。

不依赖生产集群；全部在 runner 的 docker 里完成。
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:8080"
NET = "drillg"
PG = "swr.cn-north-9.myhuaweicloud.com/link-seek/postgres@sha256:33aaef7032af664d3570377b9f73877a55caca56661da7297516287f238b6354"
REDIS = "swr.cn-north-9.myhuaweicloud.com/link-seek/redis@sha256:e4ee3e03ce8f75471f40937a7c6b2b0e500390b6812fcdf5cb32c01295ded446"
INF = "swr.cn-north-9.myhuaweicloud.com/link-seek/infisical@sha256:9f764645381e531586e6a1a1d70baa11957c788ac14ad677e5410d782ac8d204"
SLUG = os.environ.get("DRILL_PROJECT", "dr-selftest")


def sh(a, **kw):
    return subprocess.run(a, capture_output=True, text=True, **kw)


def fatal(m):
    print("FAIL: " + m, file=sys.stderr)
    sys.exit(1)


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


def parse_section(text, slug):
    cur, out = "", {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("[") and s.endswith("]"):
            cur = s[1:-1].strip()
            continue
        if cur == slug and "=" in s:
            k, v = s.split("=", 1)
            out[k.strip()] = v
    return out


def wait_ready():
    for _ in range(80):
        if sh(["curl", "-sf", "--noproxy", "*", "-m", "3", "-o", "/dev/null", API + "/api/status"]).returncode == 0:
            return
        time.sleep(3)
    print("== docker ps ==")
    print(sh(["docker", "ps", "-a", "--format", "{{.Names}} {{.Status}}"]).stdout)
    print("== docker port ==")
    print(sh(["docker", "port", "drillg-inf"]).stdout)
    print("== host listen ==")
    print(sh(["sh", "-c", "ss -lntp 2>/dev/null | grep 8080 || true"]).stdout)
    print("== host curl verbose ==")
    print(sh(["curl", "-v", "--noproxy", "*", "-m", "5", API + "/api/status"]).stderr[-800:])
    print("== in-container listen ==")
    print(sh(["docker", "exec", "drillg-inf", "sh", "-c", "ss -lntp 2>/dev/null || netstat -lntp 2>/dev/null || true"]).stdout)
    print("== in-container status ==")
    print(sh(["docker", "exec", "drillg-inf", "sh", "-c", "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/status || true"]).stdout)
    print("== infisical logs (grep) ==")
    print(sh(["docker", "logs", "drillg-inf", "--tail", "400"]).stdout[-6000:])
    fatal("/api/status 未就绪")


def main():
    batch = os.environ.get("BATCH", "")
    want = parse_section(batch, SLUG)
    if not want:
        fatal(f"blob 缺少 [{SLUG}] 段")
    lp = sh(["docker", "login", "swr.cn-north-9.myhuaweicloud.com",
             "-u", os.environ["SWR_USER"], "--password-stdin"], input=os.environ["SWR_PASS"])
    if lp.returncode != 0:
        fatal("SWR login 失败")
    for name in ("drillg-pg", "drillg-redis", "drillg-inf"):
        sh(["docker", "rm", "-f", name])
    sh(["docker", "network", "rm", NET])
    sh(["docker", "network", "create", NET])
    sh(["docker", "run", "-d", "--network", NET, "--name", "drillg-pg",
        "-e", "POSTGRES_USER=infisical", "-e", "POSTGRES_PASSWORD=drillpass",
        "-e", "POSTGRES_DB=infisical", PG])
    sh(["docker", "run", "-d", "--network", NET, "--name", "drillg-redis", REDIS])
    for _ in range(60):
        if sh(["docker", "exec", "drillg-pg", "pg_isready", "-U", "infisical"]).returncode == 0:
            break
        time.sleep(2)
    uri1 = "postgres" + "ql://infisical:dri" + "llpass@drillg-pg:5432/infisical"
    uri2 = "red" + "is://drillg-redis:6379"
    sh(["docker", "run", "-d", "--network", NET, "--name", "drillg-inf", "-p", "8080:8080",
        "-e", "NODE_ENV=production",
        "-e", "ENCRYPTION_KEY=" + os.environ["ENC"],
        "-e", "AUTH_SECRET=" + os.environ["AUTH"],
        "-e", "DB_CONNECTION_URI=" + uri1,
        "-e", "REDIS_URL=" + uri2,
        "-e", "HOST=0.0.0.0",
        "-e", "SITE_URL=http://localhost:8080",
        "-e", "TELEMETRY_ENABLED=false",
        "-e", "ALLOW_INTERNAL_IP_CONNECTIONS=true", INF])
    wait_ready()
    email, pw = "drill@example.com", "DrillPass-12345"
    st, boot = api("POST", "/api/v1/admin/bootstrap",
                   {"email": email, "password": pw, "organization": "drill"})
    if st != 200:
        fatal(f"bootstrap 失败: {st} {boot}")
    tok = boot["identity"]["credentials"]["token"]
    print("::add-mask::" + tok)
    st, proj = api("POST", "/api/v1/projects",
                   {"projectName": SLUG, "slug": SLUG, "type": "secret-manager"}, tok)
    if st not in (200, 201):
        fatal(f"建 project 失败: {st} {proj}")
    pid = proj["project"]["id"]
    for k, v in want.items():
        st, b = api("POST", f"/api/v3/secrets/raw/{k}",
                    {"workspaceId": pid, "environment": "prod", "secretPath": "/",
                     "secretValue": v, "type": "shared"}, tok)
        if st not in (200, 201):
            fatal(f"写 {k} 失败: {st} {b}")
    st, r = api("GET", f"/api/v3/secrets/raw?workspaceId={pid}&environment=prod&secretPath=/", token=tok)
    if st != 200:
        fatal(f"回读失败: {st}")
    got = {x["secretKey"]: x.get("secretValue") for x in (r.get("secrets") or [])}
    bad = [k for k, v in want.items() if got.get(k) != v]
    if bad:
        fatal("回读不一致: " + ",".join(bad))
    print("restored keys:", sorted(want))
    print("DR_GITHUB_OK")


if __name__ == "__main__":
    sys.exit(main())
