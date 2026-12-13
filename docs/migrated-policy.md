# 已迁移文件：迁移已完成（2026-12-13 收尾）

历史上来本仓曾保留一份 `apps/`、`addons/`、`clusters/poc/` 和策略检查脚本的副本，
用于 `policy-check.yml` / `scripts/verify.sh` 本地跑通。2026-12 起这些内容全部迁到
[`link-seek/k8s-platform`](https://github.com/link-seek/k8s-platform)，本仓副本已删除。

**现状：本仓已没有任何“双份真源”。** 下表只作考古记录：

| 曾经的副本 | 现行真源（k8s-platform） |
|---|---|
| `apps/kyverno-policy.yaml` | `clusters/prod/policy/`（Kyverno CEL 策略） |
| `policy/kyverno/test-{good,bad}.yaml` | `clusters/prod/policy/`（策略测试） |
| `policy/check_manifests.py` | `policy-check.yml`（PR 阶段校验） |
| `policy/k8s/ai-triage-rbac.yaml` | `clusters/prod/` 内的 RBAC 清单 |
| `scripts/omnara_cross_cluster_validate.py` | `scripts/`（k8s-platform 侧） |
| `clusters/poc/`、`apps/`、`addons/` | k8s-platform 的 `clusters/prod/` + 各应用仓 |

本仓现在只保留：

- `agent/` 及其单测（`policy-check.yml` 仍在跑）；
- `talos/check_nodes.py`（`nodes.yaml` schema 校验）；
- `scripts/verify.sh`（上述本地检查的一键入口）。

删除条件已满足：`policy-check.yml` 与 `scripts/verify.sh` 已不再依赖任何已迁走的副本。
若未来再出现“同一规则在本仓和 k8s-platform 各写一份”，按漂移处理：删副本，留单一真源。
