# Infisical 恢复演练（季度手动）

不再有自动化演练流水线。每季度手动跑一次，确认“GitHub blob 真的能还原”。结果贴到 issue #227 的对应季度评论。

## 演练 A：空实例还原（最快，15 分钟）

在 GitHub 临时 runner 或本机 docker 里起一个全新 Infisical（不碰生产）：

1. 起 postgres + redis + infisical（镜像用 `k8s-platform` 里 pin 的 digest）
2. `bootstrap`（admin）→ 建 project `dr-selftest`
3. 从 environment secret 取 blob 里任意一段，用 `ci/write_values.py` 逻辑写入（`PROJECT_SLUG=<slug>`）
4. 回读：每个 key 的 sha256 与原值一致 → 记 `MATCH`

验收点：**只用 GitHub environment secret 里的 blob，就能在新库里得到同样的值**。

## 演练 B：真集群冷启动（半年，或大变更后）

按 `docs/runbooks/infisical-coldstart.md` 的 `stage=plan`（只读）确认判定为 `READY`，不实际执行 write。
若要完整演练，需另起一个临时 namespace/临时集群，禁止在生产 `infisical` ns 上重跑 `seed-root`/`bootstrap`。

## 通过标准

- 演练 A：`readback: MATCH`、`WRITE_OK`
- `write_values -f project_slug=all -f dry_run=true`：`added=0 changed=0 removed=0`（说明 blob 与运行时一致）
- 两类结果都写进 issue，失败则先修 blob 再谈恢复能力
