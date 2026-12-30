# 运维容器清单与凭据归属（2026-12-08）

> 本文回答一个关键问题：**哪些容器持有对端集群的什么级别凭据**，以及如何轮换/撤销。

## 1. 当前持有关系

| 容器 | 所在 | 持有凭据 | 级别 | 用途 |
|---|---|---|---|---|
| `opencode`（`opencode-xieyucheng` ns） | A 集群 | `b-kubeconfig` | B **admin** | 运维 B：查/改 Deployment、存储、tailscale |
| 同上 | A 集群 | `b-talosconfig` | B **admin**（os:admin） | 运维 B：etcd、节点 reset、apply-config |
| `ops-oc`（`ops-oc` ns） | B 集群 | 无（SA `ops-oc:default`，无 RBAC） | — | 维护台本体（当前无日常权限，见 #182） |

**方向**：A 持有 B 的 admin（A 修 B），而不是 B 持有 A 的 admin。B 侧仅在救援时临时获取 A 凭据。

## 2. 凭据如何注入（声明式）

`apps-adopted/opencode/deployment.yaml`（Git 管理）里：

```yaml
env:
  - {name: KUBECONFIG,     value: /root/.kube/config}
  - {name: KUBECONFIG_DATA, valueFrom: {secretKeyRef: {name: b-kubeconfig,   key: kubeconfig}}}
  - {name: TALOSCONFIG,    value: /root/.talos/config}
  - {name: TALOSCONFIG_DATA, valueFrom: {secretKeyRef: {name: b-talosconfig, key: talosconfig}}}
```

- **env 注入**（按要求），由 initContainer 物化成文件；
- initContainer 会**把 endpoint 改写成 LAN 地址**（`https://192.168.1.69:6443` / `- 192.168.1.69`），因为 A→B 的 LAN 是唯一稳定通路；
- Secret 由 `grant-peer-access` workflow 从 GH Secrets 落盘，**可重复执行**（轮换）与**可撤销**。

## 3. 轮换与撤销

```bash
# 轮换（B 凭据变更后重跑，会更新 Secret 与 Deployment）
gh workflow run grant-peer-access -R link-seek/talos-poc \
  -f target=a-opencode -f scope=admin -f mount=false

# 撤销（删 Secret；下次 rollout 后容器内不再有凭据）
gh workflow run grant-peer-access -R link-seek/talos-poc \
  -f target=a-opencode -f revoke=true
```

## 4. 已知缺口

| 缺口 | 影响 | 处理 |
|---|---|---|
| ~~`talosctl` 二进制不在镜像内~~ **已解决（2026-12-09）** | 有 talosconfig 但无法执行 Talos 操作 | 已烘入 `opencode-tools-bin`（`ARG TALOSCTL_VERSION=1.14.9`（2026-12-30 由 1.14.7 提升，对齐 A 集群 Talos v1.14.9；镜像随下次 `bake-tools` 发版生效，digest pin 在维护窗口更新）），随 initContainer 进 PATH；digest pin 在 `apps-adopted/opencode/deployment.yaml` |
| 该容器同时是日常 tools 容器 | 跑第三方代码时可能接触 B admin | 已加注 `ops.link-seek/role=ops-container` 与 `holds`；建议后续拆成独立 ops 容器 |

## 5. 审批与审计

- 授权动作记录在 workflow run 日志（含客户端证书 SHA256 指纹，不含内容）；
- Deployment 注解里写明 `granted-by` / `revoke` / `doc`，便于审计追溯。

---
关联：#182（B 维护台重启问题）、#174（存储与可用性路线图）。
