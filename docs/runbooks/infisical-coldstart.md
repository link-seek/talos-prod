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
| 仓库 secret | `TALOSCONFIG_B64`、`TS_API_KEY`、`BOOTSTRAP_GH_TOKEN || AGENT_GITHUB_TOKEN`（能写 environment secret）|
| 集群 | Flux 已同步 `infisical` ns（Infisical、postgres、redis 已创建；缺根材料时 Pod 会 CreateContainerConfigError，正常）|

## 一次跑完（推荐）

```
gh workflow run infisical-coldstart.yml -R link-seek/talos-prod \
  -f stage=all -f confirm=CONFIRM
```

审批 → 顺序执行：`seed-root → bootstrap → projects → restore → verify`。

## 分阶段

| stage | 做什么 | 审批 |
|---|---|---|
| `plan` | Secret 存在性、key 名、DB 计数、API 状态 → READY/BLOCKED | 否 |
| `seed-root` | GitHub 根材料 → k8s `infisical-env`；已存在且一致则 no-op，不一致直接 FAIL | 是 |
| `bootstrap` | `/api/v1/admin/bootstrap` + `ci-writer`/`operator-reader` 身份 + ci-writer 组织 admin + 回写 `INFISICAL_CI_*`/`INFISICAL_OPERATOR_*` | 是 |
| `projects` | 读集群里 `InfisicalStaticSecret` / `InfisicalAuth` CR，按 `projectSlug` 补齐 project，补 per-app 身份并在同 namespace 落 `<ns>-own-ua` Secret | 是 |
| `capture` | 反向：Infisical 现值 → environment secret `INFISICAL_WRITE_BATCH`（slug 前缀 `platform`，只打印计数；**不并入 `all`**） | 是 |
| `restore` | `write_values.py --PROJECT_SLUG=all`：blob 全段 → Infisical（永不删除） | 是 |
| `verify` | root token 不在 k8s Secret、ci-writer 可登录、每 project key 计数 | 是 |

## 关键约束

- `seed-root` 永不覆盖已存在的根材料：两边不一致必须人工判断（用错 `ENCRYPTION_KEY` 会让全库不可解）
- `restore` 只 add/change，不 delete：blob 里没有的 key 会留在库里（需要清理由手动 write-values + `allow_delete=CONFIRM`）
- 同一 run 里 `bootstrap` 生成的凭据通过 `/tmp/ci-writer.json` 传给 `projects`/`restore`（GitHub secret 在同一 run 内读不到新值）
- `capture` 只在“运行时是准的、blob 落后了”（首次灌存量、手工改过 Infisical）时用；单独跑，不要和 `restore` 串在 `all` 里

## 一次性动作（不再有 stage，用命令留痕）

已完成的历史阶段，如再遇到同类需求，直接按下面手动执行并在 issue 记录：

| 动作 | 命令 |
|---|---|
| 删 Kyverno 例外 | `kubectl -n infisical delete policyexception infisical-latest --ignore-not-found` |
| app-deployer 收 RBAC | 按 `docs/runbooks/infisical-g6-retire.md` 的 RoleBinding 定义处理 |
| 删除无引用旧 Secret | 先全量 grep Deployment 引用 → 无引用再 `kubectl -n <ns> delete secret <name>` |
| 重建空库 | **不再提供**：GitHub blob 是值真源，重建后跑 `seed-root` + `bootstrap` + `restore`，不要 dump 回滚 |
