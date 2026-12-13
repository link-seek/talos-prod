#!/usr/bin/env bash
# 本地一键自检：不需要集群/模型，全部是确定性检查。
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -m unittest discover -s agent/tests
python3 talos/check_nodes.py
python3 agent/eval/eval.py --selftest >/dev/null
python3 agent/triage.py --stub --dry-run >/dev/null
echo "all local checks passed"
