# A 集群自救（a-self break-glass）

目的：A（prod）不依赖 ops 集群即可抢修自身。执行台是 A 内的 `opencode-xieyucheng` 实例，
默认身份是专用 SA（最小只读），**任何时候都不持有长效 admin**。

## 两种权限档位

| 档位 | 授权内容 | 够用来 | 适用 |
|---|---|---|---|
| `scope=deploy`（默认） | 集群只读（内置 `view`）+ `flux-system` 内 Kustomization/OCIRepository/HelmRelease 的 patch/update | 停/启对账、改制品引用、看清全集群状态 | 绝大多数 GitOps 故障 |
| `scope=admin` | 真 cluster-admin | 需要改任何对象 | 极端情况 |

`scope=admin` 时 SA 建在 `flux-system`——这是 Kyverno `restrict-binding-clusteradmin` 的白名单身份
（策略只允许 kyverno/flux-system/longhorn-system 的 SA 或 system:masters），不是绕过策略。

## 步骤

```bash
# 1) 签发（默认最小档；真 admin 则加 -f scope=admin）
gh workflow run grant-peer-access.yml --repo link-seek/talos-prod \
  -f target=a-self -f scope=deploy -f mount=true -f revoke=false

# 2) 使用（必须显式指定；默认身份仍是专用 SA）
kubectl --kubeconfig /workspace/.a-admin/kubeconfig get nodes
kubectl --kubeconfig /workspace/.a-admin/kubeconfig get ks -n flux-system
# 修 GitOps 链（最大权限点）：
kubectl --kubeconfig /workspace/.a-admin/kubeconfig -n flux-system \
  patch kustomization <name> --type=merge -p '{"spec":{"suspend":true}}'

# 3) 吊销（删绑定与 SA，token 立即失效）
gh workflow run grant-peer-access.yml --repo link-seek/talos-prod \
  -f target=a-self -f scope=deploy -f mount=true -f revoke=true
```

## 为什么不用 talosctl kubeconfig

它只是把节点上那张 **1 年期** admin 证书下载下来（实测 `notAfter` 一年后），
**删除文件不等于吊销**——复制过它的人这一年里仍是 cluster-admin。
因此改用 **临时 ServiceAccount + token**：

| 维度 | 1 年 admin 证书 | 临时 SA + token |
|---|---|---|
| 有效期 | 1 年 | 默认 2h（`BREAKGLASS_TTL` 可调） |
| 吊销 | 只能靠轮换 CA | **删 SA / 删绑定即刻失效** |
| 留痕 | 无 | GitHub Actions 运行记录 |

## 为什么不挂载到 Deployment

Deployment 由 Flux 托管，任何直接 patch 的卷都会在下一次对账被抹掉
（2026-12-13 实测：签发 5 分钟内被还原）。凭据改写入 `/workspace/.a-admin/kubeconfig`
（PVC `opencode-work`，Flux 不管 PVC 内容），权限 600。

## 审计 checklist

```bash
# 吊销后三项都应为 NotFound
kubectl get clusterrolebinding a-breakglass-crb
kubectl get clusterrolebinding a-breakglass-view
kubectl -n flux-system get sa a-breakglass
# 文件应不存在
kubectl exec -n opencode-xieyucheng deploy/opencode -c opencode -- ls /workspace/.a-admin
```

## 与 ops 冷备的关系

| 故障层级 | 入口 |
|---|---|
| 应用/GitOps 链坏了，集群还在 | 本流程（A 内自救） |
| A 整机全毁 | ops 冷备（开机 → 按其 runbook 重建） |
