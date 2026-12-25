#!/usr/bin/env bash
# 本地一键自检：不需要集群/模型，确定性检查。
set -euo pipefail
cd "$(dirname "$0")/.."

python3 talos/check_nodes.py
echo "all local checks passed"
