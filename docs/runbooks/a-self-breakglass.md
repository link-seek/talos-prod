# A 集群自救（a-self break-glass）

目的：A（prod）不依赖 ops 集群即可抢修自身。执行台是 A 内的 `opencode-xieyucheng` 实例，
默认身份是专用 SA（最小只读），**任何时候都不持有长效 admin**。

## 何时用

- Flux 对账链路坏了（Kustomization 卡住、制品拉不下来）但集群本身还活着；
- 需要直接核对 nodes/etcd/Flux 状态；
- 需要临时 kubectl apply 一份应急清单。

A **整机全毁**不适用本流程——那是 ops 冷备的职责。

## 步骤

```bash
# 1) 签发（A 自签，凭据来自 A 的 admin talosconfig）
gh workflow run grant-peer-access.yml --repo link-seek/talos-prod \
  -f target=a-self -f scope=admin -f mount=true -f revoke=false

# 2) 使用（必须显式指定 kubeconfig，默认身份仍是专用 SA）
kubectl --kubeconfig /workspace/.a-admin/kubeconfig get nodes
kubectl --kubeconfig /workspace/.a-admin/kubeconfig get ks -n flux-system

# 3) 吊销（用完立刻执行）
gh workflow run grant-peer-access.yml --repo link-seek/talos-prod \
  -f target=a-self -f scope=admin -f mount=true -f revoke=true
```

## 为什么落在 /workspace 而不是挂载 Deployment

- Deployment 由 Flux 托管：**任何直接 patch 的卷/挂载都会在下一次对账被抹掉**（2026-12-13 实测，
  签发成功 5 分钟内被还原，Pod 里根本看不到文件）。
- `/workspace` 是 PVC（`opencode-work`），Flux 不管 PVC 内容，能稳定承载这种「临时凭据文件」。
- 也不建 Secret：少一个常驻凭据面，凭据只存在于工作区一个 600 权限文件里。

## 安全边界与审计

- 凭据由 A 的 admin talosconfig **现场签发**，不读任何外部长期凭据；
- 默认身份不变（专用 SA），凭据必须显式 `--kubeconfig` 指定；
- 忘记吊销的检查：`kubectl exec` 进 Pod 后 `ls /workspace/.a-admin` 应为 No such file；
- 全部签发/使用/吊销均留 GitHub Actions 运行记录。

## 与 ops 冷备的关系

| 故障层级 | 入口 |
|---|---|
| 应用/GitOps 链坏了，集群还在 | 本流程（A 内自救） |
| A 整机全毁 | ops 冷备（开机 → 按其 runbook 重建） |
