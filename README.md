# A 集群（prod）机器层仓库

本仓只管 **Talos 机器层 + 底座安全 + 灾备/凭据**，不承载业务清单，也不做 Flux 根：

| 层 | 真源仓 | 内容 |
|---|---|---|
| 机器层（本仓） | `link-seek/talos-prod` | 节点声明、machine config、配置收敛/升级/退役、灾备、break-glass |
| 平台与交付层 | `link-seek/k8s-platform` | Flux 根、addon、应用 catalog（Go/ERPNext/Cognee 各自由独立仓发布） |
| ops 集群（B） | `link-seek/talos-ops` | 冷备维护台，正常运维不依赖 |

**边界**：应用 Deployment/Service 一律不进本仓；节点层变更只走 [`docs/architecture/lifecycle.md`](docs/architecture/lifecycle.md) 的官方 without-Omni 流程（`talos-config` / `talos-upgrade` / `talos-upgrade-k8s` / `talos-leave`，CA 轮换走 runbook+配套 workflow），不手工改线上节点。

## 集群现状（2026-12）

- Kubernetes `v1.37.4`，Talos `v1.14.9`，单集群跨云（华为云 cn-north-9 + OCI Tokyo + 阿里云深圳）。
- 3 个 control-plane 已满足 etcd 法定人数（3 节点），日常发布由 Flux 对账 `k8s-platform` 的 OCI 制品。

| 节点 | 角色 | 位置 / 架构 | 内网 | tailnet 名 | 备注 |
|---|---|---|---|---|---|
| `host-192-168-1-76` | control-plane | 华为云 cn-north-9 / amd64 | `192.168.1.76` | `talos-poc-cp` | 集群 endpoint `https://192.168.1.76:6443`；兼 tailnet 子网路由 |
| `talos-hw21` | control-plane | 华为云 cn-north-9 / amd64 | `192.168.1.21` | `talos-hw21` | |
| `talos-hw41` | control-plane | 华为云 cn-north-9 / amd64 | `192.168.1.41` | `talos-hw41` | 2026-12-30 升级 v1.14.9（升级中 Longhorn iSCSI 卸载死锁，云侧 HARD 重启后恢复，见 `docs/runbooks/node-upgrade-stuck-rebooting.md`） |
| `talos-nh6-3nd` | worker | OCI Tokyo / amd64 | `10.0.0.248` | `talos-poc-worker` | edge/出口层，`dedicated=egress:NoSchedule` |
| `talos-edk-lpt` | worker | OCI Tokyo / arm64 | `10.0.0.166` | `talos-edk-lpt` | |
| `talos-dxp-hrb` | worker | OCI Tokyo / arm64 | `10.0.0.68` | `talos-dxp-hrb` | |
| `talos-ali-sz` | worker | 阿里云深圳 / amd64 | `172.30.185.26` | `talos-ali-sz` | 声明已按实测并入 `nodes.yaml`（PR #213 已合，`node_cidr 172.30.176.0/20`、KubeSpan 端点 `120.77.76.20:51820`） |

节点身份唯一真源是 [`talos/nodes.yaml`](talos/nodes.yaml)；表格只是便于阅读的快照，改节点先改 `nodes.yaml`。

## 目录

```
talos/                 节点层：version / schematic / nodes.yaml / patches / SOPS secrets
talos/scripts/         gen-configs / talnet-* / node_stats 等节点 CLI
infra/terraform/       云资源 import/plan
scripts/               仓库级 verify.sh（本地确定性自检）
docs/                  架构、runbook、按日期归档的交付记录
.github/workflows/     全部入口（逻辑落 scripts/ 或 talos/scripts/）
```

完整的目录边界与命名约定见 [`docs/architecture/repo-layout.md`](docs/architecture/repo-layout.md)。
`docs/` 下带日期的文档（如 `gitops-rollout.md`、`a-cluster-remediation-2026-12-08.md`）是历史记录，
描述当时的两节点 POC；**现行事实以本 README、`nodes.yaml` 和 k8s-platform 为准**。

## 工作流入口

### 生命周期（官方 without-Omni 的 6 类 Talos 动作，详见 [`docs/architecture/lifecycle.md`](docs/architecture/lifecycle.md)）

| workflow | 对应官方动作 | 用途 | 安全门 |
|---|---|---|---|
| `talos-config.yml` | gen config / apply-config / bootstrap | `dry-run`（只读）/ `apply`（官方模式：`no-reboot` 默认、`try` 超时回退并按官方语义自动确认、`staged` 仅写 STATE 需重启）/ `bootstrap`（全新集群首台 CP） | `apply`/`bootstrap` 走 `nodes-prod` 审批；**apply 前校验期望 CA 与现网一致，不一致拒绝** |
| `talos-upgrade.yml` | `talosctl upgrade` | 逐台 Talos 升级（官方支持路径；CP 先快照；默认 `--talos-version`，保留节点原 factory host/schematic） | `max-parallel=1` + 逐台审批，失败即停 |
| `talos-upgrade-k8s.yml` | `talosctl upgrade-k8s` | Kubernetes 版本升级（与 Talos 升级分开；`dry_run` 默认 true 只跑官方 `--dry-run`） | 真升级 `nodes-prod` 审批 + `confirm=UPGRADE-K8S-<ver>`；升级前 etcd 快照 |
| `talos-leave.yml` | etcd leave / remove-member / reset | `scope=node` 单节点退役；`scope=cluster` 整集群拆空 | `dry_run` 默认 `true`（只读）；真执行审批 + 精确 confirm |
| （CA 轮换） | `talosctl rotate-ca` | **低频 runbook** [`docs/runbooks/ca-rotation.md`](docs/runbooks/ca-rotation.md) + 配套 `talos-ca-secrets.yml`（把 live CA 同步回 `secrets.enc.yaml`，artifact 不 commit） | 官方；escrow + 一次做完 secrets/GitHub secrets/PR |

入网（CI runner 进 tailnet）调 `link-seek/tailnet@main`（官方 `tailscale/github-action`，ephemeral）；tailnet 设备删除走 `link-seek/tailnet` 的 `delete-device.yml`，不在本仓。

### 只读检查 / 观测 / 入网材料

| workflow | 用途 | 说明 |
|---|---|---|
| `talos-verify.yml` | 全节点配置漂移 dry-run；缺设备报 `INCOMPLETE` | 只读，每 6h + 手动 |
| `talos-node-stats.yml` | 节点 CPU/内存/load 采样 | 只读（`TALOS_READER_CONFIG_B64`） |
| `build-talos-oci-image.yml` | 构建带 tailscale/iscsi 扩展的 OCI ARM64 安装镜像 | 手动，入网材料 |

### 灾备与 break-glass

| workflow | 用途 |
|---|---|
| `restore-drill.yml` | 从 OBS 最新 etcd 快照离线恢复演练 |
| `talos-etcd-backup.yml` | 每 6h：CP `etcd snapshot` → OBS `talos-poc/backup/`（官方灾备实践） |
| `grant-peer-access.yml` | 在 A 内现签 scoped admin（默认 2h、删 SA 即失效） |
| `issue-a-creds-to-b.yml` | 向 ops 签发临时凭据（对外授权） |

break-glass 的正确用法见 [`docs/runbooks/a-self-breakglass.md`](docs/runbooks/a-self-breakglass.md)：
默认身份是只读 SA，需要时现签 scoped admin，用完立刻吊销；**不要把 admin 证书/文件当常驻凭据**。

### 校验

| workflow | 用途 |
|---|---|
| `ci.yml` | **唯一 CI 门禁**（必过 `ci`）：`nodes.yaml` schema + actionlint → TF validate → Talos 配置生成校验 |
| `tf-plan.yml` | 手动 dispatch：Terraform plan 报告（诊断，非门禁） |

本地自检：

```bash
./scripts/verify.sh
```

## 网络

数据面走 KubeSpan（WireGuard，公网 UDP 51820），运维面走 Tailscale：

- KubeSpan MTU `1280`；Flannel VXLAN 手工压到 `1200`，Pod MTU `1150`（双层封装时）。
- tailnet 只做运维/兜底；`poc-cp` 广告 `192.168.1.0/24` 子网路由，供 GitHub runner 在节点尚未入网时完成首次完整配置（路由需在 Tailscale 控制台批准）。详见 PR #212。
- L0/L1 两种 KubeSpan 策略的切换方法保留在 `talos/patches/kubespan-{l0,l1}.yaml`；现行 L1 纯公网端点。

已知链路坑（2026-11 实测，仍然适用）：

- 跨境 UDP 丢包 10–20%（峰值 40%），TCP 可用但吞吐受限；要自动兜底就切 L0。
- OCI 公网 IP 重建后会变，需同步华为 SG 的 `51820/udp` 源地址和 `extraAnnouncedEndpoints`。
- 华为 VPC DNS `100.125.1.250` 落在 `100.64.0.0/10`，节点必须显式配 `223.5.5.5` 并给 Tailscale 加 `--accept-dns=false`。
- Flux 拉 GitHub 在 GFW 下会 TLS 超时；source-controller 设 `GODEBUG=tlsmlkem=0,http2client=0`（已在集群侧配置）。

## 密钥

- 集群 secrets bundle：`talos/secrets.enc.yaml`（SOPS，明文只在 CI Secret / 目标机 `.env`）。
- tailscale authkey：`talos/patches/tailscale-auth.enc.yaml`。
- 云凭据、SWR、GitHub token 一律走 GitHub Secrets，不落仓库、不落镜像。

## 运维手册

```bash
# 集群状态（只读身份）
kubectl get nodes -o wide
kubectl -n flux-system get kustomizations
kubectl get validatingpolicies

# 节点漂移（只读）
gh workflow run talos-verify.yml --repo link-seek/talos-prod
gh workflow run talos-config.yml --repo link-seek/talos-prod -f node=all -f action=dry-run

# 单节点 dry-run（只读）
gh workflow run talos-config.yml --repo link-seek/talos-prod -f node=talos-hw21 -f action=dry-run

# 单节点 apply（审批；官方模式：no-reboot 默认 / try / staged）
gh workflow run talos-config.yml --repo link-seek/talos-prod -f node=talos-hw21 -f action=apply -f apply_mode=no-reboot

# 全新集群首台 CP bootstrap（审批 + confirm）
gh workflow run talos-config.yml --repo link-seek/talos-prod -f node=<cp> -f action=bootstrap -f confirm=BOOTSTRAP-<cp>

# Kubernetes 升级：先 dry-run，再 confirm 真升
gh workflow run talos-upgrade-k8s.yml --repo link-seek/talos-prod -f dry_run=true
gh workflow run talos-upgrade-k8s.yml --repo link-seek/talos-prod -f dry_run=false -f confirm=UPGRADE-K8S-<ver>

# 出网：先 dry-run 看计划，再带 confirm 真执行
gh workflow run talos-leave.yml --repo link-seek/talos-prod -f scope=node -f node=<node> -f dry_run=true
```

现有 runbook：

- [`docs/architecture/lifecycle.md`](docs/architecture/lifecycle.md)（官方 6 类 Talos 动作 / 版本契约 / 入网边界 / 凭据）
- [`docs/runbooks/ca-rotation.md`](docs/runbooks/ca-rotation.md)（CA 轮换：官方 rotate-ca + `talos-ca-secrets` 同步）
- [`docs/runbooks/a-self-breakglass.md`](docs/runbooks/a-self-breakglass.md)
- [`docs/runbooks/node-rebuild.md`](docs/runbooks/node-rebuild.md)
- [`docs/runbooks/rebuild-official.md`](docs/runbooks/rebuild-official.md)（节点层拆建；建集群走 `k8s-platform/clusters/prod`）
- [`docs/runbooks/node-upgrade-stuck-rebooting.md`](docs/runbooks/node-upgrade-stuck-rebooting.md)（升级卡 `stage=rebooting`：Longhorn iSCSI 卸载死锁的判定与恢复）
- [`docs/runbooks/ies-no-egress.md`](docs/runbooks/ies-no-egress.md)（无公网 IP 且 VPC 无 NAT 网关时 Talos 能验/不能验什么）
- [`docs/runbooks/infisical-coldstart.md`](docs/runbooks/infisical-coldstart.md)、[`infisical-g6-retire.md`](docs/runbooks/infisical-g6-retire.md)、[`infisical-restore-drill.md`](docs/runbooks/infisical-restore-drill.md)（平台密钥管理配套）

## 原则

1. **单一真源**：节点只改 `nodes.yaml`，应用只改各自应用仓，pin 只留一处。
2. **底层少变、每次抠细**：机器配置只通过带快照、dry-run、try 回滚、逐台批准的流程动。
3. **漂移要能被发现**：`talos-verify` 部分失败也出报告（`INCOMPLETE`），不因一台缺失全线静默。
