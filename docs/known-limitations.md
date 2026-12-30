# 已知限制（2026-11-29）

| 项 | 状态 | 说明 / 需要什么 |
|---|---|---|
| 控制面 HA | ✅ 已满足 | 3 个 control-plane（host-76/hw21/hw41），etcd quorum=3；逐台升级后健康验证通过 |
| 持久存储 | ✅ 在用 | Longhorn v1.13（`iscsi-tools`/`util-linux` 扩展）：19 个卷（RWX/RWO 都有，erpnext/cognee/infisical/opencode 等） |
| 跨云链路 | ⚠️ 10–20% 丢包 | 公网 UDP 跨境质量；要稳定需 VPN/专线，或回 L0 让 tailnet 兜底 |
| ARM worker | ✅ 已加固 | 镜像含 tailscale 扩展、每台独立 key、KubeSpan 端点按节点；当前 `arm64:NoSchedule` 当容量储备 |
| Talos CI | ✅ 已配 | `TS_OAUTH_CREDENTIALS`（`link-seek/tailnet@main` 入网）/`TALOSCONFIG_B64` 已配；`render --base` 仍需 base config secret |
| Flannel MTU | ✅ 已纳管 | `addons/flannel-mtu` 由 Flux 管 `kube-flannel-cfg`（MTU=1200），Talos 重建后自动纠偏 |
| OCI 公网 IP | ✅ 已验证 | 实例重建后 IP 变：`talos/scripts/sync-oci-endpoint.sh` 同步 SG + KubeSpan 端点 |
| tailnet tag 收敛 | ✅ 声明式 | 节点重建后：`link-seek/tailnet` 的 `delete-device.yml` 清离线旧条目，再 `tailnet.yml action=apply` 由 Terraform `tailscale_device_tags` 收敛（不再手动 retag） |
| Kyverno reports | ✅ 已稳定 | 网络/DNS 故障修复后 0 重启；如再抖可缩容该 controller |
| 单节点调度 | ✅ 已声明 | `KubeNodeConfig.taints: {}`，不再依赖手工 `kubectl taint` |
| CP node IP | ✅ 已声明 | `KubeNodeConfig.nodeIP.validSubnets: 192.168.1.0/24`，不再依赖 tailnet 地址 |
