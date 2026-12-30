#!/usr/bin/env bash
# 官方 Talos 配置生成（薄封装）：只调用 `talosctl gen config`，不做任何自定义字段渲染。
#
# 输入（env）：
#   TS_AUTHKEY        Tailscale 节点 auth key（可选；缺省从 tailscale-auth.enc.yaml 解密）
#   SOPS_AGE_KEY_FILE age 私钥文件（解密 talos/secrets.enc.yaml）
#   OUT_DIR           输出目录（默认 out）
#
# 输出：
#   $OUT_DIR/<node>.yaml   每节点完整 machine config
#   $OUT_DIR/talosconfig   新集群 admin talosconfig
#   $OUT_DIR/nodes.tsv     节点清单（name/role/disk/tailscale_hostname）
#
# 不负责 apply/reset；由 workflow 调官方命令。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

: "${SOPS_AGE_KEY_FILE:?SOPS_AGE_KEY_FILE is required}"
OUT_DIR="${OUT_DIR:-out}"

if [ -z "${TS_AUTHKEY:-}" ]; then
  TS_AUTHKEY="$(sops --decrypt --extract '["ts_authkey"]' talos/patches/tailscale-auth.enc.yaml)"
  export TS_AUTHKEY
fi

VERSION="$(cat talos/version)"
CONTRACT_VERSION="$(cat talos/config-contract-version)"
KUBERNETES_VERSION="$(cat talos/kubernetes-version)"
SCHEMATIC="$(cat talos/schematic-id)"
mkdir -p "$OUT_DIR"

# 解密 secrets bundle 到临时文件，退出即删。
SECRETS="$OUT_DIR/secrets.yaml"
sops --decrypt talos/secrets.enc.yaml > "$SECRETS"
trap 'rm -f "$SECRETS"' EXIT

# 从 nodes.yaml 生成 TSV；避免在 shell 里解析 YAML。
python3 - "$OUT_DIR" <<'PY'
import sys
import yaml

out_dir = sys.argv[1]
nodes = yaml.safe_load(open("talos/nodes.yaml"))["nodes"]
with open(f"{out_dir}/nodes.tsv", "w") as f:
    for n in nodes:
        f.write("\t".join([n["name"], n["role"], n["install_disk"], n["tailscale_hostname"]]) + "\n")
PY

while IFS=$'\t' read -r name role disk ts_host; do
  [ -n "$name" ] || continue
  out_type="controlplane"
  [ "$role" = "worker" ] && out_type="worker"

  # Tailscale 扩展环境：key 从 Secret 注入，hostname 按节点写死。
  cat > "$OUT_DIR/ts-$name.yaml" <<EOF
apiVersion: v1alpha1
kind: ExtensionServiceConfig
name: tailscale
environment:
  - TS_AUTHKEY=$TS_AUTHKEY
  - TS_HOSTNAME=$ts_host
  - TS_AUTH_ONCE=false
  - TS_EXTRA_ARGS=--accept-dns=false
EOF

  # T1（#110）：etcd advertisedSubnets 只对 controlplane 生效。
  extra_patches=""
  if [ "$role" = "controlplane" ]; then
    extra_patches="--config-patch @talos/patches/etcd-lan.yaml"
  fi
  cluster_ep="$(python3 -c "import yaml;print([n['cluster_endpoint'] for n in yaml.safe_load(open('talos/nodes.yaml'))['nodes'] if n['name']=='$name'][0])")"
  talosctl gen config talos-poc "$cluster_ep" \
    --with-secrets "$SECRETS" \
    --talos-version "$CONTRACT_VERSION" \
    --kubernetes-version "$KUBERNETES_VERSION" \
    --install-disk "$disk" \
    --install-image "factory.talos.dev/metal-installer/$SCHEMATIC:$VERSION" \
    --config-patch @talos/patches/common.yaml \
    --config-patch @talos/patches/installer.yaml \
    --config-patch @talos/patches/kubespan-l1.yaml \
    --config-patch @"$OUT_DIR/ts-$name.yaml" \
    $extra_patches \
    --config-patch @talos/patches/nodes/"$name".yaml \
    --output-types "$out_type" \
    --output "$OUT_DIR/$name.yaml" \
    --force

  # CP 删除默认 NoSchedule taint（单 CP POC 需要调度 Omnara）。
  if [ "$role" = "controlplane" ]; then
    talosctl machineconfig patch "$OUT_DIR/$name.yaml" \
      --patch @talos/patches/post-controlplane.yaml \
      --output "$OUT_DIR/$name.yaml"
  fi

  talosctl validate --config "$OUT_DIR/$name.yaml" --mode metal --strict
done < "$OUT_DIR/nodes.tsv"

# 新集群 admin talosconfig（client cert 由同一 secrets bundle 签发）。
# 集群 endpoint 以 nodes.yaml 里首个 controlplane 的声明为准（不硬编码节点 IP）
CLUSTER_ENDPOINT="$(python3 -c 'import yaml;n=[x for x in yaml.safe_load(open("talos/nodes.yaml"))["nodes"] if x["role"]=="controlplane"][0];print(n.get("cluster_endpoint") or ("https://%s:6443" % n["address"]))')"
talosctl gen config talos-poc "$CLUSTER_ENDPOINT" \
  --with-secrets "$SECRETS" \
  --talos-version "$VERSION" \
  --kubernetes-version "$(cat talos/kubernetes-version)" \
  --output-types talosconfig \
  --output "$OUT_DIR/talosconfig" \
  --force

echo "generated $OUT_DIR/{$(cut -f1 "$OUT_DIR/nodes.tsv" | paste -sd, -)}.yaml + talosconfig"
