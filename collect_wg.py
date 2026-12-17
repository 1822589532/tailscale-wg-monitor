#!/usr/bin/env python3
"""Collect WireGuard VPN traffic on your server.

Runs `wg show wg0 dump`, maps each peer to its device by the tunnel
IP in AllowedIPs (see NAMES below), and writes
a JSON snapshot to /var/www/html/vpn.json for the dashboard feed.

Counters are cumulative since wg0 started (or since the peer was
added); they reset when wg0 restarts. The dashboard must label them
as cumulative, never as per-day/per-month totals.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

OUT_DIR = os.environ.get("MONITOR_OUT_DIR", "/var/www/html")
OUT = os.path.join(OUT_DIR, "vpn.json")
WG_INTERFACE = os.environ.get("WG_INTERFACE", "wg0")
WG_SUBNET_PREFIX = os.environ.get("WG_SUBNET_PREFIX", "10.6.0.")
WG_ENDPOINT = os.environ.get("WG_ENDPOINT", "YOUR_SERVER_IP:51820")
TZ = timezone(timedelta(hours=float(os.environ.get("MONITOR_TZ_OFFSET", "8"))))

# Friendly names keyed by WireGuard tunnel IP. Edit for your own peers,
# or override with MONITOR_WG_NAMES_JSON.
NAMES = {
    "10.6.0.2": {"name": "Phone", "device": "Phone"},
    "10.6.0.3": {"name": "Laptop (WireGuard)", "device": "Windows"},
    "10.6.0.4": {"name": "Laptop (Clash)", "device": "Windows"},
}
if os.environ.get("MONITOR_WG_NAMES_JSON"):
    NAMES = json.loads(os.environ["MONITOR_WG_NAMES_JSON"])


def parse_handshake(epoch_s, now_utc):
    try:
        ts = int(epoch_s)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TZ).strftime("%Y-%m-%d %H:%M")


def main():
    raw = subprocess.run(
        ["wg", "show", WG_INTERFACE, "dump"],
        capture_output=True, text=True, timeout=30,
    )
    if raw.returncode != 0:
        print("wg show failed:", raw.stderr[:200], file=sys.stderr)
        return 1
    lines = [ln.split("\t") for ln in raw.stdout.strip().splitlines() if ln.strip()]
    if not lines:
        print("wg dump empty", file=sys.stderr)
        return 1
    # First line is the interface itself; the rest are peers.
    peers = []
    total_rx = 0
    total_tx = 0
    now_utc = datetime.now(timezone.utc)
    for parts in lines[1:]:
        # peer pubkey, preshared, endpoint, allowed ips, latest handshake,
        # transfer rx, transfer tx, persistent keepalive
        if len(parts) < 7:
            continue
        allowed = parts[3] if len(parts) > 3 else ""
        tunnel_ip = ""
        for token in allowed.split(","):
            token = token.strip()
            if token.startswith(WG_SUBNET_PREFIX):
                tunnel_ip = token.split("/")[0]
                break
        try:
            rx = int(parts[5])
            tx = int(parts[6])
        except (ValueError, IndexError):
            rx = tx = 0
        total_rx += rx
        total_tx += tx
        info = NAMES.get(tunnel_ip, {})
        peers.append({
            "name": info.get("name") or tunnel_ip or parts[0][:8],
            "device": info.get("device") or "",
            "tunnelIp": tunnel_ip,
            "endpoint": parts[2] if len(parts) > 2 and parts[2] != "(none)" else "",
            "lastHandshake": parse_handshake(parts[4], now_utc),
            "rxBytes": rx,
            "txBytes": tx,
            "rxKb": round(rx / 1024, 1),
            "txKb": round(tx / 1024, 1),
        })
    peers.sort(key=lambda p: p["tunnelIp"])
    payload = {
        "interface": WG_INTERFACE,
        "endpoint": WG_ENDPOINT,
        "totalRxBytes": total_rx,
        "totalTxBytes": total_tx,
        "totalRxKb": round(total_rx / 1024, 1),
        "totalTxKb": round(total_tx / 1024, 1),
        "peers": peers,
        "collectedAt": now_utc.astimezone(TZ).strftime("%Y-%m-%d %H:%M"),
        "note": "Cumulative since the interface started; resets on restart",
        "source": "wg show wg0 dump",
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(f"wrote vpn.json: rx={payload['totalRxKb']} KB tx={payload['totalTxKb']} KB, {len(peers)} peers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
