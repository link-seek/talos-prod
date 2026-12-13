# A 集群（prod）机器层仓库

本仓只管 **Talos 机器层 + 底座安全 + 灾备/凭据**，不承载业务清单，也不做 Flux 根：

| 层 | 真源仓 | 内容 |
|---|---|---|
| 机器层（本仓） | `link-seek/talos-prod` | 节点声明、machine config、升级/灾备、break-glass、AI triage |
| 平台与交付层 | `link-seek/k8s-platform` | Flux 根、addon、应用 catalog（Go/ERPNext/Cognee 各自由独立仓发布） |
| ops 集群（B） | `link-seek/talos-ops` | 冷备维护台，正常运维不依赖 |

**边界**：应用 Deployment/Service 一律不进本仓；节点层变更只走 `talos-apply` / `talos-upgrade` 等带审批门的 workflow，不手工改线上节点。

## 集群现状（2026-12）

- Kubernetes `v1.37.1`，Talos `v1.14.7`，单集群跨云（华为云 cn-north-9 + OCI Tokyo + 阿里云深圳）。
- 3 个 control-plane 已满足 etcd 法定人数（3 节点），日常发布由 Flux 对账 `k8s-platform` 的 OCI 制品。

| 节点 | 角色 | 位置 / 架构 | 内网 | tailnet 名 | 备注 |
|---|---|---|---|---|---|
| `host-192-168-1-76` | control-plane | 华为云 cn-north-9 / amd64 | `192.168.1.76` | `talos-poc-cp` | 集群 endpoint `https://192.168.1.76:6443`；兼 tailnet 子网路由 |
| `talos-hw21` | control-plane | 华为云 cn-north-9 / amd64 | `192.168.1.21` | `talos-hw21` | |
| `talos-hw41` | control-plane | 华为云 cn-north-9 / amd64 | `192.168.1.41` | `talos-hw41` | 2026-12-08 重装后入网链路待修（见 PR #212） |
| `talos-nh6-3nd` | worker | OCI Tokyo / amd64 | `10.0.0.248` | `talos-poc-worker` | edge/出口层，`dedicated=egress:NoSchedule` |
| `talos-edk-lpt` | worker | OCI Tokyo / arm64 | `10.0.0.166` | `talos-edk-lpt` | |
| `talos-dxp-hrb` | worker | OCI Tokyo / arm64 | `10.0.0.68` | `talos-dxp-hrb` | |
| `talos-ali-sz` | worker | 阿里云深圳 / amd64 | `172.30.185.26` | `talos-ali-sz` | 已在跑；声明补录在 PR #213（合入前 `nodes.yaml` 仍是 6 台） |

节点身份唯一真源是 [`talos/nodes.yaml`](talos/nodes.yaml)；表格只是便于阅读的快照，改节点先改 `nodes.yaml`。

## 目录

```
talos/                 节点层：version / schematic / nodes.yaml / patches / SOPS secrets
talos/scripts/         gen-configs / talnet-* / node_stats / bootstrap-aiops 等节点 CLI
agent/                 AI triage / propose（只读诊断 + 提案，无集群写权限）
policy/                Kyverno 规则在 k8s-platform；本目录只剩 agent 的包入口
infra/terraform/       云资源 import/plan
scripts/               仓库级 verify.sh（本地确定性自检）
docs/                  架构、runbook、按日期归档的交付记录
.github/workflows/     全部入口（逻辑落 scripts/ 或 talos/scripts/）
```

完整的目录边界与命名约定见 [`docs/architecture/repo-layout.md`](docs/architecture/repo-layout.md)。
`docs/` 下带日期的文档（如 `gitops-rollout.md`、`a-cluster-remediation-2026-12-08.md`）是历史记录，
描述当时的两节点 POC；**现行事实以本 README、`nodes.yaml` 和 k8s-platform 为准**。

## 工作流入口

### 节点配置与升级（只通过 workflow 动节点）

| workflow | 用途 | 安全门 |
|---|---|---|
| `talos-verify.yml` | 全节点配置漂移 dry-run；缺设备时报 `INCOMPLETE` 而不是整条失败 | 只读，定时 + 手动 |
| `talos-apply.yml` | 单节点应用完整配置 | `nodes-prod` 人工批准；默认 dry-run，`try` 模式自带回滚 |
| `talos-upgrade.yml` | 逐台升级 Talos | 每台升级前 etcd 快照，`max-parallel=1`，逐台人工批准，失败即停 |
| `talos-config-check.yml` | 渲染配置的静态检查 | 只读 |
| `talos-node-stats.yml` / `verify-talos-nodes.yml` | 节点只读采集 / 复核 | 只读 |
| `build-talos-oci-image.yml` | 构建带 tailscale/iscsi 扩展的 Talos 安装镜像 | 手动 |

### 灾备与 break-glass

| workflow | 用途 |
|---|---|
| `restore-drill.yml` | 从备份重建节点的演练 |
| `talos-rebuild.yml` | **已停用**（引用已迁走的 `clusters/poc` 路径，触发即 fail-fast；重写前不要用） |
| `talos-teardown.yml` | 拆除/重建前清理（破坏性，人工批准） |
| `grant-peer-access.yml` | 在 A 内现签 scoped admin（默认 2h、删 SA 即失效） |
| `issue-a-creds-to-b.yml` | 向 ops 签发临时凭据（对外授权） |

break-glass 的正确用法见 [`docs/runbooks/a-self-breakglass.md`](docs/runbooks/a-self-breakglass.md)：
默认身份是只读 SA，需要时现签 scoped admin，用完立刻吊销；**不要把 admin 证书/文件当常驻凭据**。

### AI 运维与校验

| workflow | 用途 |
|---|---|
| `ai-triage.yml` | issue 标签 `ai-triage` → 只读排障 → 结构化根因 |
| `ai-propose.yml` | 标签 `ai-propose` → 最小 diff + 路径白名单 → PR（零集群权限） |
| `ai-eval.yml` | selftest（默认零成本）；手动可勾选真实模型 |
| `bootstrap-aiops.yml` | 一次性创建 AI triage 的只读身份 |
| `policy-check.yml` | PR 阶段：agent 单测、`nodes.yaml` schema、eval selftest、actionlint |
| `tf-plan.yml` / `tf-validate.yml` | Terraform plan / validate |

本地自检（不需要集群和模型）：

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

# 节点漂移（GitHub Actions，不在节点上手工跑）
gh workflow run talos-verify.yml --repo link-seek/talos-prod

# 单节点 dry-run / try apply（需 nodes-prod 审批）
gh workflow run talos-apply.yml --repo link-seek/talos-prod -f node=talos-hw41 -f mode=dry-run
```

现有 runbook：

- [`docs/runbooks/a-self-breakglass.md`](docs/runbooks/a-self-breakglass.md)
- [`docs/runbooks/node-rebuild.md`](docs/runbooks/node-rebuild.md)
- [`docs/runbooks/rebuild-official.md`](docs/runbooks/rebuild-official.md)（其中 `talos-rebuild.yml` 已停用，见横幅）

## 原则

1. **单一真源**：节点只改 `nodes.yaml`，应用只改各自应用仓，pin 只留一处。
2. **底层少变、每次抠细**：机器配置只通过带快照、dry-run、try 回滚、逐台批准的流程动。
3. **漂移要能被发现**：`talos-verify` 部分失败也出报告（`INCOMPLETE`），不因一台缺失全线静默。
