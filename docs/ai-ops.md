# AI 运维半边（只读诊断 + PR 提案）

> 状态：P0/P1/P2 已落地（代码 + CI + 策略 + 评测骨架），P3 需要集群侧 secrets 后开跑。
> 设计原则：**Agent 是诊断者和提案者，不是操作者。**

## 1. 为什么是两段式

一次性 imperative 操作没有机器可读的上下文；声明式把"应该是什么样"外化成
`talos/` + `apps/`，reconcile 负责收敛。AI 只需要做两件事：

1. **读**：对着只读工具面定位根因（triage）；
2. **写**：产出 diff，走 PR + 闸门（propose）。

集群写操作永远由 `talos-apply` / `talos-upgrade` / Flux 执行，且 `talos-upgrade`
现在要求 GitHub Environment `nodes-prod` 的人工批准。

## 2. 架构

```
issue label=ai-triage
        │
        ▼
┌──────────────────────────────────────────────┐
│ Job A triage（只读）                          │
│ OpenCode/自研 loop + MCP(talos os:reader,    │
│ k8s view, flux ro)                           │
│ 输出 schema JSON，base64 藏在评论里           │
└──────────────────────────────────────────────┘
        │ 人工确认 → label=ai-propose
        ▼
┌──────────────────────────────────────────────┐
│ Job B propose（零集群权限）                   │
│ 只读 triage JSON → LLM 出 diff → 路径白名单   │
│ → git apply --check → 仓内校验 → PR           │
└──────────────────────────────────────────────┘
        │ CI: policy-check + 人工 review
        ▼
   merge → artifact-push → Flux
        │
        ▼
┌──────────────────────────────────────────────┐
│ Job C apply/upgrade（admin，人工闸门）        │
│ etcd snapshot → 逐台（matrix max-parallel=1） │
│ health 失败即停，不吞错                       │
└──────────────────────────────────────────────┘
```

## 3. 组件

| 能力 | 组件 | 位置 |
|---|---|---|
| 只读工具面 | `talosctl` / `kubectl` / `flux`，经 `profiles.yaml` 白名单 | `agent/mcp/` |
| MCP server | 自研 stdio server（零依赖，工具面可审计） | `agent/mcp/readonly_mcp.py` |
| 命令执行 | 参数正则 + enum + 无 shell + 输出截断 | `agent/commands.py` |
| 诊断 | LLM loop，最多 8 步，结构化输出 | `agent/triage.py` |
| 提案 | diff + 路径白名单 + `git apply --check` + 仓内校验 | `agent/propose.py` |
| 契约 | 手写校验（零依赖），JSON Schema 文档 | `agent/schema.py` |
| LLM 客户端 | OpenAI-compatible，指向 LiteLLM 网关 | `agent/llm.py` |
| 运行时策略 | Kyverno 1.20 CEL，6 条 | `apps/kyverno-policy.yaml` |
| PR 闸门 | 离线策略检查（与 Kyverno 同规则） | `policy/check_manifests.py` |
| 节点声明校验 | 字段/角色/IP/CIDR/唯一性 | `talos/check_nodes.py` |
| 评测 | Kind + 5 个故障场景 + 关键词打分 | `agent/eval/` |
| 审计 | Actions artifact + PR + issue 评论 | — |

## 4. 身份与密钥

| Secret / Var | 权限 | 用途 | 轮换 |
|---|---|---|---|
| `TALOS_READER_CONFIG_B64` | Talos `os:reader` | triage 只读 | 30 天 |
| `KUBECONFIG_B64` | SA `ai-triage` + `ai-triage-readonly` | triage 只读 | 90 天 |
| `LITELLM_BASE_URL` / `LITELLM_API_KEY` | 网关 | 模型调用（首选） | 按网关 |
| `OPENCODE_API_KEY` | OpenCode 推理 API | 网关不可达时的 fallback（org secret） | 按 org |
| `AGENT_MODEL`（var） | — | 模型名 | — |
| `TALOSCONFIG_B64` | `os:admin` | 仅 upgrade/apply | 已有 |
| `TS_API_KEY` | Tailscale | 临时入网 | 已有 |

生成只读 Talos 凭证：

```bash
talosctl -n <cp> config new ./reader --roles os:reader --crt-ttl 720h
base64 -w0 reader | gh secret set TALOS_READER_CONFIG_B64 -R link-seek/talos-poc
```

或者直接用脚本一次做完 Talos + K8s 两个只读身份：

```bash
./talos/scripts/bootstrap-aiops.sh
```

K8s 只读身份（**手工 apply，不进 Flux**，避免 AI 自我授权）：

```bash
kubectl apply -f policy/k8s/ai-triage-rbac.yaml
kubectl -n ai-ops create token ai-triage --duration=2160h > /tmp/token
# 用该 token 生成 kubeconfig，base64 后写入 KUBECONFIG_B64
```

## 5. 运行手册

### 5.1 触发诊断

1. 新建 issue，描述现象；
2. 打 label `ai-triage`；
3. 等评论（含根因、置信度、证据、建议文件）；
4. 不接受就关掉，接受就打 `ai-propose`。

无集群/模型时验证链路：

```bash
gh workflow run ai-triage.yml -f issue=<N> -f dry_run=true
```

### 5.1.1 资源巡检（只读）

不依赖 metrics-server / CES Agent：临时 tailnet 节点 + `os:reader`，
两次读 `cpustats.perf.talos.dev` 求差分（逐核），内存取 `talosctl memory`。
该资源每 30s 刷新一次，所以采样窗口必须 ≥30s，否则差分为 0。

> `os:reader` 不能 `talosctl read /proc/stat`（RBAC 只许 list 文件、不许读内容），
> 所以走 COSI 的 `cpustats` 资源；这条路径对 reader 合法。

```bash
gh workflow run talos-node-stats.yml -f node=all -f interval=30
```

输出在 run summary：每节点 CPU 占用（采样窗口内）、每核占用、load、内存；
只读，无需 `nodes-prod` 审批。

### 5.2 提案

打 `ai-propose` → 生成 `ai/propose-<issue>-<ts>` 分支 + PR。
PR 必须过：

- `policy-check`（6 条策略 + nodes schema + 单测）；
- 人工 review；
- 合并后 `artifact-push` → Flux。

### 5.3 执行（人工）

`talos-upgrade` 的 matrix 每台一个 deployment，`environment: nodes-prod`
要求 reviewer 批准；任何一台 `health` 失败立即停。

首次启用前必须创建环境并加 reviewer（脚本/手工均可）：

```bash
gh api -X PUT repos/link-seek/talos-poc/environments/nodes-prod \
  -f 'reviewers[][type]=User' -F 'reviewers[][id]=<your-user-id>'
```

## 6. 闸门清单（与代码一一对应）

| # | 规则 | 运行时 | PR 阶段 |
|---|---|---|---|
| 1 | 禁 privileged | `disallow-privileged` | `check_manifests.py` |
| 2 | 禁 hostNetwork/PID/IPC | `disallow-host-namespaces` | 同上 |
| 3 | 禁 hostPath | `disallow-host-path` | 同上 |
| 4 | 必填 requests/limits | `require-resources` | 同上 |
| 5 | 禁 `:latest` | `disallow-latest-tag` | 同上 |
| 6 | 镜像仓库白名单 | `restrict-image-registries` | 同上 |
| 7 | 节点声明自洽 | — | `talos/check_nodes.py` |
| 8 | 升级失败即停 | — | `talos-upgrade.yml` |
| 9 | 提案不碰 `.github/`/`agent/` | — | `propose.py` 路径白名单 |
| 10 | 提案零集群权限 | — | `propose.py` 环境守卫 |

`policy-check` 还会用 Kyverno CLI v1.20.0 对 `policy/kyverno/test-good.yaml` /
`test-bad.yaml` 做冒烟：合规样本必须全 pass，违规样本必须被拒。

## 7. 评测

```bash
python3 agent/eval/eval.py --selftest      # CI 每次跑
python3 agent/eval/eval.py --list
```

场景：ImagePullBackOff / CrashLoopBackOff / readiness 探针错 / Pending 不可调度 /
Service selector 不匹配。真跑模型：`gh workflow run ai-eval.yml -f kind=true`
（需要 `LITELLM_*`）。

## 8. 已知限制

- Talos 的 RBAC 粒度只有 `os:reader`/`os:admin` 等少数角色；细粒度靠
  `profiles.yaml` 的工具白名单，不靠 Talos。
- `talos-upgrade` 的 matrix 审批是否每台都弹窗取决于 GitHub Environment
  的策略；至少有一次人工闸门 + 失败即停。
- propose 的 diff 质量取决于模型；闸门只保证"不越权、不破坏声明结构"，
  不保证"业务正确"。所以 PR 必须人看。
- triage 的集群输出是不可信输入，已按"数据而非指令"处理，但 prompt
  injection 没有 100% 解法；所以写权限被物理隔离到另一个 job。
- `talos-poc` 是 public：triage 评论会公开。已做 secret 正则脱敏、并从工具面
  移除 `configmaps`；生产环境应改为私有 issue 或 workflow artifact 传递。
- 2 节点 POC 的"渐进"退化为"逐台"；3 节点以上再谈 canary。

## 9. 与社区对照

- 只读优先、写操作走 PR：HolmesGPT / k8sgpt / Flux agent-skills 的共同做法。
- 工具面用 MCP：Flux MCP、Argo CD MCP、Talos MCP 生态一致；本仓自研
  是为了把工具白名单压到最小、零供应链。
- 策略在模型之外：Kyverno/OPA + dry-run，不靠 prompt。
- Agent 隔离：未来上 `kubernetes-sigs/agent-sandbox`；当前用 ephemeral
  GitHub runner 已达到"一次性、无长驻凭证"。
- 评测：ITBench 式故障注入，只在临时集群跑。

## 10. 验证记录

### 2026-11-29 Kind 端到端评测（真实模型）

命令：`gh workflow run ai-eval.yml -f kind=true`

| 场景 | 分数 | 结果 |
|---|---|---|
| crashloop-backoff | 1.000 | pass |
| image-pull-backoff | 1.000 | pass |
| pending-unschedulable | 1.000 | pass |
| readiness-probe-fail | 0.667 | pass |
| service-no-endpoints | 1.000 | pass |

链路：Kind 临时集群 → 注入故障 → `agent/triage.py` 真实调用 OpenCode Go
（当时 `beam-free`；当前统一 `deepseek-v4.1-flash-eco`）→ 只读 kubectl 工具 → schema 校验 → 关键词打分。5/5 通过。

模型接入注意：Chat 轨已统一到 OpenDesign 上游（`amr-link`）的
`deepseek-v4.1-flash-eco`；模型/base 由 org 变量 `OPENCODE_MODEL` 提供，`agent/llm.py`
会取 `apiId`（`cli` 去掉 `provider/` 前缀）。Go 入口才需要 `x-opencode-session`。

### 2026-11-29 真实 POC 集群（issue #43）

- 触发：issue 打 `ai-triage` 标签（workflow_dispatch 亦可）
- 结果：两节点 Ready；`demo-web` / `edge-oci` 1/1 Running；Flux `Kustomization talos-poc` Ready
- 工具：`k8s__get` / `k8s__get_ns` / `flux__get` / `talos__health` / `talos__etcd_status` / `talos__services`
- 结论：`talos health` 在「单控制面 + worker 不跑 etcd」拓扑下会对 worker 报
  `PermissionDenied/DeadlineExceeded`，属预期而非集群故障；置信度 0.95，零写操作。
