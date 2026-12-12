#!/usr/bin/env python3
"""只读采集 Talos 节点 CPU / 内存用量（os:reader 即可，不依赖 CES Agent）。

`os:reader` 不允许 `talosctl read /proc/stat`（RBAC 只给 list 文件，不给读内容），
但允许读 COSI 资源，所以这里用两层都合法的数据源：

* CPU：`talosctl get cpustats -o yaml`（`cpustats.perf.talos.dev`，逐核累计 jiffies）
  采样两次求差分 → 采样窗口内真实占用，含每核。
* 内存：`talosctl memory`（TOTAL/USED/AVAILABLE，单位 MB）。

用法：
    python3 talos/scripts/node_stats.py --node all
    python3 talos/scripts/node_stats.py --node talos-nh6-3nd --interval 30
    python3 talos/scripts/node_stats.py --json --node all
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

NODES_FILE = "talos/nodes.yaml"
BUSY_FIELDS = ("user", "nice", "system", "irq", "softIrq", "steal")
IDLE_FIELDS = ("idle", "iowait")


def talosctl(endpoint: str, *args: str) -> str:
    cp = subprocess.run(
        ["talosctl", "-e", endpoint, "-n", endpoint, *args],
        capture_output=True,
        text=True,
    )
    if cp.returncode != 0:
        raise RuntimeError(f"talosctl {' '.join(args)} @{endpoint} failed: {cp.stderr.strip()[:300]}")
    return cp.stdout


def read_cpustats(endpoint: str) -> list[dict[str, float]]:
    import yaml  # noqa: PLC0415

    doc = yaml.safe_load(talosctl(endpoint, "get", "cpustats", "-o", "yaml"))
    if isinstance(doc, list):
        doc = doc[0]
    return doc["spec"]["cpu"]


def core_usage(before: dict[str, float], after: dict[str, float]) -> float | None:
    busy = sum(float(after.get(k, 0)) - float(before.get(k, 0)) for k in BUSY_FIELDS)
    idle = sum(float(after.get(k, 0)) - float(before.get(k, 0)) for k in IDLE_FIELDS)
    total = busy + idle
    if total <= 0:
        return None
    return round(max(busy, 0.0) * 100.0 / total, 1)


def read_memory(endpoint: str) -> dict[str, int]:
    """解析 `talosctl memory` 表格（单位 MB）。"""
    lines = [ln for ln in talosctl(endpoint, "memory").splitlines() if ln.strip()]
    header = next(ln for ln in lines if ln.split()[0] == "NODE")
    cols = header.split()
    row = next(ln for ln in lines if ln.split() and ln.split()[0] == endpoint)
    values = dict(zip(cols[1:], (int(float(x)) for x in row.split()[1:])))
    return {
        "total_mb": values.get("TOTAL", 0),
        "used_mb": values.get("USED", 0),
        "available_mb": values.get("AVAILABLE", 0),
    }


def collect(endpoint: str, interval: float) -> dict:
    first = read_cpustats(endpoint)
    mem = read_memory(endpoint)
    time.sleep(interval)
    second = read_cpustats(endpoint)

    per_core: dict[int, float] = {}
    for idx, (a, b) in enumerate(zip(first, second)):
        pct = core_usage(a, b)
        if pct is not None:
            per_core[idx] = pct
    cores = max(len(first), len(second))
    cpu_pct = round(sum(per_core.values()) / len(per_core), 1) if per_core else 0.0
    total_mb = mem["total_mb"]
    return {
        "endpoint": endpoint,
        "cores": cores,
        "cpu_pct": cpu_pct,
        "per_core": per_core,
        "busiest_core": max(per_core, key=per_core.get) if per_core else None,
        "mem_total_gib": round(total_mb / 1024.0, 1),
        "mem_used_gib": round(mem["used_mb"] / 1024.0, 1),
        "mem_pct": round(mem["used_mb"] * 100.0 / total_mb, 1) if total_mb else 0.0,
        "interval": interval,
    }


def render_markdown(name: str, d: dict) -> str:
    lines = [
        f"### {name} ({d['endpoint']})",
        "",
        f"- **CPU**: {d['cores']} vCPU · 采样 {d['interval']:.0f}s 平均 **{d['cpu_pct']}%**",
        f"- **内存**: {d['mem_used_gib']} / {d['mem_total_gib']} GiB（**{d['mem_pct']}%**）",
    ]
    if d["per_core"]:
        cores = "  ".join(f"c{i}={v}%" for i, v in sorted(d["per_core"].items()))
        lines.append(f"- **每核**: {cores}")
    return "\n".join(lines)


def load_nodes(path: str, selector: str) -> list[dict]:
    try:
        import yaml  # noqa: PLC0415
    except ImportError:  # pragma: no cover
        raise SystemExit("需要 pyyaml：pip install pyyaml")
    with open(path, encoding="utf-8") as fh:
        nodes = yaml.safe_load(fh)["nodes"]
    picked = [n for n in nodes if selector == "all" or n["name"] == selector]
    if not picked:
        raise SystemExit(f"没有匹配的节点: {selector}")
    return picked


def resolve_endpoint(node: dict) -> str:
    """解析节点 talosctl endpoint：显式覆盖 > talnet 实时解析 > nodes.yaml address。

    tailnet IP 在拆建时不是稳定事实（见 talnet-ip.py 头注），禁止只靠写死的
    地址；nodes.yaml 里也不要回填 talos_endpoint 字段当真源。"""
    explicit = node.get("talos_endpoint")
    if explicit:
        return str(explicit)
    try:
        cp = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("talnet-ip.py")), node["name"]],
            capture_output=True, text=True, timeout=30,
        )
        ip = cp.stdout.strip()
        if cp.returncode == 0 and ip:
            return ip
    except Exception:  # noqa: BLE001 - 解析失败走 address 兜底
        pass
    return str(node.get("address") or node.get("public_ip") or "")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Talos 节点 CPU/内存只读巡检")
    ap.add_argument("--node", default="all", help="节点名或 all")
    ap.add_argument("--nodes-file", default=NODES_FILE)
    ap.add_argument("--interval", type=float, default=30.0, help="采样窗口秒数（默认 30；cpustats 每 30s 刷新，过短会得到 0）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    results = []
    for node in load_nodes(args.nodes_file, args.node):
        endpoint = ""
        try:
            endpoint = resolve_endpoint(node)
            if not endpoint:
                raise RuntimeError(f"no endpoint resolvable for {node['name']}")
            results.append({"node": node["name"], **collect(endpoint, args.interval)})
        except Exception as exc:  # noqa: BLE001
            results.append({"node": node["name"], "endpoint": endpoint or "unresolved", "error": str(exc)})

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for r in results:
            if "error" in r:
                print(f"### {r['node']} ({r['endpoint']})\n\n采集失败：`{r['error']}`\n")
            else:
                print(render_markdown(r["node"], r))
                print()
    return 0 if all("error" not in r for r in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
