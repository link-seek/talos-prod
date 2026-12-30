# 节点生命周期与 workflow 分工（官方 without-Omni 对齐，2026-12-28）

本仓遵循 Sidero 官方 **without-Omni** 路径：Git 存 **secrets bundle + patches**，每次用 `talosctl gen config --with-secrets … --config-patch …` 重新生成机器配置（不提交生成物），再用官方 `apply-config` / `bootstrap` / `upgrade` / `upgrade-k8s` / `reset` / `rotate-ca` 操作节点。官方对应文档：**Reproducible Machine Configuration**、**Editing Machine Configuration**、**Upgrading Talos / Kubernetes**、**CA Rotation**、**Security Checklist**、**Production Clusters**。

## 官方 6 类动作 ↔ 本仓实现

| # | 官方动作 | 本仓 workflow | 说明 |
|---|---|---|---|
| 1 | 生成 / 复现配置 | `ci.yml`（PR 门禁）+ `talos/scripts/gen-configs.sh` | `talosctl gen config --with-secrets` + patches + `talosctl validate --strict`；单测/actionlint/TF validate 一并过；必过 context = `ci` |
| 2 | 应用配置 / 首次引导 | `talos-config.yml` | `action=dry-run` 只读；`action=apply`（`apply_mode`：**`no-reboot` 默认 / `try`（官方语义：超时自动回退，验证后自动再用 `no-reboot` 确认）/ `staged`（只写 STATE，需自行重启）**）；`action=bootstrap`（全新集群首台 CP，`talosctl bootstrap`，用 `gen-configs` 的 `out/talosconfig`） |
| 3 | Talos 升级 | `talos-upgrade.yml` | 官方 `talosctl upgrade`：逐台串行、`max-parallel=1`、逐台 `nodes-prod` 审批；CP 先 etcd 快照（artifact）；默认 `--talos-version`（保留节点原 factory host/schematic），可显式 `--image`；失败即停 |
| 4 | Kubernetes 升级 | `talos-upgrade-k8s.yml` | 官方 `talosctl upgrade-k8s`：`dry_run` 默认 true 只跑 `--dry-run`；真升级审批 + `confirm=UPGRADE-K8S-<ver>` + etcd 快照 + health；目标版本真源 `talos/kubernetes-version` |
| 5 | 出网 / 重置 | `talos-leave.yml` | `scope=node`：etcd 快照 → `etcd leave`（兜底 `remove-member`）→ drain → delete node → `reset --system-labels-to-wipe EPHEMERAL,STATE`；`scope=cluster`：全节点 staged + 擦 EPHEMERAL（DR 重建前半）。默认 `dry_run=true` |
| 6 | CA / 客户端凭据 | **runbook** `docs/runbooks/ca-rotation.md` + 配套 `talos-ca-secrets.yml` | 官方 `talosctl rotate-ca`（极少用：怀疑泄露/撤销旧凭据/10 年），轮换后用 `talos-ca-secrets.yml` 把 live `machine.ca` 同步回 `talos/secrets.enc.yaml`（密文 artifact → PR），并更新 GitHub secrets/escrow |

**CA 安全护栏**：`talos-config action=apply` 在写之前比较「`gen-configs` 生成的 `machine.ca.crt`」与「live 的 `machine.ca.crt`」，不一致直接失败（防止 secrets bundle 过期/半截轮换时把旧 CA 写回集群）。

**输出脱敏**：`talos-config` / `talos-verify` 的 dry-run diff 经过 `scripts/redact-diff.sh`，`key`/`token`/`secret` 字段一律打码（官方安全清单要求限制机器配置私钥可见性）。

**环境前置（无公网 IP / 无出网）**：IES 等无 EIP 且 VPC 无 NAT 网关的实例**无法安装/引导 Talos**（时间同步、`registry.k8s.io` 镜像、tailnet 入网全被挡）；判定与可选方案见 `docs/runbooks/ies-no-egress.md`。验证环境必须有出网（EIP 或 NAT 网关），二者对“管理面走 tailnet”都不是必需的入站条件。
**升级卡 `stage=rebooting`**（Longhorn iSCSI 卷 unmount 死锁 → `failed to acquire lock`）：判定与恢复步骤见 `docs/runbooks/node-upgrade-stuck-rebooting.md`（先确认数据面副本安全 → 人工确认后云侧 HARD 重启 → 验证 etcd/k8s/Longhorn）。

## 版本契约（官方 Reproducible Machine Configuration）

- `talos/version`：当前 **安装/升级目标** Talos 版本（`--install-image`、`talos-upgrade` 的 `--talos-version` 使用）。
- `talos/config-contract-version`：**配置生成契约**，固定为集群最初/当前生成配置的 Talos 版本，`gen-configs.sh` 用它传 `--talos-version`。**只在明确要换配置契约时才 bump**（通常节点全部升级完成后）。
- `talos/kubernetes-version`：当前 Kubernetes 版本（`--kubernetes-version` 与 `talos-upgrade-k8s` 目标）。K8s 升级单独走流程，不随 Talos 升级自动变。

## 入网 / tailnet（不属于本仓流程）

- **CI runner 进 tailnet**：`uses: link-seek/tailnet@main`（官方 `tailscale/github-action`，OAuth + ephemeral + `tag:github`；断线自动回收）。
- **节点进 tailnet**：Talos 配置自带（tailscale 扩展 + SOPS 里的 auth key），属于配置。
- **tailnet 设备删 / ACL / tag**：`link-seek/tailnet` 的 `delete-device.yml`、Terraform、`policy.hujson`。

## 非 Talos 官方流程（各自独立，别混进生命周期）

| 类别 | workflow |
|---|---|
| 只读检查/观测 | `talos-verify.yml`（官方 `apply-config --dry-run` + health 的定时化）、`talos-node-stats.yml` |
| 定时备份 | `talos-etcd-backup.yml`（每 6h：CP `etcd snapshot` → OBS `talos-poc/backup/`） |
| 灾备演练 | `restore-drill.yml`（官方建议 etcd 快照异地存 + 定期测恢复） |
| 入网材料 | `build-talos-oci-image.yml` |
| CA 配套维护 | `talos-ca-secrets.yml`（从 live CA 重加密 `secrets.enc.yaml`，artifact 不 commit） |
| 跨集群凭据 | `grant-peer-access.yml`、`issue-a-creds-to-b.yml` |
| 密钥管理 | `infisical-coldstart.yml`、`infisical-write-values.yml` |
| 云资源 | `tf-plan.yml`（手动 plan；apply 不在本仓） |

**演练状态（2026-12-30）**：`talos-config`（7 台 apply + dry-run）、`talos-upgrade`（7 台升 v1.14.9）、`talos-upgrade-k8s`（1.37.1→1.37.4）、`talos-ca-secrets`（CA 轮换后同步）、`talos-etcd-backup` + `restore-drill` 均已真实跑通；`talos-leave` **仅在 plan/dry-run 分支跑过**——真执行环境需要出网（无 EIP 时靠 VPC NAT 网关），详见 `docs/runbooks/ies-no-egress.md`。

## 手工边界（云平台/跳板机）

- 云上建实例（华为 ECS / OCI / 阿里云）、首次配置（Talos maintenance `50000`，华为 SG 只对 mgmt 跳板放行；GitHub runner 不可达）。
- 全新集群：先按 runbook 给首台 CP 首次配置，然后 `talos-config action=bootstrap` 初始化 etcd，再 `k8s-platform/clusters/prod` Flux 收敛。
- 节点一旦 tailnet 可达，之后的配置/升级/出网全部走上表流程。

## 凭据

- `TALOSCONFIG_B64`：admin talosconfig；`TALOS_READER_CONFIG_B64`：`os:reader`（生成：`talosctl -n <cp> config new ./reader --roles os:reader --crt-ttl 720h` 后 base64 写 secret）。
- `SOPS_AGE_KEY`：解 `talos/secrets.enc.yaml` / `tailscale-auth.enc.yaml`。
- `TS_OAUTH_CREDENTIALS`：org secret（JSON `{client_id,client_secret}`）→ 传给 `link-seek/tailnet@main`。
