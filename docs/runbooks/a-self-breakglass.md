# A 集群自救（a-self break-glass）

目的：A（prod）不依赖 ops 集群即可抢修自身。执行台是 A 内的 `opencode-xieyucheng` 实例，
它默认身份是专用 SA（最小只读），**任何时候都不持有长效 admin**。

## 何时用

- Flux 对账链路坏了（Kustomization 卡住、制品拉不下来）但集群本身还活着；
- 需要直接核对 nodes/etcd/Flux 状态却不想等 CI；
- 需要临时 kubectl apply 一份应急清单。

A **整机全毁**（机房/云主机没了）不适用本流程——那是 ops 冷备的职责。

## 步骤

```bash
# 1) 签发（A 自签，凭据来自 A 的 admin talosconfig；落在 /root/.a-admin/kubeconfig）
gh workflow run grant-peer-access.yml --repo link-seek/talos-prod \
  -f target=a-self -f scope=admin -f mount=true -f revoke=false
# 需在 GitHub Environment nodes-prod 上人工批准（逐次批准，不长期挂起）

# 2) 使用（在 opencode-xieyucheng 实例内，显式指定，不影响默认 SA 身份）
kubectl --kubeconfig /root/.a-admin/kubeconfig get nodes
kubectl --kubeconfig /root/.a-admin/kubeconfig get ks -n flux-system

# 3) 吊销（用完立刻执行；secret 删除 + 卷摘除 + Pod 滚动）
gh workflow run grant-peer-access.yml --repo link-seek/talos-prod \
  -f target=a-self -f scope=admin -f mount=true -f revoke=true
```

## 安全边界

- 凭据由 A 的 admin talosconfig **现场签发**，不读取任何外部长期凭据文件；
- 挂载在 `/root/.a-admin/kubeconfig`，**不设置 `KUBECONFIG`**，默认身份保持专用 SA；
- 生命周期 = 「签发 → 用 → 吊销」三步，全部留 GitHub Actions 运行记录；
- 若忘记吊销：Secret `a-admin-kubeconfig` 会一直留在 `opencode-xieyucheng` ns，
  审计方法是 `kubectl get secret a-admin-kubeconfig -n opencode-xieyucheng`——应为 NotFound。

## 与 ops 冷备的关系

| 故障层级 | 入口 |
|---|---|
| 应用/GitOps 链坏了，集群还在 | 本流程（A 内自救） |
| A 整机全毁 | ops 冷备（开机 → 按其 runbook 重建） |
