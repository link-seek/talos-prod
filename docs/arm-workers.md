# ARM worker（OCI A1）

2026-12-03 补记：两台 ARM worker 已经进集群并加固，目前**只做容量储备**（`kubernetes.io/arch=arm64:NoSchedule`），
还没有 ARM 业务负载。

## 节点

| 名称 | 私网 | 公网 EIP | 规格 | 角色 |
|---|---|---|---|---|
| `talos-edk-lpt` | `10.0.0.166` | `168.110.17.207` / tailnet `100.74.230.25` | A1.Flex 1 OCPU / 6 GB | worker（arm64） |
| `talos-dxp-hrb` | `10.0.0.68` | `168.110.31.221` / tailnet `100.80.60.101` | A1.Flex 1 OCPU / 6 GB | worker（arm64） |

两台与 `talos-nh6-3nd` 同 subnet（10.0.0.0/24），Talos 自动生成的节点名就是 `talos-edk-lpt` / `talos-dxp-hrb`
（不接受改名，避免换 Node 对象）。

## 这次修了什么

1. **镜像缺 tailscale 扩展**  
   `build-talos-oci-image.yml` 之前直接下 GitHub release 的 vanilla `metal-arm64.raw.zst`，
   装出来没有 `ext-tailscale`，所以 tailnet 里一直没有这两台。  
   现在改为 `https://factory.talos.dev/image/<talos/schematic-id>/<version>/metal-<arch>.raw.zst`，
   与华为 CP / OCI amd64 worker 同一个 schematic（含 tailscale）。已建的两台用
   `talosctl upgrade --image factory.talos.dev/metal-installer/<schematic>:<version>` 补上。

2. **Tailscale auth key 复用**  
   `render-arm-worker-configs.yml` 之前把模板 worker 的 `TS_AUTHKEY` 原样复制；那是一次性 key，
   早被 worker 用掉，ARM 的 tailscaled 认证不上。现在**每台单独 mint**（优先 `tag:oci`，回落 `tag:github`），
   并且 `TS_HOSTNAME` 用实际节点名。

3. **hostname 不生效**  
   v1.14 起 `machine.network.hostname` 已废弃，实际看 `HostnameConfig`。render 现在写
   `HostnameConfig: {auto: off, hostname: <name>}`，并删掉 `machine.network.hostname` / `features.stableHostname`。

4. **KubeSpan 宣告端点继承错**  
   render 从 amd64 worker 克隆配置时没改 `KubeSpanEndpointsConfig.extraAnnouncedEndpoints`，
   两台 ARM 都还在宣告 `129.203.168.107:51820`（amd64 worker 的 EIP）。现在按节点写自己的
   `<public_ip>:51820`。

5. **华为 SG 放行**  
   CP 的 `default` 安全组补了两条 `udp/51820` ingress：
   `168.110.17.207/32`、`168.110.31.221/32`。

## 管理通道

节点已入 tailnet（`tag:oci`），tailnet IP 由 CI 用 `talos/scripts/talnet-ip.py` 现查，不写进 nodes.yaml
（`100.74.230.25` / `100.80.60.101`），CI（`talos-verify` / `talos-config` / `talos-upgrade`）
即可直连 50000，不再依赖公网 50000。

## 救援通道（API 不可达时）

如果节点 API 不可达、tailnet 也没起来，用“节点本机 hostNetwork Pod + port-forward”：

```bash
# 在节点上起 hostNetwork Pod（需要 privileged PSA 的 namespace）
kubectl -n arm-rescue run rescue --image=alpine:3.20 --restart=Never \
  --overrides='{"spec":{"hostNetwork":true,"nodeSelector":{"kubernetes.io/hostname":"talos-edk-lpt"}}}' -- sleep 3600
kubectl -n arm-rescue port-forward pod/rescue 50000:50000 &
talosctl -e 127.0.0.1 -n 10.0.0.166 get machineconfig -o yaml
```

`certSANs` 已包含 `127.0.0.1`，所以 `-n 127.0.0.1` 之外要用节点自身 IP 做 TLS/转发判定
（`-n 10.0.0.166`），否则会报 `no request forwarding`。

## 相关文件

- `talos/nodes.yaml`：节点声明（含 `arch`）
- `talos/patches/kubenode-arm-worker.yaml`：arm64 taint + region label
- `.github/workflows/build-talos-oci-image.yml`：factory 镜像构建
