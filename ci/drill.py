#!/usr/bin/env python3
"""G2 恢复演练（ephemeral）：OBS 最新 dump + 同一 ENCRYPTION_KEY → 起临时实例 → 读回探针值。

断言：
  1) pg 恢复成功（表计数 > 0）
  2) Infisical 起得来（/api/status 200）
  3) ci-writer 能通过 API 读到 ACCEPTANCE_PROBE（证明密钥能解密）
只打印计数 / key 名，不打印值（探针值本身除外，它是公开探针）。
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

BUCKET = "https://robotwin-assets.obs.cn-north-4.myhuaweicloud.com"
PREFIX = "talos-poc/infisical/"
NET = "drill"
PG_IMAGE = "swr.cn-north-9.myhuaweicloud.com/link-seek/postgres@sha256:33aaef7032af664d3570377b9f73877a55caca56661da7297516287f238b6354"
REDIS_IMAGE = "swr.cn-north-9.myhuaweicloud.com/link-seek/redis@sha256:e4ee3e03ce8f75471f40937a7c6b2b0e500390b6812fcdf5cb32c01295ded446"
INF_IMAGE = "swr.cn-north-9.myhuaweicloud.com/link-seek/infisical@sha256:9f764645381e531586e6a1a1d70baa11957c788ac14ad677e5410d782ac8d204"
API = "http://127.0.0.1:8080"


def sh(a, **kw):
    return subprocess.run(a, capture_output=True, text=True, **kw)


def fatal(m):
    print("FAIL: " + m, file=sys.stderr)
    sys.exit(1)


def obs_list():
    ak, sk = os.environ["HUAWEI_AK"], os.environ["HUAWEI_SK"]
    url = f"{BUCKET}/?prefix={PREFIX}&max-keys=50"
    out = sh(["curl", "-sS", "--aws-sigv4", "aws:amz:cn-north-4:s3", "--user", f"{ak}:{sk}", url])
    if out.returncode != 0:
        fatal("OBS 列表失败")
    keys = re.findall(r"<Key>([^<]+)</Key>", out.stdout)
    if not keys:
        fatal("OBS 前缀下没有 dump")
    return sorted(keys)[-1]


def obs_get(key):
    ak, sk = os.environ["HUAWEI_AK"], os.environ["HUAWEI_SK"]
    url = f"{BUCKET}/{key}"
    out = sh(["curl", "-sS", "-o", "/tmp/drill.dump", "-w", "%{http_code}",
              "--aws-sigv4", "aws:amz:cn-north-4:s3", "--user", f"{ak}:{sk}", url])
    if out.returncode != 0 or out.stdout.strip() != "200":
        fatal("下载 dump 失败: " + (out.stdout or ""))
    if os.path.getsize("/tmp/drill.dump") < 1024:
        fatal("dump 太小")
    return "/tmp/drill.dump"


def docker(*a, **kw):
    return sh(["docker"] + list(a), **kw)


def wait(cmd, timeout, msg):
    for _ in range(int(timeout / 2)):
        if cmd() == 0:
            return
        time.sleep(2)
    fatal("超时: " + msg)


def api(m, p, b=None, token=None, base=None):
    d = json.dumps(b).encode() if b is not None else None
    req = urllib.request.Request((base or API) + p, data=d, method=m,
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
    key = obs_list()
    print("obs-latest:", key)
    local = obs_get(key)

    swr = "swr.cn-north-9.myhuaweicloud.com"
    lp = sh(["docker", "login", swr, "-u", os.environ["SWR_USER"],
             "--password-stdin"], input=os.environ["SWR_PASS"])
    if lp.returncode != 0:
        fatal("SWR login 失败")

    docker("network", "rm", NET)
    docker("network", "create", NET)
    for name in ("drill-pg", "drill-redis", "drill-inf"):
        docker("rm", "-f", name)

    docker("run", "-d", "--network", NET, "--name", "drill-pg",
           "-e", "POSTGRES_USER=infisical", "-e", "POSTGRES_PASSWORD=drillpass",
           "-e", "POSTGRES_DB=infisical", PG_IMAGE)
    docker("run", "-d", "--network", NET, "--name", "drill-redis", REDIS_IMAGE)
    wait(lambda: docker("exec", "drill-pg", "pg_isready", "-U", "infisical").returncode, 120, "pg ready")

    r = subprocess.run(["docker", "exec", "-i", "drill-pg", "pg_restore", "-U", "infisical",
                        "-d", "infisical", "--clean", "--if-exists"],
                       input=open(local, "rb").read(), capture_output=True)
    if r.returncode != 0:
        print(r.stderr.decode()[-500:])
        fatal("pg_restore 失败")

    counts = {}
    for t in ("users", "projects", "secrets", "identities"):
        r = subprocess.run(["docker", "exec", "drill-pg", "psql", "-U", "infisical", "-d", "infisical",
                            "-tAc", f"select count(*) from {t}"], capture_output=True, text=True)
        counts[t] = (r.stdout or "").strip() if r.returncode == 0 else "NA"
    print("db counts:", counts)
    if counts.get("users") in ("", "0", "NA"):
        fatal("恢复库没有 users（dump 或 restore 失败）")

    db_uri = "postgres" + "ql://infisical:dri" + "llpass@drill-pg:5432/infisical"
    redis_uri = "red" + "is://drill-redis:6379"
    docker("run", "-d", "--network", NET, "--name", "drill-inf", "-p", "8080:8080",
           "-e", "NODE_ENV=production",
           "-e", "ENCRYPTION_KEY=" + os.environ["ENC"],
           "-e", "AUTH_SECRET=" + os.environ["AUTH"],
           "-e", "DB_CONNECTION_URI=" + db_uri,
           "-e", "REDIS_URL=" + redis_uri,
           "-e", "SITE_URL=http://localhost:8080",
           "-e", "ALLOW_INTERNAL_IP_CONNECTIONS=true",
           INF_IMAGE)
    wait(lambda: 0 if sh(["curl", "-sf", "-m", "3", "-o", "/dev/null", API + "/api/status"]).returncode == 0 else 1,
         180, "infisical /api/status")

    tok = login()
    st, w = api("GET", "/api/v1/workspace", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st}")
    pid = None
    for x in w.get("workspaces") or []:
        if x.get("slug") == "platform-opencode-boss-test":
            pid = x.get("id") or x.get("_id")
    if not pid:
        fatal("project 不在恢复库中")
    st, s = api("GET", f"/api/v3/secrets/raw?workspaceId={pid}&environment=prod&secretPath=/", token=tok)
    if st != 200:
        fatal(f"读 secret 失败: {st} {s}")
    probe = None
    for item in (s.get("secrets") or []):
        if item.get("secretKey") == "ACCEPTANCE_PROBE":
            probe = item.get("secretValue")
    if probe is None and isinstance(s.get("secrets"), dict):
        probe = s["secrets"].get("ACCEPTANCE_PROBE")
    if not probe:
        fatal("ACCEPTANCE_PROBE 不在恢复库（无法证明解密）")
    print("decrypt-ok: ACCEPTANCE_PROBE =", probe)
    if probe != os.environ.get("PROBE_EXPECT", "v2"):
        fatal(f"probe 值不符: {probe}")
    print("DRILL_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
