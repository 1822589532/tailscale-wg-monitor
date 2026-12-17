#!/usr/bin/env python3
"""Collect Tailscale device status on your server.

Runs `tailscale status --json` locally, keeps only real devices
(skips funnel-ingress-node pseudo peers), maps known devices to friendly
display names, and writes a single JSON snapshot
to /var/www/html/devices.json. The endpoint itself is served by a
tiny loopback-only HTTP server; Tailscale Serve exposes it on the
tailnet under a random path token.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

OUT_DIR = os.environ.get("MONITOR_OUT_DIR", "/var/www/html")
OUT = os.path.join(OUT_DIR, "devices.json")
TZ = timezone(timedelta(hours=float(os.environ.get("MONITOR_TZ_OFFSET", "8"))))
ZERO = "0001-01-01T00:00:00Z"

# Friendly display names keyed by Tailscale IPv4 address.
# Edit these examples to match your own tailnet, or override at runtime
# with MONITOR_DEVICE_NAMES_JSON='{"100.64.0.2": {"name": "Laptop", ...}}'.
NAMES = {
    "100.64.0.1": {"name": "Server", "hostname": "server", "os": "Linux"},
    "100.64.0.2": {"name": "Laptop A", "hostname": "laptop-a", "os": "Windows"},
    "100.64.0.3": {"name": "Laptop B", "hostname": "laptop-b", "os": "Windows"},
    "100.64.0.4": {"name": "Desktop", "hostname": "desktop", "os": "macOS"},
}
if os.environ.get("MONITOR_DEVICE_NAMES_JSON"):
    NAMES = json.loads(os.environ["MONITOR_DEVICE_NAMES_JSON"])
ORDER = list(NAMES.keys())


def parse_ts(s):
    if not s or s == ZERO:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def rel_text(now, dt):
    secs = max(0, int((now - dt).total_seconds()))
    if secs < 90:
        return "刚刚"
    if secs < 3600:
        return f"{secs // 60} 分钟前"
    if secs < 86400:
        return f"{secs // 3600} 小时前"
    return f"{secs // 86400} 天前"


def node_brief(node, now):
    ips = [ip for ip in node.get("TailscaleIPs", []) if ip.startswith("100.")]
    ip = ips[0] if ips else ""
    online = bool(node.get("Online"))
    last = parse_ts(node.get("LastSeen"))
    if online:
        tier, label = "online", "在线"
    elif last is None:
        tier, label = "unknown", "未知"
    else:
        age = (now - last).total_seconds()
        tier = "recent" if age <= 2 * 3600 else "stale"
        label = "离线 · " + rel_text(now, last)
    info = NAMES.get(ip, {})
    host = node.get("HostName") or info.get("hostname") or ip
    return {
        "name": info.get("name") or host,
        "hostname": host,
        "ip": ip,
        "os": info.get("os") or node.get("OS") or "",
        "online": online,
        "tier": tier,
        "statusLabel": label,
        "relay": node.get("Relay") or "",
        "lastSeen": last.astimezone(TZ).strftime("%Y-%m-%d %H:%M") if last else "",
    }


def main():
    raw = subprocess.run(
        ["tailscale", "status", "--json"],
        capture_output=True, text=True, timeout=30,
    )
    if raw.returncode != 0:
        print("tailscale status failed:", raw.stderr[:200], file=sys.stderr)
        return 1
    data = json.loads(raw.stdout)
    now = datetime.now(timezone.utc)
    nodes = []
    if data.get("Self"):
        nodes.append(data["Self"])
    for peer in (data.get("Peer") or {}).values():
        if peer.get("HostName") == "funnel-ingress-node":
            continue
        nodes.append(peer)
    devices = [node_brief(n, now) for n in nodes]
    devices.sort(key=lambda d: ORDER.index(d["ip"]) if d["ip"] in ORDER else 99)
    payload = {
        "devices": devices,
        "onlineCount": sum(1 for d in devices if d["online"]),
        "totalCount": len(devices),
        "collectedAt": now.astimezone(TZ).strftime("%Y-%m-%d %H:%M"),
        "source": "tailscale status --json",
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(f"wrote {len(devices)} devices, {payload['onlineCount']} online")
    return 0


if __name__ == "__main__":
    sys.exit(main())
