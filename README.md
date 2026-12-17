# tailscale-wg-monitor

Tiny collectors that turn `tailscale status --json` and
`wg show <interface> dump` into JSON snapshots for a personal device
dashboard, plus a loopback-only HTTP server to serve them. Python 3
standard library only. Built to run from cron every couple of minutes
on a small VPS that is both a Tailscale node and a WireGuard server.

中文简介：把 Tailscale 设备状态和 WireGuard 每对端流量采集成 JSON
快照的小工具，配一个仅监听回环的 HTTP 服务，供个人设备看板读取。
纯 Python 标准库，适合 cron 每两分钟跑一次。

## What it collects

- **`collect.py`** — Tailscale device status: every real device in the
  tailnet (pseudo-peers such as `funnel-ingress-node` are skipped),
  online/offline tier, last-seen time, relay. Writes `devices.json`.
- **`collect_detail.py`** — per-device detail: for Windows PCs that
  Tailscale reports online, SSH in over the tailnet and run a fixed,
  embedded, read-only PowerShell script (CPU/memory/disks/top
  processes every round; software/services/startup/containers
  inventory at most once per 24 h). The Linux server itself is
  collected locally. A failed or offline device keeps its last good
  data — failures only update status fields, never wipe metrics.
  Writes `devices-detail.json`.
- **`collect_wg.py`** — WireGuard per-peer traffic from
  `wg show <interface> dump`: tunnel IP, endpoint, last handshake,
  cumulative rx/tx bytes. Note the counters are cumulative since the
  interface started and reset on restart; label them as such.
  Writes `vpn.json`.
- **`serve.py`** — serves the three JSON files at paths under a secret
  token prefix, bound to `127.0.0.1` only. Put it behind Tailscale
  Serve or a reverse proxy; never expose it directly.

## Configuration (environment variables)

| Variable | Default | Used by |
|---|---|---|
| `MONITOR_OUT_DIR` | `/var/www/html` | all (where JSON snapshots go) |
| `MONITOR_TZ_OFFSET` | `8` | collectors (display timezone, hours from UTC) |
| `MONITOR_DEVICE_NAMES_JSON` | built-in examples | `collect.py` (IP → name/hostname/os) |
| `MONITOR_DEVICES_JSON` | built-in examples | `collect_detail.py` (device list) |
| `MONITOR_SSH_KEY` | `~/.ssh/id_ed25519` | `collect_detail.py` |
| `MONITOR_WG_NAMES_JSON` | built-in examples | `collect_wg.py` (tunnel IP → name) |
| `WG_INTERFACE` | `wg0` | `collect_wg.py` |
| `WG_SUBNET_PREFIX` | `10.6.0.` | `collect_wg.py` (tunnel subnet prefix) |
| `WG_ENDPOINT` | `YOUR_SERVER_IP:51820` | `collect_wg.py` (display only) |
| `MONITOR_TOKEN` | `change-me-random-token` | `serve.py` (set a long random string!) |
| `MONITOR_PORT` | `8931` | `serve.py` |

The built-in device/name examples use documentation-style addresses
(`100.64.0.x`); edit them in the source or override via the JSON
environment variables above.

## Running it

```bash
# one-off
python3 collect.py && python3 collect_wg.py && python3 collect_detail.py

# cron, every 2 minutes (collect_wg needs root for `wg show`)
*/2 * * * * root /usr/bin/python3 /opt/tailscale-wg-monitor/collect.py
*/2 * * * * root /usr/bin/python3 /opt/tailscale-wg-monitor/collect_wg.py
*/2 * * * * root /usr/bin/python3 /opt/tailscale-wg-monitor/collect_detail.py
```

Serve the snapshots (example with Tailscale Serve):

```bash
export MONITOR_TOKEN=...   # generate one: openssl rand -hex 16
python3 serve.py &
tailscale serve --bg --https=443 http://127.0.0.1:8931
# dashboard then reads https://<your-node>.<tailnet>.ts.net/<token>/devices.json
```

`collect_detail.py` expects key-based SSH from the server to each
Windows PC (OpenSSH Server) at its Tailscale IP; the PowerShell it
runs is fixed in the source and read-only — review it before use.

## License

MIT — see [LICENSE](LICENSE).
