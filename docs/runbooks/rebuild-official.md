> ⚠️ **节点层专用**：应用层已迁 `k8s-platform`，`talos-rebuild.yml` 已删除。
> 集群重建请以 `k8s-platform/clusters/prod` 的 Flux 链为准；本文只保留节点层拆建
> （`talos-leave.yml scope=cluster` + 手工 bootstrap）步骤供参考。

# Talos POC 原地拆建（官方链路）

## 为什么不用 full reset

`talosctl reset --system-labels-to-wipe STATE,EPHEMERAL` 会让节点进入 maintenance，只监听 `50000`。
现网华为 SG / OCI 安全列表只对两台 mgmt 跳板放行 `50000`；GitHub runner 出口在美区，实测直连全部失败。
清掉 STATE 后节点没有 tailnet，远程再也 apply 不回去。

因此拆建用 Sidero 官方文档里的 staged 流程（磁盘加密迁移同款）：

1. `apply-config --mode=staged` 写入新配置（新 CA / 新 token / 新 KubeSpan / 新 Tailscale key）
2. `reset --system-labels-to-wipe EPHEMERAL --graceful=false --reboot`
3. 重启后应用 staged 配置，EPHEMERAL（etcd/kubelet/容器）全空
4. CP `bootstrap` 一次，worker 自动加入

结果：新 CA、新 etcd、新 kubelet、空数据；BOOT 和 STATE 里的旧文件不逐字节擦除。
不依赖 maintenance `50000`，不改 SG/安全列表，零新增云资源。

## 顺序

- 提交 1 `talos-leave.yml`（`scope=cluster`，`dry_run=true` 先看计划；真执行 `dry_run=false` + `confirm=TEARDOWN-CLUSTER` + `nodes-prod` 审批）：stage + 擦 EPHEMERAL；摘要会打印旧 tailnet 设备的 `delete-device` 命令（`link-seek/tailnet`）
- 提交 2 `talos-config.yml`（`action=bootstrap`，首台 CP；`confirm=BOOTSTRAP-<cp>`）→ `talosctl health`
- 提交 3 应用层：Flux 从 `k8s-platform/clusters/prod` 收敛（本仓不再提供 rebuild workflow）

## 验收

- `talosctl health` 绿
- `kubectl get nodes` 4/4 Ready
- `apply-config --dry-run` 四台 `No changes`
- `k8s-platform` 的 Flux `ks` 全 `Ready`（`flux -n flux-system get ks`）

## 已知坑位（2026-12-04 实操）

- **ghcr.io 镜像源**：daocloud 对 ghcr 限速约 10KB/s，Flux 250MB 会卡数小时。
  已改 `swr.cn-north-9.myhuaweicloud.com`：Flux 镜像在 `fluxcd/`，Kyverno 在 `kyverno/`，
  路径与 ghcr 一致，`skipFallback: true`。
- **Talos API 的 `-n` 不要填 EIP/tailnet IP**：华为 VPC 不支持 EIP hairpin，apid 会自拨
  EIP 超时。`-e` 用 tailnet IP，`-n` 用 CP 私网 `192.168.1.76`。
- **bootstrap 后 controller-manager 首次拉镜像可能 10-15 分钟**；`talosctl health` 要等
  20m。节点一直不注册时先看 controller-manager 镜像/CSR，不要急着重置。
- **ingress-nginx NodePort 固定 `31724`(https)/`31723`(http)**：Cloudflare tunnel 的
  origin 写死 `https://192.168.1.76:31724`，重建后不要让它随机分配。
- **`swr-pull` 要用当前 `SWR_LOGIN_USER/PASS` 生成**，旧凭证会导致 SWR token 401。
- **tailnet 旧设备**：同名旧设备会以 offline 留在 tailnet；`talnet-ip.py`/`talnet-targets.py`
  已优先 online/新设备，必要时可按 hostname + offline 清理。
