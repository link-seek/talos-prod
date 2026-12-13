# scripts/

仓库级运维与 CI 入口。Talos 专属 CLI 已归到 [`talos/scripts/`](../talos/scripts/README.md)，这里只保留跨层/仓库级的脚本。

| 脚本 | 用途 |
|---|---|
| `verify.sh` | 本地确定性自检（不需要集群/模型）：节点清单、agent 单测/selftest |

## 约定

- 除 `verify.sh` 外，默认在**仓库根目录**执行。
- 不在脚本里硬编码 tailnet IP；Talos 相关解析用 `talos/scripts/talnet-ip.py` / `talnet-targets.py`。
- 涉及 Talos API 时：`-e` 用可达 endpoint（tailnet），`-n` 用节点私网 IP，避免华为 VPC 的 EIP hairpin。
- 密钥只从环境变量 / SOPS 读取，不落脚本。
