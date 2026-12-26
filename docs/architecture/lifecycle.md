# 节点生命周期与 workflow 分工（2026-12-26）

原则：**生命周期动作只有三条流程**，各自完整、可反复使用；cross-cutting 的入网/入网设备删除属于 `link-seek/tailnet`，本仓只调用。

## 三条生命周期流程

| workflow | 做什么 | 输入 | 闸门 |
|---|---|---|---|
| `talos-config.yml` | **配置收敛**：git（`nodes.yaml`+patches+SOPS）→ 节点配置，dry-run 或 apply | `node`（`all`/节点名）、`action`（`dry-run`/`apply`）、`apply_mode`（`try`/`staged`） | `apply` 走 env `nodes-prod` 审批；`dry-run` 只读不过审批 |
| `talos-upgrade.yml` | **升级**：逐台串行，CP 先 etcd 快照（artifact）→ `upgrade --wait` → health | `node`、`image`（留空=按 `schematic-id` + `talos/version`） | `matrix.max-parallel=1` + env `nodes-prod` 逐台审批，失败即停 |
| `talos-leave.yml` | **出网/退役**：`scope=node` 单节点退役（etcd 快照 → etcd leave/remove-member → drain → delete node → reset 擦 EPHEMERAL,STATE）；`scope=cluster` 整集群拆空（staged + 擦 EPHEMERAL） | `scope`、`node`、`confirm`（`REMOVE-<node>` / `TEARDOWN-CLUSTER`）、`dry_run`（默认 true）、`drain` | `dry_run=true` 只读打印计划；真执行需 env `nodes-prod` 审批 + 精确 confirm；拒绝删最后一个 CP |

**出网后的收尾**（`talos-leave` 摘要会打印命令，跨仓，不在本仓执行）：

```bash
# 1) 等设备离线后删 tailnet 设备（link-seek/tailnet 唯一命令式入口）
gh workflow run delete-device.yml --repo link-seek/tailnet -f ip=<旧 tailnet IP> -f confirm=yes
# 2) PR 清理声明
#    talos/nodes.yaml 条目、talos/patches/nodes/<node>.yaml、link-seek/tailnet terraform/device_tags.tf 条目
```

## 入网 / tailnet（不是本仓流程）

- **CI runner 进 tailnet**：调用 `link-seek/tailnet@main`（`action.yml`，内部是官方 `tailscale/github-action@v4.4.0`：OAuth + ephemeral + `tag:github`；断线自动回收）。
- **节点进 tailnet**：Talos 配置自带（`siderolabs/tailscale` 扩展 + SOPS 里的 auth key），属于配置的一部分，不是 workflow。
- **tailnet 设备删**：`link-seek/tailnet` 的 `delete-device.yml`（offline-only + IP 唯一 + 审批 + 回读）。
- **ACL / 设备 tag / 路由**：`link-seek/tailnet` 的 Terraform + `acl/policy.hujson`（PR plan、push main apply）。

## 共享 action（`.github/actions/`）

| action | 内容 |
|---|---|
| `talos-tools` | Python 3.12+pyyaml、`talosctl`（版本读 `talos/version`）、`sops v3.13.3`、`kubectl v1.37.3`；所有需要节点的 workflow 复用它 |

## 明确不在生命周期三流程里的 workflow

| 类别 | workflow |
|---|---|
| CI / 云资源 | `ci.yml`（唯一 CI 门禁：`nodes.yaml` schema + actionlint → TF validate → Talos 配置生成校验）、`tf-plan.yml`（手动诊断） |
| 只读检查/观测 | `talos-verify.yml`（每 6h + 手动：逐台 `apply-config --dry-run` 必须 `No changes` + health）、`talos-node-stats.yml`（CPU/内存/load 采样） |
| 入网材料 | `build-talos-oci-image.yml`（OCI ARM64 qcow2 构建/导入） |
| 灾备 | `restore-drill.yml`（OBS etcd 快照离线恢复演练） |
| 跨集群凭据 | `grant-peer-access.yml`、`issue-a-creds-to-b.yml` |
| 密钥管理 | `infisical-coldstart.yml`、`infisical-write-values.yml` |

## 手工边界（云平台/跳板机，不进 CI）

- 云上建实例（华为 ECS / OCI 实例）、首次配置（Talos maintenance `50000`，华为 SG 只对 mgmt 跳板放行，GitHub runner 不可达）、全新集群首台 CP 的 `talosctl bootstrap` 与 `k8s-platform/clusters/prod` Flux 收敛 → 见 `docs/runbooks/rebuild-official.md`、`docs/runbooks/node-rebuild.md`。
- 节点一旦 tailnet 可达，之后的配置收敛/升级/出网全部走上面三条。

## 凭据

- `TALOSCONFIG_B64`：admin talosconfig（生命周期写操作）。
- `SOPS_AGE_KEY`：解 `talos/secrets.enc.yaml` / `tailscale-auth.enc.yaml`（`gen-configs.sh`）。
- `TS_OAUTH_CREDENTIALS`：org secret（JSON `{client_id, client_secret}`），传给 `link-seek/tailnet@main`。
- `TALOS_READER_CONFIG_B64`：`os:reader` 只读 talosconfig（`talos-node-stats` 用）。生成：

```bash
talosctl -n <cp> config new ./reader --roles os:reader --crt-ttl 720h
base64 -w0 reader | gh secret set TALOS_READER_CONFIG_B64 -R link-seek/talos-prod
```
