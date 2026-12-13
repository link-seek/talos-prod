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
# 1) 签发（临时 SA + 2h token，写进工作区 PVC）
gh workflow run grant-peer-access.yml --repo link-seek/talos-prod \
  -f target=a-self -f scope=admin -f mount=true -f revoke=false

# 2) 使用（必须显式指定；默认身份仍是专用 SA）
kubectl --kubeconfig /workspace/.a-admin/kubeconfig get nodes
kubectl --kubeconfig /workspace/.a-admin/kubeconfig get ks -n flux-system

# 3) 吊销（删绑定与 SA，token 立即失效，再删文件）
gh workflow run grant-peer-access.yml --repo link-seek/talos-prod \
  -f target=a-self -f scope=admin -f mount=true -f revoke=true
```

## 为什么不用 talosctl kubeconfig（重要）

`talosctl kubeconfig` 只是把节点上那张 **1 年期** admin 证书下载下来（实测 `notAfter` 一年后），
**删除文件不等于吊销**——任何复制过它的人在这一年里都仍是 cluster-admin。
因此 a-self 改用 **临时 ServiceAccount + token**：

| 维度 | 1 年 admin 证书 | 临时 SA + token（当前实现） |
|---|---|---|
| 有效期 | 1 年 | 默认 2h（`BREAKGLASS_TTL` 可调） |
| 吊销 | 只能靠轮换 CA | **删 SA / 删绑定即刻失效** |
| 留痕 | 无 | GitHub Actions 运行记录 |

## 为什么不挂载到 Deployment

Deployment 由 Flux 托管：任何直接 patch 的卷/挂载都会在下一次对账被抹掉
（2026-12-13 实测：签发成功 5 分钟内即被还原，Pod 里看不到文件）。
`/workspace` 是 PVC（`opencode-work`），Flux 不管 PVC 内容，能稳定承载临时凭据文件，
且不引入 Secret——凭据只存在于工作区一个 600 权限文件里。

## 审计

- 凭据：`kubectl get clusterrolebinding a-breakglass-crb` 与 `kubectl -n opencode-xieyucheng get sa a-breakglass`
  都应为 NotFound（吊销后）；
- 文件：进 Pod 后 `ls /workspace/.a-admin` 应为 No such file；
- 每次签发/吊销都有对应 Actions run 可查（run 名含 grant-peer-access）。

## 与 ops 冷备的关系

| 故障层级 | 入口 |
|---|---|
| 应用/GitOps 链坏了，集群还在 | 本流程（A 内自救） |
| A 整机全毁 | ops 冷备（开机 → 按其 runbook 重建） |
