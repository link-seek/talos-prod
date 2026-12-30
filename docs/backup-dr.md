# 备份与灾备演练（2026-11-29）

## etcd 快照 → OBS

```bash
talosctl -e 192.168.1.76 -n 192.168.1.76 etcd snapshot /tmp/etcd-$(date -u +%Y%m%dT%H%M%SZ).db
curl --aws-sigv4 "aws:amz:cn-north-4:s3" --user "$AK:$SK" -X PUT --data-binary @<snap> \
  "https://robotwin-assets.obs.cn-north-4.myhuaweicloud.com/talos-poc/backup/<snap>"
```

本次实测：

```
snapshot: 18M
snapshot info: hash 58265b12, revision 200158, total keys 640
upload http=200  key=talos-poc/backup/etcd-20261129T123415Z.db
head   http=200
sha256 3c3dbe2248ca9c94801b48316ad949d95bbacda194addb645d2d9660be2f4a7a
```

## 恢复路径

Talos 的恢复是「重置节点 + 从快照 bootstrap」：

```bash
# 1) 准备一台（或重置后的）控制面节点，处于 maintenance 模式
talosctl -n <node> reset --graceful
# 2) 用快照引导 etcd
talosctl -n <node> bootstrap --recover-from /path/to/etcd-<ts>.db
# 3) 重建其余控制面/工作节点（machine config 来自 Git）
SOPS_AGE_KEY_FILE=/path/to/age.key ./talos/scripts/gen-configs.sh
talosctl -n <node> apply-config --file out/<node>.yaml
```

> 注意：`reset` 未在现网执行（单控制面会中断集群）。恢复流程按官方 `--recover-from` 语义编写。

## 离线恢复演练（CI 实测，`restore-drill.yml`）

不复位现网节点，而是在 GitHub runner 上做「快照 → 恢复 → 起 etcd → 读回数据」：

```
== snapshot status ==   (etcdutl 3.7.4)
== recovered namespaces ==
default
flux-system
kube-system
poc-demo
== poc-demo present ==
/registry/namespaces/poc-demo
== total keys == 640+
```

工作流：`.github/workflows/restore-drill.yml`（手工触发，可从 OBS 指定快照）。

## 从零重建清单

1. `terraform apply`（VPC/SG/EIP/实例）
2. `./talos/scripts/gen-configs.sh`（secrets 从 SOPS 解密）
3. `talosctl apply-config --insecure`（maintenance）+ `talosctl bootstrap`
4. Flux 从 SWR 拉 `talos-poc-manifests`（`clusters/poc`）
5. `talos-verify` 零漂移 + `kubectl get nodes` 4/4 Ready

## 定时备份（2026-12-30 起）

`talos-etcd-backup.yml` 每 6 小时（cron `23 */6 * * *`）执行：CP `talosctl etcd snapshot` → 上传 OBS `talos-poc/backup/etcd-<UTC>.db`；`restore-drill` 默认取最新对象演练。手工触发：

```bash
gh workflow run talos-etcd-backup.yml --repo link-seek/talos-prod
gh workflow run restore-drill.yml --repo link-seek/talos-prod
```
