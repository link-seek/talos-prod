# 节点升级卡在 `stage=rebooting`（unmount 死锁）恢复

**症状**：`talosctl upgrade --wait` 失败后节点 API 仍可达、私有 IP 可连，但
`get machinestatus` 长时间停在 `stage: rebooting`，`get services` 只剩
apid/machined 等基础服务（etcd/kubelet/ext-tailscale 未启动），k8s 里该节点 `NotReady`；
`talosctl reboot` 与 `talosctl reboot --mode force` 都返回
`reboot failed: failed to acquire lock: timeout`。

**根因（2026-12-30 hw41 实测）**：升级关机阶段的 `unmountPodMounts` 卡在 Longhorn
iSCSI 卷上（`I/O error, dev sda`、`EXT4-fs (sda): I/O error while writing superblock`、
`SYS_SYNCFS ... input/output error`），卸载锁不释放 → machined 拿不到重启锁。
`sda/sdb/sdc` 的 `device/vendor` 是 `IET / VIRTUAL-DISK`（iSCSI 虚拟盘 = Longhorn 卷），
**不是物理盘损坏**；物理数据盘（`/dev/vdb` 等）dmesg 无 I/O 错误。

## 处置顺序（每一步先只读取证）

1. **判定是否真的是死锁**（不是仍在正常重启）
   - `talosctl -e <ip> -n <ip> get machinestatus -o yaml | grep stage` → 持续 `rebooting`
   - `talosctl -e <ip> -n <ip> get services | grep -E "etcd|kubelet|ext-tailscale"` → 缺失
   - `talosctl -e <ip> -n <ip> dmesg | grep -iE "unmountPodMounts|I/O error|acquire lock"`
   - `talosctl -e <ip> -n <ip> reboot` 返回 `failed to acquire lock: timeout` = 确认死锁
2. **确认数据面安全**（决定能否硬重启）
   - Longhorn 每卷副本是否都在该节点之外 `running`：
     `kubectl -n longhorn-system get replicas.longhorn.io -o wide`，按卷聚合节点，
     只接受“每卷至少一个 running 副本不在故障节点”
   - 记录当前卷状态（attached/attaching/degraded）作为事后对照
   - 抓一份 etcd 快照兜底：`gh workflow run talos-etcd-backup.yml -R link-seek/talos-prod`
3. **云侧 HARD 重启**（云写操作，需人工确认）
   - 定位实例：`hcloud ECS ListServersDetails --cli-region=<region>` 按私有/公网 IP 匹配
   - `source /cfg/cloud-env.sh; hcloud ECS NovaRebootServer --cli-region=<region> \
     --server_id=<id> --reboot.type=HARD`（KooCLI 参数必须 `--k=v` 形式）
4. **恢复验证**
   - `talosctl version --short` ≥ 目标版本（A/B 镜像已切换则直接是新版本）
   - `get machinestatus` = `running`；`get services` 含 etcd/kubelet/ext-tailscale
   - `kubectl get node` `Ready`，必要时 `kubectl uncordon`
   - 经另一台 CP `talosctl health` rc=0、`etcd status` 无 ERRORS
   - Longhorn 卷复查恢复 attached+healthy；对 faulted 卷按 Longhorn 常规从健康副本重建

## 已知代价 / 预防

- HARD 重启会丢“未落盘的少量写入”（崩溃一致性范围），已提交数据在其它副本上；
  这是唯一能清掉死锁的手段，等它自己恢复不会发生。
- 预防：CP 升级只 `cordon` 不 `drain`（drain 会把负载压到同 CP，引发磁盘/镜像风暴
  和 etcd `slow fdatasync`）；升级窗口前把该节点上的 Longhorn 前端（RWX 的
  share-manager / engine）迁走可显著降低关机卡死概率。
- CI 侧：`talos-upgrade.yml` 的 health 步骤对“节点刚重启 tailnet 抖动”重试 6×30s，
  避免升级成功却因 `connection reset by peer` 判红。
