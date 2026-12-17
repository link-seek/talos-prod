#!/usr/bin/env python3
"""Workflow 漂移检测：比对 .github/workflows/* 的 sha256 与 ci/workflow-baseline.json。

- 一致：PASS
- 变更/新增/缺失：FAIL，并把明细写入 /tmp/drift.md（供 workflow 开 issue）
用法：python3 ci/check_drift.py [--update]
  --update 仅用于生成基线（在 PR 中人工确认后提交）
"""
import hashlib
import json
import os
import sys

WS = ".github/workflows"
BASE = "ci/workflow-baseline.json"


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def current_files():
    out = {}
    for name in sorted(os.listdir(WS)):
        if name.endswith((".yml", ".yaml")):
            out[name] = sha256(os.path.join(WS, name))
    return out


def main() -> int:
    update = "--update" in sys.argv
    cur = current_files()

    if update:
        base = json.load(open(BASE, encoding="utf-8"))
        base["_files"] = cur
        with open(BASE, "w", encoding="utf-8") as f:
            json.dump(base, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
        print(f"baseline updated: {len(cur)} files")
        return 0

    base = json.load(open(BASE, encoding="utf-8"))
    expected = base.get("_files", {})

    rows, bad = [], []
    for name, digest in cur.items():
        exp = expected.get(name)
        if exp is None:
            rows.append((name, "新增未登记", digest[:12]))
            bad.append((name, "新增未登记"))
        elif exp != digest:
            rows.append((name, "变更", digest[:12]))
            bad.append((name, "变更"))
        else:
            rows.append((name, "一致", digest[:12]))

    for name in expected:
        if name not in cur:
            rows.append((name, "缺失", "-"))
            bad.append((name, "缺失"))

    w = max(len(r[0]) for r in rows) if rows else 10
    print(f"{'file':<{w}}  status        sha256")
    for r in rows:
        print(f"{r[0]:<{w}}  {r[1]:<12}  {r[2]}")

    if bad:
        with open("/tmp/drift.md", "w", encoding="utf-8") as f:
            f.write("## workflow 漂移\n\n")
            f.write("| file | 状态 |\n|---|---|\n")
            for name, why in bad:
                f.write(f"| `{name}` | {why} |\n")
            f.write("\n基线：`ci/workflow-baseline.json`；更新需在同一 PR 里执行 `python3 ci/check_drift.py --update`。\n")
        print(f"\nDRIFT: {len(bad)} 项不一致", file=sys.stderr)
        return 1

    print(f"\nOK: {len(cur)} 个 workflow 与基线一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
