# IES 无公网 IP / 无出网环境下能否验证 Talos（2026-12-30 实测）

**结论：能验证的只有“维护模式 + 配置下发 + reset 擦盘”，装不起来、也起不了集群。**

## 实测环境

- 区域/可用区：`cn-north-9-ies-dmxnz`（IES-生态部验证底座一，Edge/dedicated）
- 实例：`c6.large.4`（2 vCPU/8G）、镜像 `talos-1.14.7-hw2`（min_disk 40G）、卷 `SAS 40G`、子网 `subnet-IES跳板机` 192.168.1.0/24、**不绑 EIP**
- 结论证据：
  - NTS 时间同步：`time.cloudflare.com:4460` → `i/o timeout`
  - 镜像拉取：`factory.talos.dev` → `dial tcp 125.253.73.31:443: i/o timeout`
  - VPC 侧：`nat_gateways: []`（**没有 SNAT 网关**）

## 能做的（已验证）

| 项 | 结果 |
|---|---|
| 维护模式 API（50000）从既有内网直连 | ✅ 私有 IP 可达（不需要 EIP） |
| `apply-config`（独立 CA 的演练集群配置） | ✅ 下发成功 |
| `machine.time.disabled=true` 绕过时间同步 | ✅ `time is not synced` 条件消失 |
| `reset --graceful=false --reboot --system-labels-to-wipe EPHEMERAL,STATE` | ✅ 真实 IES 盘上擦除成功，节点回维护模式，旧 talosconfig 的 CA 信任失效 |

## 做不了的（被出网卡住）

- `talosctl bootstrap`：etcd 服务起步要拉 `registry.k8s.io/etcd:v3.7.4` → 无出网 → 无限重试，集群起不来
- 任何 k8s 组件（kube-apiserver/kubelet/flannel 镜像）、`talosctl upgrade`（factory 镜像）
- 节点入 tailnet（`controlplane.tailscale.com` 出站）、KubeSpan（需公网 endpoint）

## 如果必须用无 EIP 的实例

1. **首选：VPC 里建 NAT 网关 + SNAT 规则**（实例不需要 EIP，出网集中管理；需购买 NAT 网关，属云资源，走审批）
2. 或者在 VPC 内自建 registry mirror，把 `registry.k8s.io` 与 `factory.talos.dev` 的镜像预同步到内网（工作量大，仅在完全隔离场景才值得）
3. 否则只能验证“维护模式层面的操作”，**不要**把它当成 `talos-leave`/升级的演练环境

## 回收

验证完立即 `hcloud ECS DeleteServers --servers.1.id=<id> --delete_publicip=true --delete_volume=true`，并确认 `ListServersDetails` 无残留、`EVS ListVolumes` 无游离卷。
