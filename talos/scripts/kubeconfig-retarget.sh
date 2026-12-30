#!/usr/bin/env bash
# 把 kubeconfig 里的 server 端点重写成给定地址（不硬编码具体节点 IP）。
# 用法：talos/scripts/kubeconfig-retarget.sh <kubeconfig 路径> <新端点，如 https://100.x.y.z:6443>
set -euo pipefail

KC="${1:?用法: kubeconfig-retarget.sh <kubeconfig> <endpoint>}"
NEW="${2:?用法: kubeconfig-retarget.sh <kubeconfig> <endpoint>}"
[ -f "$KC" ] || { echo "FAIL: kubeconfig 不存在: $KC" >&2; exit 1; }
[ -n "$NEW" ] || { echo "FAIL: 新端点为空" >&2; exit 1; }

CUR="$(awk '/^[[:space:]]*server:[[:space:]]/{print $2; exit}' "$KC")"
[ -n "${CUR:-}" ] || { echo "FAIL: $KC 里没有 server 字段" >&2; exit 1; }

if [ "$CUR" = "$NEW" ]; then
  echo "kubeconfig server 已是 $NEW，无需改写"
  exit 0
fi

# server 行可能带引号，两种写法都替换
sed -i "s|$CUR|$NEW|g" "$KC"
GOT="$(awk '/^[[:space:]]*server:[[:space:]]/{print $2; exit}' "$KC")"
[ "$GOT" = "$NEW" ] || { echo "FAIL: 改写后 server=$GOT（期望 $NEW）" >&2; exit 1; }
echo "kubeconfig server: $CUR -> $NEW"
