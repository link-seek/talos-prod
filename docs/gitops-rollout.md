# 全声明式 GitOps 四阶段交付记录（2026-11-29）

## 阶段 1：节点配置进 Git

- 目录：`talos/`（version / schematic / nodes / patches / secrets.enc.yaml / patches / 官方 talosctl 链路）
- 工作流：`talos-verify.yml`（只读漂移）、`talos-apply.yml`（dry-run / try）、`talos-upgrade.yml`（快照 + 串行）
- 实测：`26 checks`，发现 **4 处真实漂移**（CP `install.image` 仍指旧 schematic；worker 缺 resolvers / `TS_EXTRA_ARGS` / 自身 certSANs）

## 阶段 2：收敛漂移

- 渲染：`./talos/scripts/gen-configs.sh`（完整配置，不做 patch 活节点）
- 应用：`talosctl apply-config --mode=no-reboot`（两台）
- 结果：

```
== host-192-168-1-76 (controlplane): 13 checks, OK
== talos-nh6-3nd (worker): 13 checks, OK
RESULT: checks=26 drift=0 errors=0
apply-config --dry-run -> No changes.   (两台)
```

## 阶段 3：Flux 源切 SWR OCI + Kyverno 纳管

- `clusters/poc/flux-system/ocirepo.yaml`（OCIRepository + `secretRef: swr-creds`）
- `clusters/poc/apps.yaml`、`clusters/poc/addons-kyverno.yaml`
- `addons/kyverno/install.yaml`（Kyverno v1.20）
- `artifact-push.yml`：push main 时 `flux push artifact` → SWR（CI 实测 success）
- 插件（后续补齐）：`addons/ingress-nginx`（controller v1.15.1）、`addons/metrics-server`（v0.9.1，`--kubelet-insecure-tls`），对应 Kustomization `talos-poc-ingress` / `talos-poc-metrics` —— 均 Ready，`kubectl top nodes` 可用
- Ingress 实测：`demo.local` → `demo-web`，返回 `ok`
- 集群侧：GitRepository 已删除，OCIRepository Ready：

```
ocirepository/talos-poc-manifests  ...  True  latest@sha256:e32be047...
kustomization/talos-poc            True  Applied revision: latest@sha256:e32be047...
kustomization/talos-poc-kyverno    True  Applied revision: latest@sha256:e32be047...
kyverno 4/4 Running；disallow-privileged Ready
特权 Pod 仍被拒：Policy disallow-privileged failed: privileged containers are not allowed (GitOps)
```

## 阶段 4：Terraform 纳管 + 备份/DR

- `infra/terraform/huawei`：VPC / 默认安全组 / `kubespan-oci-talos4` 规则（import 块）
- `infra/terraform/oci`：安全列表（import 块）
- `ci.yml`（Terraform validate 段，原 `tf-validate.yml`）：fmt + `init -backend=false` + validate —— **两朵云均 success**
- `tf-plan.yml`（import 块生效，实测）：

```
huawei: Plan: 5 to import, 0 to add, 3 to change, 0 to destroy
oci:    Plan: 2 to import, 0 to add, 1 to change, 0 to destroy
```

3 处 in-place change 是未声明的可选属性（如 ECS/EIP 的附加字段），无 destroy。
- etcd 快照 → OBS：

```
snapshot info: hash 58265b12, revision 200158, total keys 640 (18M)
upload http=200  key=talos-poc/backup/etcd-20261129T123415Z.db
head   http=200
sha256 3c3dbe2248ca9c94801b48316ad949d95bbacda194addb645d2d9660be2f4a7a
```

恢复流程见 `docs/backup-dr.md`（`talosctl bootstrap --recover-from`）。

## 恢复演练（实测）

`restore-drill.yml`：OBS 最新快照 → etcdutl 3.7.4 restore → 起 etcd → 读回：

```
recovered namespaces: default / flux-system / kube-system / poc-demo
/registry/namespaces/poc-demo 存在
```

## 当前不达标项（诚实记录）

- `talos-verify` / `talos-apply` / `talos-upgrade` 工作流需要 `TS_API_KEY` 才能从 runner 加入 tailnet 访问节点 API；仓库已配 `TALOSCONFIG_B64`，`TS_API_KEY` 需持有者补（本地已用 talosctl 跑通 verify）。
- Flannel MTU（1200）与 CP 节点 IP（tailnet）仍是手工/隐式状态，未纳入声明。
- `kyverno-reports-controller` 在本环境会周期性退出重启（admission/guardrail 不受影响），后续可缩容或调参。
## 收尾批次（同日）

| 项 | 结果 |
|---|---|
| 控制面污点复发 | `KubeNodeConfig.taints: {}` 声明化，`kubectl` 不再需要手工去污点 |
| CP node IP 绑定 tailnet | `KubeNodeConfig.nodeIP.validSubnets: 192.168.1.0/24`，节点地址回到私网 |
| Terraform plan 噪声 | 华为/OCI 均 **0 add / 0 change / 0 destroy** |
| Flannel MTU | `addons/flannel-mtu` 走 Flux 纳管（Talos 无 MTU 字段） |
| OCI IP 变化 | `talos/scripts/sync-oci-endpoint.sh`（dry-run 实测通过） |
| 节点重建 | `link-seek/tailnet`：先 `delete-device.yml` 清 offline 旧条目，再 `tailnet.yml action=apply` 收敛 tag + `docs/runbooks/node-rebuild.md` |
| 限制清单 | `docs/known-limitations.md` |
| server/agent | README 增加对照表 |
