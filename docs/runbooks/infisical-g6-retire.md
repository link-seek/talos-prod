# G6 退役执行清单（Infisical 主干道）

> 生成时间：2026-12-17 · 依据：`infisical-bootstrap` 的 `rbac-audit` 只读输出、`ci/soak.json`
> 2026-12：`rbac-audit`/`rbac-apply` 等一次性 stage 已归档（见 `infisical-coldstart.md` 末尾“一次性动作”），本文保留为操作记录。
> 所有集群变更均需人工审批（environment `infisical-prod`）；本文只给“可执行清单”，不自动执行。

## 1. 现状审计（只读，已跑）

`rbac-audit`（run 50159592752的 stage=rbac-audit）输出：

```
rbac-audit: app-deployer bindings = 8
  RoleBinding ai-ops/app-deployer-edit -> ClusterRole/edit
  RoleBinding gateway/app-deployer-edit -> ClusterRole/edit
  RoleBinding omnara/app-deployer-edit -> ClusterRole/edit
  RoleBinding opencode-team/app-deployer-edit -> ClusterRole/edit
  RoleBinding opencode-xieyucheng/app-deployer-edit -> ClusterRole/edit
  RoleBinding opencode-yingxin/app-deployer-edit -> ClusterRole/edit
  RoleBinding poc-demo/app-deployer-edit -> ClusterRole/edit
  ClusterRoleBinding -/app-deployer-view -> ClusterRole/view
```

结论：`app-deployer` 在 7 个 ns 通过内置 `edit` ClusterRole 拥有 `create/update/patch`，**包含 secrets**；全局另有 `view` 只读。

## 2. RBAC 收紧补丁（待审批）

内置 `edit` 无法“减去 secrets”，需要**替换为自定义 Role**（edit 的副本，去掉 secrets 相关规则），再删旧绑定：

每个应用 ns（`ai-ops, gateway, omnara, opencode-team, opencode-xieyucheng, opencode-yingxin, poc-demo`）：

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: app-deployer-edit-nosecrets
  namespace: <NS>
rules:
  # 与 ClusterRole/edit 等价，但移除 secrets
  - apiGroups: [""]
    resources: ["pods", "pods/log", "pods/exec", "services", "endpoints",
                "configmaps", "persistentvolumeclaims", "serviceaccounts"]
    verbs: ["get", "list", "watch", "create", "update", "patch", "delete"]
  - apiGroups: ["apps"]
    resources: ["deployments", "statefulsets", "daemonsets", "replicasets"]
    verbs: ["get", "list", "watch", "create", "update", "patch", "delete"]
  - apiGroups: ["batch"]
    resources: ["jobs", "cronjobs"]
    verbs: ["get", "list", "watch", "create", "update", "patch", "delete"]
  - apiGroups: ["networking.k8s.io"]
    resources: ["ingresses"]
    verbs: ["get", "list", "watch", "create", "update", "patch", "delete"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: app-deployer-edit-nosecrets
  namespace: <NS>
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: app-deployer-edit-nosecrets
subjects:
  - kind: ServiceAccount
    name: app-deployer
    namespace: kube-system
```

执行顺序（每 ns 一次、可回滚）：
1. `kubectl apply` 上述 Role/RoleBinding
2. `kubectl -n <NS> delete rolebinding app-deployer-edit`
3. 复核 `kubectl auth can-i create secrets -n <NS> --as=system:serviceaccount:kube-system:app-deployer` → 必须 `no`
4. 复核 `create deployments` → 仍 `yes`

> 注意：`app-deployer` 仍是维护台日常身份；收紧只影响“写 Secret”这一能力，不影响部署/排障。

## 3. 旧 Secret 处理

- 已迁移的 8 个 Secret 都是**同名接管**：对象本身即 operator 管理对象，**不需要删除**（删除等同于拆掉主干道）。
- 仍需处理的遗留：
  - `opencode-boss-test/opencode-boss-test-env`：Deployment 仍引用其中 4 个 key（HCLOUD_AK/SK、LITELLM_API_KEY、OPENCODE_SERVER_PASSWORD）。G6 前需把它迁入 Infisical（`platform-opencode-boss-test`）并切引用；目前只加了 `ACCEPTANCE_PROBE`。
  - `swr-pull`（各 ns dockerconfigjson）：保留（bootstrap 类）。
  - SOPS 批次（omnara/chat-relay）：明确不迁，退役判据排除。

## 4. soak 观察

`ci/soak.json` 已登记 8 个 Secret，起点 **2026-12-17**：
- 2026-12-18 经 owner 决定：**观察期由 7 天放宽为 12 小时**（`soak_hours: 12`）。
- 验收按小时计算：未满 12h 为 `PENDING`，满 12h 后 `soak` 与「旧 Secret 已删除」检查会提示可执行。
- 期间每日自动检查：CR Ready、备份新鲜度、OBS dump、漂移基线、canary 改值。

## 5. 审批闸门（执行前逐项确认）

1. RBAC 收紧（第 2 节，7 个 ns）
2. boss-test env 迁移 + 切引用
3. soak 满 7 天后，将验收表的“旧 Secret 删除”改为 N/A 或删除 boss-test 旧引用
