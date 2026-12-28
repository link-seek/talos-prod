#!/usr/bin/env bash
# 从 stdin 的 talosctl 输出（apply-config --dry-run 等）中脱敏私钥/令牌类字段。
# 用法：talosctl ... | scripts/redact-diff.sh
set -euo pipefail
sed -E 's/^([[:space:]]*[-+][[:space:]]*(key|token|secret)[:])[[:space:]]*.*/\1 <redacted>/'
