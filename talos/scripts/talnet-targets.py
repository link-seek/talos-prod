#!/usr/bin/env python3
"""把 tailnet 设备名映射成 IP，输出 nodes.yaml 里每台节点的可达地址（TSV: name<TAB>ip）。

重建后 tailnet IP 会变，所以 CI 里不要用写死的 IP；统一用 Tailscale API/status 现查。
用法：python3 talos/scripts/talnet-targets.py /tmp/ts.json > /tmp/targets.tsv
"""
import json
import sys

import yaml


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    allow_missing = "--allow-missing" in sys.argv
    status_path = args[0] if args else "/tmp/ts.json"
    ts = json.load(open(status_path))
    peers = list((ts.get("Peer") or {}).values())
    self_node = ts.get("Self") or {}
    if self_node:
        peers.append(self_node)

    def pick(host: str):
        # 同一 hostname 可能同时有旧设备（offline）和新设备（-1 后缀/online）。
        cands = [p for p in peers
                 if p.get("HostName") == host or str(p.get("HostName", "")).startswith(host + "-")]
        cands.sort(key=lambda p: (bool(p.get("Online")), str(p.get("HostName", "")).count("-")), reverse=True)
        for p in cands:
            ips = [a for a in (p.get("TailscaleIPs") or []) if ":" not in a]
            if ips:
                return ips[0]
        return None

    nodes = yaml.safe_load(open("talos/nodes.yaml"))["nodes"]
    missing = []
    for n in nodes:
        ip = pick(n["tailscale_hostname"])
        if not ip:
            if allow_missing:
                print(f"WARN: tailnet device missing for {n['name']} ({n['tailscale_hostname']}), skipping", file=sys.stderr)
                continue
            missing.append(n["tailscale_hostname"])
            continue
        print(f"{n['name']}\t{ip}")
    if missing:
        print("missing tailnet devices: " + ", ".join(missing), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
