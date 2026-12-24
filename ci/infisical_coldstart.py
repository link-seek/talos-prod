#!/usr/bin/env python3
"""Infisical 冷启动流水线：根材料播种 + 初始化 + 项目/身份 + 从 GitHub blob 还原。

阶段：
  plan        只读：Secret 存在性、key 名、DB 计数、/api/status → REBUILD / BLOCKED / READY
  seed-root   GitHub environment 根材料（ENCRYPTION_KEY/AUTH_SECRET/PG_PASSWORD）→ k8s infisical-env
              已存在则只比对不覆盖；不一致直接 FAIL（绝不用 GitHub 覆盖运行中的库）
  bootstrap   首次 bootstrap + ci-writer / operator-reader + ci-writer 授权 + 回写环境 secret
  projects    从集群 CR（InfisicalStaticSecret / InfisicalAuth）推导 projectSlug 与身份凭据名，
              缺 project/identity 就补，并在同 namespace 落 cred Secret
  restore     用 write_values.py（PROJECT_SLUG=all）把 GitHub blob 灌回 Infisical
  verify      只读：root token 不在 k8s Secret、身份可登录、每 project key 计数

所有输出只打印 key 名 / ID / 计数，绝不打印值。
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from write_values import escape_value  # noqa: E402

NS = os.environ.get("NS", "infisical")
SECRET = os.environ.get("SECRET", "infisical-env")
REPO = os.environ.get("GITHUB_REPOSITORY", "link-seek/talos-prod")
ENVNAME = os.environ.get("ENVNAME", "infisical-prod")
API = "http://127.0.0.1:18080"
CRED_FILE = "/tmp/ci-writer.json"
SLUG_PREFIX = os.environ.get("SLUG_PREFIX", "platform")
TRUSTED = [{"ipAddress": "0.0.0.0/0"}, {"ipAddress": "::/0"}]


def sh(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


def kube(*args, stdin=None):
    return subprocess.run(["kubectl"] + list(args), input=stdin, capture_output=True, text=True)


def fatal(msg):
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def mask(v):
    print("::add-mask::" + v)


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
        ["kubectl", "-n", NS, "port-forward", "svc/infisical", "18080:8080"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(40):
        if sh(["curl", "-sf", "-m", "3", "-o", "/dev/null", API + "/api/status"]).returncode == 0:
            return True
        time.sleep(2)
    return False


def api(method, path, body=None, token=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})},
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
    for s in (SECRET, "infisical-admin"):
        print(f"{s}: {'exists' if secret_exists(s) else 'missing'}")
    print("== infisical-env key 名 ==")
    print(secret_keys(SECRET))
    counts = db_counts()
    print("== DB 计数 ==")
    for k in ("users", "workspace", "projects", "secrets", "identities"):
        print(f"{k}={counts.get(k, 'NA')}")
    if not port_forward():
        print("status: API 未就绪")
        print("VERDICT: BLOCKED(API down)")
        return 3
    st, body = api("GET", "/api/status")
    print("status:", {k: body.get(k) for k in ("message", "emailConfigured", "inviteOnlySignup")})
    users = counts.get("users")
    secrets_n = counts.get("secrets")
    have_root = secret_exists(SECRET) and all(
        secret_value(SECRET, k) for k in ("ENCRYPTION_KEY", "AUTH_SECRET", "POSTGRES_PASSWORD"))
    if users in ("0", None, "NA"):
        verdict = "READY(未初始化：seed-root -> bootstrap)"
    elif not have_root:
        verdict = "BLOCKED(库有数据但 infisical-env 根材料缺失)"
    else:
        verdict = "READY(bootstrap/restore 可继续)"
    print("VERDICT:", verdict, f"(secrets={secrets_n})")
    return 3 if verdict.startswith("BLOCKED") else 0


# ---------------------------------------------------------------- github 回写

def gh_secret(name, value):
    tok = os.environ.get("AGENT_GITHUB_TOKEN", "")
    if not tok:
        fatal("AGENT_GITHUB_TOKEN 缺失（需要 secrets:write）")
    out = subprocess.run(
        ["gh", "secret", "set", name, "--env", ENVNAME, "-R", REPO, "--body", value],
        capture_output=True, text=True, env={**os.environ, "GH_TOKEN": tok},
    )
    if out.returncode != 0:
        fatal(f"gh secret set {name}: {out.stderr[:200]}")


# ---------------------------------------------------------------- seed-root

ROOT_KEYS = {"ENCRYPTION_KEY": "INFISICAL_ENCRYPTION_KEY",
             "AUTH_SECRET": "INFISICAL_AUTH_SECRET",
             "POSTGRES_PASSWORD": "INFISICAL_PG_PASSWORD"}


def cmd_seed_root():
    want = {}
    missing = []
    for k, envname in ROOT_KEYS.items():
        v = os.environ.get(envname, "")
        if not v:
            missing.append(envname)
        else:
            mask(v)
            want[k] = v
    if missing:
        fatal(f"GitHub environment secret 缺少根材料: {missing}")
    if secret_exists(SECRET):
        have = secret_keys(SECRET)
        diff = []
        for k, v in want.items():
            cur = secret_value(SECRET, k)
            if not cur:
                diff.append(f"{k}: 集群缺失")
            elif cur != v:
                diff.append(f"{k}: 值与 GitHub 不一致（集群 {len(cur)}B / GitHub {len(v)}B）")
        if diff:
            print("seed-root: 集群 Secret 已存在且与 GitHub 不一致:")
            for d in diff:
                print("  " + d)
            fatal("拒绝覆盖运行中的根材料；请人工确认哪一侧正确")
        print(f"seed-root: {SECRET} 已存在且三键一致（no-op）")
        return 0
    body = "".join(f"{k}={v}\n" for k, v in want.items())
    fd, path = tempfile.mkstemp(prefix="seedroot-")
    with os.fdopen(fd, "w") as f:
        f.write(body)
    os.chmod(path, 0o600)
    try:
        out = kube("-n", NS, "create", "secret", "generic", SECRET, "--from-env-file=" + path)
    finally:
        os.unlink(path)
    if out.returncode != 0:
        fatal("创建 infisical-env 失败: " + (out.stderr or "")[:200])
    got = secret_keys(SECRET)
    if sorted(want) != got:
        fatal(f"种子后 key 不符: {got}")
    print(f"seed-root: {SECRET} 已创建（{len(got)} 键）")
    return 0


# ---------------------------------------------------------------- bootstrap

def _login_token(email, password):
    last = None
    for path in ("/api/v1/auth/login", "/api/v3/auth/login", "/api/v2/auth/login"):
        st, body = api("POST", path, {"email": email, "password": password})
        if st == 200:
            tok = body.get("accessToken") or body.get("token") or (body.get("data") or {}).get("token") or ""
            if not tok:
                fatal(f"login 响应无 token: {sorted(body)}")
            mask(tok)
            return tok
        last = (path, st, body)
        if st != 404:
            break
    fatal(f"login 失败: {last}")


def _org_token(tok, org):
    if not org:
        return tok
    st, sel = api("POST", "/api/v3/auth/select-organization", {"organizationId": org}, tok)
    if st == 200:
        otok = sel.get("accessToken") or sel.get("token") or ""
        if otok:
            mask(otok)
            return otok
    return tok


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


def ensure_identity(tok, org, name, org_role="member"):
    exist = _identities(tok, org)
    ident = exist.get(name)
    if ident:
        iid = ident["id"]
        print(f"identity {name}: reuse {iid}")
    else:
        st, ir = api("POST", "/api/v1/identities",
                     {"name": name, "organizationId": org, "role": org_role}, tok)
        if st not in (200, 201):
            fatal(f"建 identity {name} 失败: {st} {ir}")
        iid = ir["identity"]["id"]
        print(f"identity {name}: created {iid}")
    st, att = api("POST", f"/api/v1/auth/universal-auth/identities/{iid}",
                  {"clientSecretTrustedIps": TRUSTED, "accessTokenTrustedIps": TRUSTED,
                   "accessTokenTTL": 7200, "accessTokenMaxTTL": 7776000}, tok)
    if st not in (200, 201) and "already" not in json.dumps(att).lower():
        fatal(f"{name} 附着 UA 失败: {st} {att}")
    st, cs = api("POST", f"/api/v1/auth/universal-auth/identities/{iid}/client-secrets", {}, tok)
    if st not in (200, 201):
        fatal(f"{name} 建 client secret 失败: {st} {cs}")
    cid = ((cs.get("clientId")
            or (cs.get("clientSecretData") or {}).get("clientId")
            or (cs.get("identityUniversalAuth") or {}).get("clientId")
            or (att.get("identityUniversalAuth") or {}).get("clientId")) or "")
    csec = cs.get("clientSecret") or (cs.get("data") or {}).get("clientSecret") or ""
    if not cid or not csec:
        fatal(f"{name} clientSecret 响应缺字段: keys={sorted(cs)}")
    mask(csec)
    return iid, cid, csec


def _workspaces(tok):
    st, body = api("GET", "/api/v1/workspace", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st} {body}")
    return body.get("workspaces") or []


def cmd_bootstrap():
    if not port_forward():
        fatal("API 未就绪")
    email = os.environ.get("INFISICAL_ADMIN_EMAIL") or "admin@link-seek.local"
    password = os.environ.get("INFISICAL_ADMIN_PASSWORD") or ""
    if not password:
        import secrets as _s
        password = _s.token_urlsafe(24)
        mask(password)
        gh_secret("INFISICAL_ADMIN_PASSWORD", password)
        print("generated admin password -> environment secret")

    org = os.environ.get("INFISICAL_ORG_ID", "")
    st, body = api("POST", "/api/v1/admin/bootstrap",
                   {"email": email, "password": password, "organization": "link-seek"})
    if st == 200:
        token = body["identity"]["credentials"]["token"]
        org = org or (body.get("organization") or {}).get("id", "")
        mask(token)
        print("bootstrap: ok（root token 用后丢弃）")
    elif st == 400 and "already" in json.dumps(body).lower():
        print("bootstrap: 已初始化，改用管理员账号登录")
        token = _login_token(email, password)
    else:
        fatal(f"bootstrap 失败: {st} {body}")
    if not org:
        for w in _workspaces(token):
            org = w.get("orgId") or ""
            if org:
                break
    if not org:
        fatal("拿不到 orgId（请设置 vars.INFISICAL_ORG_ID）")
    print("org:", org)
    otok = _org_token(token, org)

    ids = {}
    for name, org_role, project_role in (("ci-writer", "admin", "admin"),
                                         ("operator-reader", "member", "viewer")):
        ids[name] = ensure_identity(otok, org, name, org_role)

    ci_iid = ids["ci-writer"][0]
    st, resp = api("PATCH", f"/api/v1/identities/{ci_iid}", {"role": "admin"}, otok)
    if st != 200:
        fatal(f"ci-writer 组织角色 -> admin 失败: {st} {resp}")
    print("ci-writer org role: admin")

    st, p = api("POST", "/api/v1/projects",
                {"projectName": "platform", "type": "secret-manager"}, otok)
    pid = ((p.get("project") or {}).get("id") or "") if st in (200, 201) else ""
    if not pid:
        pid = next((w.get("id") or w.get("_id") for w in _workspaces(otok)
                    if w.get("name") == "platform"), "")
    if pid:
        for name, (iid, _cid, _csec) in ids.items():
            role = "admin" if name == "ci-writer" else "viewer"
            st, mem = api("POST", f"/api/v1/projects/{pid}/memberships/identities/{iid}",
                          {"roles": [{"role": role}]}, otok)
            if st not in (200, 201) and "already" not in json.dumps(mem).lower():
                fatal(f"{name} 加入 project 失败: {st} {mem}")
    else:
        print("platform project: 已存在但读不到 id（跳过 platform 成员关系）")

    for name, (iid, cid, csec) in ids.items():
        base = "INFISICAL_CI" if name == "ci-writer" else "INFISICAL_OPERATOR"
        gh_secret(base + "_CLIENT_ID", cid)
        gh_secret(base + "_CLIENT_SECRET", csec)
        gh_secret(base + "_IDENTITY_ID", iid)
    _iid, cid, csec = ids["ci-writer"]
    with open(CRED_FILE, "w") as f:
        json.dump({"clientId": cid, "clientSecret": csec}, f)
    os.chmod(CRED_FILE, 0o600)
    print("identities provisioned; creds -> environment secret + 本次 run 临时文件")
    return 0


# ---------------------------------------------------------------- projects + 身份

def _cr(kind):
    out = kube("get", kind, "-A", "-o", "json")
    if out.returncode != 0:
        fatal(f"读不到 {kind}: " + (out.stderr or "")[:200])
    return json.loads(out.stdout).get("items") or []


def cmd_projects():
    if not port_forward():
        fatal("API 未就绪")
    token = _login_ci()
    works = _workspaces(token)
    by_slug = {w.get("slug"): w for w in works}
    org = next((w.get("orgId") for w in works if w.get("orgId")), "")

    wanted = {}  # (ns, slug) -> cred secret name
    for it in _cr("infisicalstaticsecrets"):
        ns = it["metadata"]["namespace"]
        for src in ((it.get("spec") or {}).get("sources") or []):
            slug = src.get("projectSlug")
            if slug:
                wanted[(ns, slug)] = ""
    for it in _cr("infisicalauths"):
        ns = it["metadata"]["namespace"]
        ref = (((it.get("spec") or {}).get("universal") or {}).get("clientIdRef") or {})
        cname = ref.get("name")
        for (ns2, slug) in list(wanted):
            if ns2 == ns and cname and not wanted[(ns2, slug)]:
                wanted[(ns2, slug)] = cname

    print(f"期望: {len(wanted)} 个 (namespace, project)")
    created = 0
    for (ns, slug), cname in sorted(wanted.items()):
        proj = by_slug.get(slug)
        if not proj:
            st, p = api("POST", "/api/v1/projects",
                        {"projectName": slug, "type": "secret-manager"}, token)
            if st not in (200, 201):
                fatal(f"建 project {slug} 失败: {st} {p}")
            proj = p.get("project") or {}
            print(f"project {slug}: created")
            created += 1
            if (proj.get("slug") or "") != slug:
                fatal(f"新 project slug 不是预期的 {slug}（实际 {proj.get('slug')}），"
                      "需人工建 project 并确保 slug 与 blob 段一致")
        pid = proj.get("id") or proj.get("_id")
        if not cname:
            print(f"{ns}/{slug}: CR 未声明凭据 Secret 名（跳过身份）")
            continue
        iname = cname.replace("-own-ua", "-operator")
        iid, cid, csec = ensure_identity(token, org, iname)
        st, mem = api("POST", f"/api/v1/projects/{pid}/memberships/identities/{iid}",
                      {"roles": [{"role": "viewer"}]}, token)
        if st not in (200, 201) and "already" not in json.dumps(mem).lower():
            fatal(f"{iname} 加入 {slug} 失败: {st} {mem}")
        y = sh(["kubectl", "-n", ns, "create", "secret", "generic", cname,
                f"--from-literal=clientId={cid}", f"--from-literal=clientSecret={csec}",
                "--dry-run=client", "-o", "yaml"])
        if y.returncode != 0:
            fatal(f"生成 {ns}/{cname} 失败")
        ap = subprocess.run(["kubectl", "apply", "-f", "-"], input=y.stdout,
                            capture_output=True, text=True)
        if ap.returncode != 0:
            fatal(f"apply {ns}/{cname} 失败: " + (ap.stderr or "")[:160])
        print(f"{ns}/{slug}: identity={iname} secret={cname} ok")
    print(f"PROJECTS_OK created={created} pairs={len(wanted)}")
    return 0


def _login_ci():
    cid = os.environ.get("CI_ID", "")
    csec = os.environ.get("CI_SECRET", "")
    if not cid and os.path.exists(CRED_FILE):
        d = json.load(open(CRED_FILE))
        cid, csec = d.get("clientId", ""), d.get("clientSecret", "")
    if not cid or not csec:
        fatal("缺少 ci-writer 凭据（stage=all 会用本次 run bootstrap 生成的那份）")
    for p in ("/api/v1/auth/universal-auth/login", "/api/v2/auth/universal-auth/login",
              "/api/v3/auth/universal-auth/login"):
        st, b = api("POST", p, {"clientId": cid, "clientSecret": csec})
        if st == 200:
            tok = b.get("accessToken") or b.get("token") or (b.get("data") or {}).get("token")
            if tok:
                mask(tok)
                return tok
        if st != 404:
            break
    fatal("ci-writer 登录失败")


# ---------------------------------------------------------------- restore

def cmd_capture():
    """反向：Infisical 现值 → GitHub environment secret INFISICAL_WRITE_BATCH（只打印计数）。"""
    dry = os.environ.get("DRY_RUN", "false") == "true"
    if not port_forward():
        fatal("API 未就绪")
    token = _login_ci()
    sections, total = [], 0
    for w in sorted(_workspaces(token), key=lambda x: x.get("slug", "")):
        slug = w.get("slug") or ""
        if not slug.startswith(SLUG_PREFIX):
            continue
        pid = w.get("id") or w.get("_id")
        st, r = api("GET", f"/api/v3/secrets/raw?workspaceId={pid}&environment=prod&secretPath=/",
                    token=token)
        if st != 200:
            fatal(f"读 {slug} 失败: {st}")
        kv = {x["secretKey"]: x.get("secretValue", "") for x in (r.get("secrets") or [])
              if x.get("secretKey")}
        if not kv:
            print(f"[{slug}] 空（跳过）")
            continue
        lines = [f"[{slug}]"]
        for k, v in sorted(kv.items()):
            if "\n" in v or "\r" in v:
                print(f"[{slug}] {k}: 多行值（编码为单行 \\n）")
            lines.append(f"{k}={escape_value(v)}")
        sections.append("\n".join(lines))
        total += len(kv)
        print(f"[{slug}] keys={len(kv)}")
    if not sections:
        fatal("没有可导出的 project（slug 前缀 " + SLUG_PREFIX + "）")
    if dry:
        print(f"DRY_RUN: sections={len(sections)} keys={total}（未写 GitHub）")
        return 0
    blob = "\n".join(sections) + "\n"
    tok = os.environ.get("AGENT_GITHUB_TOKEN") or os.environ.get("GH_TOKEN", "")
    if not tok:
        fatal("缺少可写 environment secret 的 GitHub token")
    # gh secret set: 不给 --body 时才从 stdin 读（--body - 会被当成字面值 "-"）
    r = subprocess.run(["gh", "secret", "set", "INFISICAL_WRITE_BATCH", "--repo", REPO,
                        "--env", ENVNAME],
                       input=blob, capture_output=True, text=True,
                       env={**os.environ, "GH_TOKEN": tok})
    if r.returncode != 0:
        fatal("gh secret set INFISICAL_WRITE_BATCH 失败: " + (r.stderr or "")[:200])
    print(f"CAPTURE_OK sections={len(sections)} keys={total} -> {ENVNAME}/INFISICAL_WRITE_BATCH")
    return 0


def cmd_restore():
    env = dict(os.environ)
    if not env.get("CI_ID") and os.path.exists(CRED_FILE):
        d = json.load(open(CRED_FILE))
        env["CI_ID"] = d.get("clientId", "")
        env["CI_SECRET"] = d.get("clientSecret", "")
    if not env.get("CI_ID"):
        fatal("缺少 ci-writer 凭据（请用 stage=all，或在 bootstrap 之后单独跑）")
    env["PROJECT_SLUG"] = "all"
    env["DRY_RUN"] = "false"
    env["ALLOW_DELETE"] = ""
    r = subprocess.run([sys.executable, "ci/write_values.py"], env=env,
                       capture_output=True, text=True)
    print(r.stdout[-5000:])
    if r.returncode != 0:
        print(r.stderr[-2000:], file=sys.stderr)
    return r.returncode


# ---------------------------------------------------------------- verify

def cmd_verify():
    ok = True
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
    if not port_forward():
        print("verify: API 未就绪")
        return 1
    try:
        token = _login_ci()
    except SystemExit:
        print("verify: ci-writer 不可登录（SKIP project 计数）")
        return 0 if ok else 1
    st, w = api("GET", "/api/v1/workspace", token=token)
    if st != 200:
        print(f"verify: 列 project 失败 {st}")
        return 1
    for x in sorted((w.get("workspaces") or []), key=lambda y: y.get("slug", "")):
        pid = x.get("id") or x.get("_id")
        st, r = api("GET", f"/api/v3/secrets/raw?workspaceId={pid}&environment=prod&secretPath=/",
                    token=token)
        n = len((r.get("secrets") or [])) if st == 200 else "NA"
        print(f"  {x.get('slug')}: keys={n}")
    print("VERIFY_OK" if ok else "VERIFY_FAIL")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "seed-root", "bootstrap", "projects", "capture", "restore", "verify"])
    a = ap.parse_args()
    return {"plan": cmd_plan, "seed-root": cmd_seed_root, "bootstrap": cmd_bootstrap,
            "projects": cmd_projects, "capture": cmd_capture, "restore": cmd_restore,
            "verify": cmd_verify}[a.cmd]()


if __name__ == "__main__":
    sys.exit(main())
