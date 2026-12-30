# 仓库目录设计（机器层）

本仓 = A 集群的**机器层 + 底座安全 + 灾备/凭据**。应用清单、Flux 根、addon 都在
[`link-seek/k8s-platform`](https://github.com/link-seek/k8s-platform)，
ops 集群在 [`link-seek/talos-ops`](https://github.com/link-seek/talos-ops)。
判据：**改它需要动节点/Talos 才放本仓；只改 Kubernetes 对象就去 k8s-platform 或应用仓。**

## 目标树

```text
.
├── .github/workflows/     CI/CD 入口（只编排，逻辑落 scripts/ 或 talos/scripts/）
├── talos/                 节点层
│   ├── version            Talos 版本
│   ├── schematic.yaml     安装镜像扩展（tailscale / iscsi-tools）
│   ├── nodes.yaml         节点身份唯一真源（角色/内网/公网/安装盘/tailnet 名）
│   ├── patches/           common、per-role、per-node patch
│   ├── secrets.enc.yaml   集群 secrets bundle（SOPS）
│   └── scripts/           gen-configs / talnet-* / node_stats
├── infra/terraform/       云资源 import/plan
├── scripts/               仓库级 CLI：verify.sh
└── docs/                  架构、runbook、按日期归档的交付记录
    ├── architecture/      repo-layout
    ├── design/            设计记录
    └── runbooks/          可照着执行的操作手册
```

## 目录职责

| 目录 | 放什么 | 不放什么 |
|---|---|---|
| `talos/` | 版本、schematic、`nodes.yaml`、patch、SOPS 密文 | 渲染后的 `out/*.yaml`、明文私钥 |
| `talos/scripts/` | Talos CLI：配置生成、tailnet 解析、节点统计 | 业务 manifest、明文密钥 |
| `infra/terraform/` | 云资源 import/plan | K8s 运行时对象 |
| `scripts/` | 仓库级 `verify.sh` | Talos 专属脚本（放 `talos/scripts/`） |
| `docs/` | 架构、runbook、按日期归档的历史记录 | 运行产物 |

## 命名与路径约定

- **节点**：只改 `talos/nodes.yaml`；每台节点必须有 `talos/patches/nodes/<name>.yaml`，否则 `gen-configs.sh` 会失败。
- **Talos CLI** 统一放 `talos/scripts/`，默认在仓库根执行，不硬编码 tailnet IP。
- **密钥** 一律 `*.enc.yaml`，由 SOPS 加密；明文只存在于 CI Secret 或目标机 `.env`。
- **渲染产物** `out/` 已在 `.gitignore` 中忽略，不提交。
- **历史文档**：`docs/*-2026-*.md`、`docs/gitops-rollout.md` 是带日期的交付记录，只作考古；现行事实以 README + `nodes.yaml` + k8s-platform 为准。

## 入口

- 本地自检：`./scripts/verify.sh`
- 配置生成：`SOPS_AGE_KEY_FILE=<age.key> ./talos/scripts/gen-configs.sh`
- 漂移检查：`talos-verify` workflow（定时 + 手动）
- 配置/引导：`talos-config` workflow（dry-run / apply 官方模式 / bootstrap；`nodes-prod` 审批）
- Talos 升级：`talos-upgrade` workflow（etcd 快照 + 逐台批准，官方 `--talos-version`）
- Kubernetes 升级：`talos-upgrade-k8s` workflow（官方 upgrade-k8s；先 dry-run，真升审批+confirm）
- 出网/退役：`talos-leave` workflow（`scope=node|cluster`，默认 dry-run）
- CA 轮换：`docs/runbooks/ca-rotation.md`（官方 rotate-ca）+ `talos-ca-secrets` 同步 secrets
- 灾备：`talos-etcd-backup`（每 6h 快照→OBS）+ `restore-drill`（离线恢复演练）
- 生命周期总览：`docs/architecture/lifecycle.md`（入网/tailnet 设备删除归 `link-seek/tailnet`）
- 应用交付：不在本仓；`k8s-platform` 的 catalog 指向各应用仓发布的 OCI 制品，Flux 对账。

## 何时再拆/再迁

只有当出现以下情况才动目录，并同步改 workflow 的 `paths` 与文档：

1. `talos/scripts/` 超过 ~20 个文件；
2. 新增第二个集群（需要 `clusters/<env>/` 或独立仓）；
3. 云资源从 terraform import 转为长期托管（`infra/` 需要分层）。

在此之前保持路径稳定，优先补文档和门禁，不为“好看”打断现有流水线。
