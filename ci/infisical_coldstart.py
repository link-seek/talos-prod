#!/usr/bin/env python3
"""Infisical 冷启动流水线：根材料播种 + 初始化 + 项目/身份 + 从 GitHub blob 还原。

阶段：
  plan        只读：Secret 存在性、key 名、DB 计数、/api/status → REBUILD / BLOCKED / READY
  seed-root   GitHub environment 根材料（ENCRYPTION_KEY/AUTH_SECRET/PG_PASSWORD）→ k8s infisical-env
              已存在则只比对不覆盖；不一致直接 FAIL（绝不用 GitHub 覆盖运行中的库）
  bootstrap   首次 bootstrap + 建两个 GitHub OIDC 身份（org admin，bootstrap 例外）+ 写 GitHub variable
  projects    只补缺 project（ALLOWED 白名单）；reader 身份/权限/K8s Auth 由 link-seek/infisical Terraform 声明
  restore     用 write_values.py（PROJECT_SLUG=all）把 GitHub blob 灌回 Infisical（OIDC 认证）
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
from write_values import ALLOWED, escape_value  # noqa: E402

NS = os.environ.get("NS", "infisical")
SECRET = os.environ.get("SECRET", "infisical-env")
REPO = os.environ.get("GITHUB_REPOSITORY", "link-seek/talos-prod")
ENVNAME = os.environ.get("ENVNAME", "infisical-prod")
API = "http://127.0.0.1:18080"
CRED_FILE = "/tmp/ci-writer.json"
OIDC_ID_FILE = "/tmp/oidc-identity-id"
OIDC_DISCOVERY_URL = "https://token.actions.githubusercontent.com"
OIDC_AUDIENCE = "https://github.com/link-seek"
# GitHub OIDC 身份（immutable subject 格式，由 oidc-probe 实测；environment=infisical-prod 才可拿 token）
OIDC_IDENTITIES = [
    ("github-ci-infisical", "link-seek/infisical",
     "repo:link-seek@307812677/infisical@1509543216:environment:infisical-prod"),
    ("github-ci-talos-prod", "link-seek/talos-prod",
     "repo:link-seek@307812677/talos-prod@1476143439:environment:infisical-prod"),
]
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


def db_project_id(slug):
    """bootstrap 例外：admin token 不在项目内时，用只读 SQL 取 project id（projects 表）。"""
    if not slug or not all(c.isalnum() or c == "-" for c in slug):
        return ""
    script = (f"psql -U infisical -d infisical -tAc \"select id from projects where slug='{slug}' limit 1\" "
              "2>/dev/null\n")
    out = kube("-n", NS, "exec", "-i", "deploy/infisical-postgres", "--", "sh", "-s", stdin=script)
    return (out.stdout or "").strip().splitlines()[0].strip() if out.returncode == 0 and out.stdout.strip() else ""


def db_ensure_membership(pid, iid, org):
    """bootstrap 例外：admin token 不在项目内时 API 返回 403；用幂等 SQL 写 memberships + membership_roles。"""
    sqls = [
        ("INSERT INTO memberships (id, scope, \"actorIdentityId\", \"scopeOrgId\", \"scopeProjectId\", "
         "\"isActive\", \"createdAt\", \"updatedAt\") "
         f"SELECT gen_random_uuid(), 'project', '{iid}', '{org}', '{pid}', true, now(), now() "
         f"WHERE NOT EXISTS (SELECT 1 FROM memberships WHERE \"actorIdentityId\"='{iid}' "
         f"AND \"scopeProjectId\"='{pid}' AND scope='project');"),
        ("INSERT INTO membership_roles (id, role, \"isTemporary\", \"membershipId\", \"createdAt\", \"updatedAt\") "
         "SELECT gen_random_uuid(), 'admin', false, m.id, now(), now() FROM memberships m "
         f"WHERE m.\"actorIdentityId\"='{iid}' AND m.\"scopeProjectId\"='{pid}' AND m.scope='project' "
         "AND NOT EXISTS (SELECT 1 FROM membership_roles r WHERE r.\"membershipId\"=m.id AND r.role='admin');"),
    ]
    for sql in sqls:
        script = "psql -U infisical -d infisical -v ON_ERROR_STOP=1 -tA <<'SQL'\n" + sql + "\nSQL\n"
        out = kube("-n", NS, "exec", "-i", "deploy/infisical-postgres", "--", "sh", "-s", stdin=script)
        if out.returncode != 0:
            return False, ((out.stdout or "") + (out.stderr or ""))[:160]
    return True, ""


def ensure_memberships(tok, org, ids, slugs):
    """确保给定 identity ids 是 slugs 对应项目的 admin 成员。
    （org role=admin 的 machine identity 不会自动出现在 /workspace 列表里；列表按 membership 过滤，
      admin token 自己不在这些 project 内时 API 403，退回幂等 SQL 写 memberships。）"""
    works = {w.get("slug"): w for w in _workspaces(tok)}
    added = 0
    issues = []
    for slug in slugs:
        w = works.get(slug)
        pid = (w or {}).get("id") or (w or {}).get("_id")
        if not pid:
            pid = db_project_id(slug)
        if not pid:
            issues.append(f"{slug}:no-pid")
            continue
        for iid in ids:
            st, mem = api("POST", f"/api/v2/workspace/{pid}/identity-memberships/{iid}",
                          {"projectId": pid, "identityId": iid,
                           "roles": [{"role": "admin"}]}, tok)
            if st in (200, 201) or "already" in json.dumps(mem).lower():
                added += 1
                continue
            ok, err = db_ensure_membership(pid, iid, org)
            if ok:
                added += 1
                print(f"membership {slug}/{iid}: api={st} -> sql fallback ok")
            else:
                issues.append(f"{slug}:{st}/{err}")
    if issues:
        print("membership issues: " + " | ".join(issues[:5]))
    return added


def gh_variable(name, value, repo):
    tok = os.environ.get("AGENT_GITHUB_TOKEN", "")
    if not tok:
        fatal("AGENT_GITHUB_TOKEN 缺失（需要 variables:write）")
    out = subprocess.run(
        ["gh", "variable", "set", name, "--repo", repo, "--env", ENVNAME, "--body", value],
        capture_output=True, text=True, env={**os.environ, "GH_TOKEN": tok},
    )
    if out.returncode != 0:
        fatal(f"gh variable set {name} --repo {repo}: {(out.stderr or '')[:200]}")


def ensure_oidc_identity(tok, org, name, subject):
    """确保 GitHub OIDC CI 身份存在且 OIDC Auth 绑定到给定 subject（org admin）。"""
    ident = _identities(tok, org).get(name)
    if ident:
        iid = ident["id"]
        print(f"identity {name}: reuse {iid}")
    else:
        st, ir = api("POST", "/api/v1/identities",
                     {"name": name, "organizationId": org, "role": "admin"}, tok)
        if st not in (200, 201):
            fatal(f"建 identity {name} 失败: {st} {ir}")
        iid = ir["identity"]["id"]
        print(f"identity {name}: created {iid}")
    st, resp = api("PATCH", f"/api/v1/identities/{iid}", {"role": "admin"}, tok)
    if st != 200:
        fatal(f"{name} 组织角色 -> admin 失败: {st} {resp}")
    body = {
        "identityId": iid,
        "oidcDiscoveryUrl": OIDC_DISCOVERY_URL,
        "boundIssuer": OIDC_DISCOVERY_URL,
        "boundAudiences": OIDC_AUDIENCE,
        "boundSubject": subject,
        "boundClaims": {},
        "claimMetadataMapping": {},
        "accessTokenTTL": 3600,
        "accessTokenMaxTTL": 86400,
        "accessTokenNumUsesLimit": 0,
    }
    # 未绑定 OIDC 时 GET 返回 400 "does not have OIDC Auth attached"（不是 404）
    st, cur = api("GET", f"/api/v1/auth/oidc-auth/identities/{iid}", token=tok)
    if st == 200:
        st, resp = api("PATCH", f"/api/v1/auth/oidc-auth/identities/{iid}", body, tok)
    else:
        st, resp = api("POST", f"/api/v1/auth/oidc-auth/identities/{iid}", body, tok)
        if st not in (200, 201) and "already" in json.dumps(resp).lower():
            st, resp = api("PATCH", f"/api/v1/auth/oidc-auth/identities/{iid}", body, tok)
    if st not in (200, 201):
        fatal(f"{name} 绑定 OIDC Auth 失败: {st} {resp}")
    print(f"identity {name}: OIDC auth bound subject={subject}")
    return iid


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
    """org 内全部 project（GET /api/v1/projects）。
    /api/v1/workspace 只返回 identity 自己加入的少数项目；用 /api/v1/projects 才能看到未 join 的 8 个。"""
    st, body = api("GET", "/api/v1/projects", token=tok)
    if st != 200:
        fatal(f"列 project 失败: {st} {str(body)[:200]}")
    out = []
    for p in (body.get("projects") or []):
        out.append({"id": p.get("id") or p.get("_id"), "slug": p.get("slug"),
                    "orgId": p.get("orgId") or os.environ.get("INFISICAL_ORG_ID", ""),
                    "name": p.get("name") or ""})
    return out


def cmd_bootstrap():
    """初始化 Infisical：admin + ci-writer（其他身份/权限由 link-seek/infisical Terraform 声明）。"""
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

    # GitHub OIDC CI 身份（bootstrap 例外：用管理员 token 建；之后所有 CI 用 OIDC 换短 token）
    ids = {}
    for name, repo, subject in OIDC_IDENTITIES:
        iid = ensure_oidc_identity(otok, org, name, subject)
        ids[name] = iid
        gh_variable("INFISICAL_OIDC_IDENTITY_ID", iid, repo)
        print(f"gh variable INFISICAL_OIDC_IDENTITY_ID -> {repo} (env {ENVNAME})")
    # 两个 CI 身份都必须是每个 ALLOWED project 的 admin 成员（否则 /api/v1/workspace 看不到项目）
    n = ensure_memberships(otok, org, sorted(ids.values()), sorted(ALLOWED))
    print(f"project memberships ensured: {n} (projects={len(ALLOWED)})")
    # 删除遗留的 Universal Auth ci-writer（OIDC 已接管；幂等）
    legacy = _identities(otok, org).get("ci-writer")
    if legacy:
        st, resp = api("DELETE", f"/api/v1/identities/{legacy['id']}", token=otok)
        print(f"legacy ci-writer delete: {st}")
        if st not in (200, 204):
            fatal(f"删除 legacy ci-writer 失败: {st} {resp}")
    print("bootstrap done: OIDC identities ready（reader 身份在 link-seek/infisical Terraform）")
    return 0


# ---------------------------------------------------------------- projects

def cmd_projects():
    """只补缺 project；reader 身份 / 权限 / 认证方式由 link-seek/infisical Terraform 声明。"""
    if not port_forward():
        fatal("API 未就绪")
    token = _login_ci()
    works = {w.get("slug"): w for w in _workspaces(token)}
    missing = sorted(ALLOWED - set(works))
    if not missing:
        print(f"projects: 全部存在（{len(ALLOWED)}）")
        return 0
    for slug in missing:
        st, p = api("POST", "/api/v1/projects",
                    {"projectName": slug, "type": "secret-manager"}, token)
        if st not in (200, 201):
            fatal(f"建 project {slug} 失败: {st} {p}")
        proj = p.get("project") or {}
        got = proj.get("slug") or ""
        if got != slug:
            fatal(f"新 project slug 不是预期的 {slug}（实际 {got}）；需人工建 project 并确保 slug 与 blob 段一致")
        print(f"project {slug}: created")
    # OIDC CI 身份补 project admin 成员（org admin 不会自动出现在 /workspace 列表）
    org = os.environ.get("INFISICAL_ORG_ID", "")
    if not org:
        for w in _workspaces(token):
            org = w.get("orgId") or ""
            if org:
                break
    if org:
        ident = _identities(token, org)
        ids = [ident[name]["id"] for name, _, _ in OIDC_IDENTITIES if name in ident]
        if ids:
            n = ensure_memberships(token, org, ids, sorted(ALLOWED))
            print(f"memberships ensured: {n} (identities={len(ids)}, projects={len(ALLOWED)})")
    print(f"PROJECTS_OK created={len(missing)}")
    return 0


def _login_ci():
    """GitHub OIDC → Infisical access token。JWT 由 workflow 每步现取（INFISICAL_AUTH_JWT）。
    identityId 来自 environment variable（同一次 run 里 bootstrap 刚建的话读 OIDC_ID_FILE）。"""
    jwt = os.environ.get("INFISICAL_AUTH_JWT", "")
    iid = os.environ.get("INFISICAL_OIDC_IDENTITY_ID", "")
    if not iid and os.path.exists(OIDC_ID_FILE):
        iid = open(OIDC_ID_FILE).read().strip()
    if not jwt:
        fatal("缺少 INFISICAL_AUTH_JWT（workflow 需 permissions: id-token: write 并现取 OIDC token）")
    if not iid:
        fatal("缺少 INFISICAL_OIDC_IDENTITY_ID（GitHub environment variable 未写；先跑 bootstrap）")
    st, b = api("POST", "/api/v1/auth/oidc-auth/login", {"identityId": iid, "jwt": jwt})
    if st == 200:
        tok = b.get("accessToken") or b.get("token") or (b.get("data") or {}).get("token")
        if tok:
            mask(tok)
            return tok
    fatal(f"OIDC 登录失败: {st} {str(b)[:200]}")


# ---------------------------------------------------------------- restore

def cmd_capture():
    """反向：Infisical 现值 → GitHub environment secret INFISICAL_WRITE_BATCH（只打印计数）。"""
    dry = os.environ.get("DRY_RUN", "false") == "true"
    if not port_forward():
        fatal("API 未就绪")
    token = _login_ci()
    works = {w.get("slug"): w for w in _workspaces(token) if w.get("slug")}
    sections, total = [], 0
    # 与写入口同一份白名单：ALLOWED 每个 slug 都出一段（0 key 也出空段），保证 blob 是完整声明
    for slug in sorted(ALLOWED):
        w = works.get(slug)
        if not w:
            fatal(f"ALLOWED 里的 project 不存在于 Infisical: {slug}（先建 project 或更正白名单）")
        pid = w.get("id") or w.get("_id")
        st, r = api("GET", f"/api/v3/secrets/raw?workspaceId={pid}&environment=prod&secretPath=/",
                    token=token)
        if st != 200:
            fatal(f"读 {slug} 失败: {st}")
        kv = {x["secretKey"]: x.get("secretValue", "") for x in (r.get("secrets") or [])
              if x.get("secretKey")}
        lines = [f"[{slug}]"]
        for k, v in sorted(kv.items()):
            if "\n" in v or "\r" in v:
                print(f"[{slug}] {k}: 多行值（编码为单行 \\n）")
            lines.append(f"{k}={escape_value(v)}")
        sections.append("\n".join(lines))
        total += len(kv)
        print(f"[{slug}] keys={len(kv)}")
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
    if not env.get("INFISICAL_OIDC_IDENTITY_ID") and os.path.exists(OIDC_ID_FILE):
        env["INFISICAL_OIDC_IDENTITY_ID"] = open(OIDC_ID_FILE).read().strip()
    if not env.get("INFISICAL_AUTH_JWT") or not env.get("INFISICAL_OIDC_IDENTITY_ID"):
        fatal("缺少 OIDC 凭据（workflow 现取 INFISICAL_AUTH_JWT；identityId 来自 variable 或 bootstrap）")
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
            if s["metadata"]["name"] == "infisical-token-reviewer":
                continue  # 故意存在的 SA token（Infisical 调 TokenReview 用），不是 root token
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
        print("verify: ci-writer 不可登录 -> FAIL")
        return 1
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
