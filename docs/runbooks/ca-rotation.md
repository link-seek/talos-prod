# Talos / Kubernetes CA 轮换（官方流程 + 本仓配套）

> 官方立场：**root CA 几乎不需要轮换**——只在怀疑私钥泄露、要撤销泄露的 `talosconfig`/`kubeconfig`、或约 10 年一次时才做。日常别动。
> 官方文档：<https://docs.siderolabs.com/talos/v1.14/security/ca-rotation>

## 0. 前置

- admin `talosconfig`（`TALOSCONFIG_B64` 或本地、含 `os:admin`）；能连各 CP。
- 已经做过 etcd 快照并异地保存。
- 一个**不在 Git** 的 escrow 位置（如运维机持久盘），存轮换前后的材料。
- 明确目标：只转 Talos API CA（`--talos=true --kubernetes=false`）、只转 K8s CA（`--talos=false --kubernetes=true`）、还是两者。

## 1. dry-run（先在本地/受控环境，不在 CI 日志里贴输出）

```bash
talosctl -n <CP_IP> rotate-ca --dry-run=true --talos=true --kubernetes=false
```

官方提示：输出会包含新 CA 的**证书和私钥**，要安全保存（escrow），不要贴进 issue/日志。

## 2. 正式轮换

```bash
talosctl -n <CP_IP> rotate-ca --dry-run=false --talos=true --kubernetes=false
```

- 命令会把新的客户端 `talosconfig` 写到当前目录；`talosctl config merge ./talosconfig` 合并到本地。
- 轮换过程会自动完成“加 accepted → 换 issuing → 刷新证书 → 移除旧 CA”，中途可重跑续做。
- Kubernetes CA 轮换（`--kubernetes=true`）会重启控制面组件，pods 可能需手动重启；`kubeconfig` 用 `talosctl kubeconfig` 重新生成。

## 3. 同步仓库与 GitHub secrets（轮换当天必须一次做完）

1. **`talos/secrets.enc.yaml`**（配置生成用）：dispatch `talos-ca-secrets.yml`
   - 输入 `source_node`（任一 CP，默认 `talos-hw21`）；
   - 它会读 live `machine.ca`，只替换 `certs.os.crt/key`，用 SOPS 重加密并校验“无其他字段变化”，产物为 artifact（密文）；
   - 下载 artifact → 开 PR → `ci` 通过后合并。
2. **GitHub repo secrets**（`gh secret set`）：
   - `TALOSCONFIG_B64`：新的 admin talosconfig（轮换命令产物）
   - `TALOS_READER_CONFIG_B64`：用新 admin 生成 reader：`talosctl -n <cp> config new ./reader --roles os:reader --crt-ttl 720h`
   - 若轮换了 Kubernetes CA：`KUBECONFIG_B64` 用新的 `talosctl kubeconfig` 重设
3. **escrow（ops-oc 持久盘，不进 Git/镜像）**：
   - 轮换前的 `talosconfig`/`kubeconfig`/CP machine config/etcd 快照；
   - 轮换后新的 `talosconfig`（含新 CA 私钥）与 CA 证书。
4. **验证**：
   - `talos-config action=dry-run node=<node>`：CA 不应再出现在 diff；
   - `talos-verify` 定时/手动通过；
   - `talos-upgrade` 前也确认 CA 护栏通过（apply 会拒绝 CA 不一致）。

## 4. 回滚（异常时）

官方：自动化轮换可中断/重跑；若必须回到旧 CA，需用 escrow 的旧 `machine config`/etcd 快照按官方 CA rotation 的手动步骤反向恢复，风险高——所以前置快照和 escrow 必须齐全。

## 2026-12-11 的教训

- 当时只更新了现网节点 + GitHub secrets + escrow，**漏了 `talos/secrets.enc.yaml`**，导致 `gen-configs` 产出的配置带旧 CA，`talos-verify` 红了两周多。
- 本次修复：用 `talos-ca-secrets.yml` 的同款流程替换 `certs.os`（只改该字段，cluster.id/secret、token、etcd/k8s 证书均未变），`talos-config dry-run` 已确认 CA 差异消失。

## 轮换记录

### 2026-12-30（机器 CA 轮换，K8s CA 未动）

- 起因：2026-12 之前的 Actions 日志在 `apply-config --dry-run` diff 中泄露过机器 CA 私钥（当时未脱敏；现已由 `scripts/redact-diff.sh` 打码）。
- 范围：`talosctl rotate-ca --dry-run=false --talos=true --kubernetes=false`（K8s CA 保持不动 → 控制面无需重启、kubeconfig 不失效）。
- 前置：`talos-poc/backup/etcd-20261230T144320Z.db`；escrow `/root/.local/share/opencode/escrow/ca-rotate-20261230/`（旧 talosconfig、旧 kubeconfig、hw21 machineconfig、本地 etcd 快照）。
- 结果：7/7 节点 `Verifying connectivity with new PKI: OK`；旧 talosconfig 被拒（`x509: certificate signed by unknown authority`）。
- 同步：repo secrets `TALOSCONFIG_B64` / `TALOS_READER_CONFIG_B64`（**base64 编码后**，`gh secret set` 不自动编码，第一次跑因此失败）；`talos/secrets.enc.yaml` 由 `talos-ca-secrets` 同步（PR #362）。
- 验证：`talos-config dry-run` 7/7 `No changes`（CA 不再出现差异）；`talos-verify` 7/7 OK；etcd 三成员 HEALTHY、K8s 旧 kubeconfig 仍可读（证明 K8s CA 未被牵动）。
- 注意：轮换后所有本地脚本/CI 用的 talosconfig 必须换成新的，否则立刻连不上。
