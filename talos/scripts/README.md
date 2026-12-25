# talos/scripts/

Talos 节点层的 CLI。默认在**仓库根目录**执行；它们读取 `talos/nodes.yaml`，不硬编码 tailnet IP。

| 脚本 | 用途 |
|---|---|
| `gen-configs.sh` | 官方 `talosctl gen config` 薄封装：解密 SOPS → 生成 `out/<node>.yaml` + `out/talosconfig` |
| `talnet-ip.py` | 解析单节点当前 tailnet IP（online/新设备优先） |
| `talnet-targets.py` | 解析全部节点为 `name<TAB>ip` TSV，供 `talos-verify` 批量 dry-run |
| `node_stats.py` | 只读采集节点 CPU / 内存用量（`os:reader` 即可） |
| `bootstrap-aiops.sh` | 一次性准备 AI triage 的只读身份（RBAC + reader/scoped kubeconfig） |
| `sync-oci-endpoint.sh` | OCI 公网 IP 变化后同步 KubeSpan endpoint / 华为 SG 入站规则 |

约定见 [`scripts/README.md`](../../scripts/README.md)：`-e` 用 tailnet endpoint，`-n` 用节点私网 IP，避免 EIP hairpin。
