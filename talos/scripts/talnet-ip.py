#!/usr/bin/env python3
"""按 nodes.yaml 的 name 解析节点当前 tailnet IP。

拆建会重建 tailnet 设备，IP 不是稳定事实，所以不要把它写进 Git。
旧设备可能还挂着同名（新设备会带 -1 后缀），这里优先取 online 的那台。
用法：python3 talos/scripts/talnet-ip.py <node-name>
"""
import json
import subprocess
import sys

import yaml


def status() -> dict:
    out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def candidates(ts: dict, hostname: str) -> list[dict]:
    items = []
    for p in (ts.get("Peer") or {}).values():
        if p.get("HostName") == hostname or str(p.get("HostName", "")).startswith(hostname + "-"):
            items.append(p)
    self_node = ts.get("Self") or {}
    if self_node.get("HostName") == hostname or str(self_node.get("HostName", "")).startswith(hostname + "-"):
        items.append(self_node)
    return items


def ip_of(dev: dict) -> str | None:
    for addr in dev.get("TailscaleIPs") or []:
        if ":" not in addr:
            return addr
    return None


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: talnet-ip.py <node-name>", file=sys.stderr)
        return 2
    name = sys.argv[1]
    nodes = yaml.safe_load(open("talos/nodes.yaml"))["nodes"]
    node = next((n for n in nodes if n["name"] == name), None)
    if node is None:
        print(f"unknown node: {name}", file=sys.stderr)
        return 2
    host = node["tailscale_hostname"]
    found = candidates(status(), host)
    # 新设备 online；旧设备 offline。优先 online，其次带后缀（更新）。
    found.sort(key=lambda d: (bool(d.get("Online")), str(d.get("HostName", "")).count("-")), reverse=True)
    for dev in found:
        ip = ip_of(dev)
        if ip:
            print(ip)
            return 0
    fallback = node.get("address")
    if fallback:
        print(f"WARN: tailnet device not found for {host}, falling back to LAN address {fallback} (requires an approved subnet route)", file=sys.stderr)
        print(fallback)
        return 0
    print(f"tailnet device not found: {host}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
