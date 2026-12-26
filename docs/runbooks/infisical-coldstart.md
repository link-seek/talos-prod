# Infisical 冷启动（集群重建 / 首次部署）

两条 Infisical 流水线之一：`infisical-coldstart`。另一条是日常写入口 `infisical-write-values`。

## 何时用

- 集群全毁后重建：Flux 拉起 Infisical/operator 后，库是空的、根材料 Secret 缺失
- 首次部署（新环境）
- 只想看现状：`stage=plan`（只读，不需要审批）

## 前提

| 位置 | 需要有什么 |
|---|---|
| GitHub environment `infisical-prod` | `INFISICAL_ENCRYPTION_KEY`、`INFISICAL_AUTH_SECRET`、`INFISICAL_PG_PASSWORD`（根材料，唯一副本）|
| 同上 | `INFISICAL_ADMIN_PASSWORD`（不存在时 bootstrap 会生成并回写）|
| 同上 | `INFISICAL_WRITE_BATCH`（值声明，用于 `restore`）|
| repo variable | `INFISICAL_ADMIN_EMAIL`、`INFISICAL_ORG_ID` |
| 仓库 secret | `TALOSCONFIG_B64`、`TS_OAUTH_CREDENTIALS`（入网用，`link-seek/tailnet@main`）、`BOOTSTRAP_GH_TOKEN || AGENT_GITHUB_TOKEN`（能写 environment secret）|
| 集群 | Flux 已同步 `infisical` ns（Infisical、postgres、redis 已创建；缺根材料时 Pod 会 CreateContainerConfigError，正常）|

## 一次跑完（推荐）

```
gh workflow run infisical-coldstart.yml -R link-seek/talos-prod \
  -f stage=all -f confirm=CONFIRM
```

审批 → 顺序执行：`seed-root → bootstrap → restore → verify`（已有 project 的实例；全新实例见下方顺序）。

## 分阶段

| stage | 做什么 | 审批 |
|---|---|---|
| `plan` | Secret 存在性、key 名、DB 计数、API 状态 → READY/BLOCKED | 否 |
| `seed-root` | GitHub 根材料 → k8s `infisical-env`；已存在且一致则 no-op，不一致直接 FAIL | 是 |
| `bootstrap` | `/api/v1/admin/bootstrap` + 建两个 **GitHub OIDC CI 身份**（`github-ci-infisical` / `github-ci-talos-prod`，org admin，绑各仓 `environment:infisical-prod` 的 sub）+ 写 GitHub variable `INFISICAL_OIDC_IDENTITY_ID`（并清理遗留 `ci-writer`） | 是 |
| `capture` | 反向：Infisical 现值 → environment secret `INFISICAL_WRITE_BATCH`（按 `write_values.ALLOWED` 每个 slug 出一段，0 key 也出空段；只打印计数；**不并入 `all`**） | 是 |
| `restore` | `write_values.py --PROJECT_SLUG=all`：blob 全段 → Infisical（永不删除） | 是 |
| `verify` | root token 不在 k8s Secret、OIDC CI 身份可登录、每 project key 计数 | 是 |

## 关键约束

- `seed-root` 永不覆盖已存在的根材料：两边不一致必须人工判断（用错 `ENCRYPTION_KEY` 会让全库不可解）
- `restore` 只 add/change，不 delete：若库里存在 blob 没有的 key，`restore` 会直接 FAIL（`allow_delete` 为空）；需要人工确认后用 `write-values` + `allow_delete=CONFIRM` 清理
- 同一 run 里 `bootstrap` 新建的 `identityId` 通过 `/tmp/oidc-identity-id` 传给 `restore`/`verify`（GitHub variable 在同一 run 内读不到新值）
- `capture` 只在“运行时是准的、blob 落后了”（首次灌存量、手工改过 Infisical）时用；单独跑，不要和 `restore` 串在 `all` 里

## 一次性动作（不再有 stage，用命令留痕）

已完成的历史阶段，如再遇到同类需求，直接按下面手动执行并在 issue 记录：

| 动作 | 命令 |
|---|---|
| 删 Kyverno 例外 | `kubectl -n infisical delete policyexception infisical-latest --ignore-not-found` |
| app-deployer 收 RBAC | 按 `docs/runbooks/infisical-g6-retire.md` 的 RoleBinding 定义处理 |
| 删除无引用旧 Secret | 先全量 grep Deployment 引用 → 无引用再 `kubectl -n <ns> delete secret <name>` |
| 重建空库 | **不再提供**：GitHub blob 是值真源；重建顺序见上（bootstrap 后先 `iac apply` 再 `restore`），不要 dump 回滚 |

## 声明完整性（写入口强制）

- `project_slug=all` 要求 `ALLOWED` 的每个 slug 在 blob 里都有 `[slug]` 段（空段也合法）——删掉整段不会静默丢掉项目，而是解析/校验阶段 FAIL
- blob 里出现 `ALLOWED` 之外的段（或该段 `removed` 非空且无 `allow_delete=CONFIRM`）→ 整体拒绝，不写任何 project
- key 名规则：`^[A-Za-z_][A-Za-z0-9_-]*$`（ASCII，字母/下划线开头）
- 改 `ALLOWED` 白名单时必须同步：capture 输出的段 = `ALLOWED`，blob 段 = `ALLOWED`

## 身份与认证

- **消费者身份**（8 个 reader）在 `link-seek/infisical` 的 Terraform 声明：project-scoped identity `infisical-reader-<key>` + **Kubernetes Auth**；该仓 `iac.yml` apply 后把 `identityId` 写进各 ns `infisical-identity-<key>` Secret，消费方 CR 的 `identityIdRef`/`serviceAccountRef` 引用它
- **CI 身份**（访问 Infisical API）：**GitHub OIDC**，无 long-lived clientSecret
  - `github-ci-talos-prod`：bound subject `repo:link-seek@307812677/talos-prod@1476143439:environment:infisical-prod`，本仓 `write-values` / `coldstart` 用
  - `github-ci-infisical`：bound subject `repo:link-seek@307812677/infisical@1509543216:environment:infisical-prod`，新仓 `iac.yml` 用
  - audience `https://github.com/link-seek`；`identityId` 存 GitHub environment variable `INFISICAL_OIDC_IDENTITY_ID`（非 secret）；workflow 加 `permissions: id-token: write`，每个调 Infisical 的 step 现取 GitHub OIDC JWT 放 `INFISICAL_AUTH_JWT`（分钟级过期）
- **bootstrap 例外**：`coldstart bootstrap` 用实例管理员 `INFISICAL_ADMIN_PASSWORD`（break-glass env secret）调 bootstrap API，创建/更新上面两个 OIDC 身份和 variable，并把两个身份加为 8 个 project 的 admin 成员（admin token 不在项目内时 API 403，退回幂等 SQL 写 `memberships`/`membership_roles`——仅此一步、仅 bootstrap）；跑完不再需要管理员凭据。全新实例唯一长期根就是这把管理员密码
- 本仓冷启动其余职责：根材料、admin bootstrap、值还原、只读校验、capture（project / 成员 / reader / K8s Auth 全在 link-seek/infisical Terraform）
- 全新实例冷启动顺序：`coldstart seed-root → bootstrap` → `link-seek/infisical` 跑 `iac apply`（创建 8 个 project + 成员 + reader + K8s Auth + identityId Secret）→ `coldstart restore → verify` → Flux 合 CR（或已合）；CI 认证走 OIDC，无 `INFISICAL_CI_*` / `ci-writer`
