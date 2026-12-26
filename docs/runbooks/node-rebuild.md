# 节点重建手册（worker / controlplane）

> 适用：实例被销毁、换公网 IP、需要重装 Talos。

## 0. 前置

- 新节点公网 IP（下文 `<NEW_IP>`）
- CI 入网凭据 `TS_OAUTH_CREDENTIALS`（传 `link-seek/tailnet@main`；`link-seek/infra` 已归档，`ts-mint` 不可用）
- 华为 SG 管理权限（`vpc:securityGroupRules:create`）

## 1. 改声明 + 生成配置

```bash
# 先改 talos/nodes.yaml 里该节点的 public_ip / node_cidr / cluster_endpoint
SOPS_AGE_KEY_FILE=/path/to/age.key ./talos/scripts/gen-configs.sh
```

## 2. 安装 Talos

- 华为：`talosctl apply-config --insecure -n <NEW_IP> -f out/<node>.yaml`
- OCI：cloud-init + kexec（见 `docs/backup-dr.md`）

## 3. 重建后收尾

```bash
# a) OCI IP 变了：同步华为 SG 规则 + worker 的 KubeSpan 端点
HUAWEI_SG_AK=... HUAWEI_SG_SK=... talos/scripts/sync-oci-endpoint.sh

# 0) 新节点 tailnet 可达后：配置收敛（dry-run 看差异 → apply，需 nodes-prod 审批）
gh workflow run talos-config.yml --repo link-seek/talos-prod -f node=<node> -f action=dry-run
gh workflow run talos-config.yml --repo link-seek/talos-prod -f node=<node> -f action=apply -f apply_mode=try

# b) tailnet tag 收敛（声明式，不再手动 retag）
#    先删同名 offline 旧设备（provider 的 device data source 按 hostname 取第一台，
#    旧条目不清会打到旧设备），再 dispatch apply 让 Terraform 把 tag 打到新节点。
gh workflow run delete-device.yml --repo link-seek/tailnet -f ip=<旧设备 tailnet IP> -f confirm=yes
gh workflow run tailnet.yml --repo link-seek/tailnet -f action=apply
```

## 4. 验证

```bash
talosctl -e <tailnet-ip> -n <tailnet-ip> apply-config --dry-run --file out/<node>.yaml  # No changes
kubectl get nodes -o wide                               # 2/2 Ready
talosctl -e <CP> -n <CP> get kubespanpeerstatuses       # up
```
