#!/usr/bin/env python3
"""Collect per-device detail (resources + software inventory).

Runs on your server every 2 minutes alongside collect.py:
- For each Windows PC that Tailscale reports online, SSH (via this
  host's existing key + known_hosts) and run a fixed, embedded
  read-only PowerShell script (base64 -EncodedCommand). No parameters
  are accepted from anywhere; the scripts live in THIS file.
- Resource metrics every round; full inventory (software, services,
  startup items, docker containers) only when the last successful
  inventory is older than 24h.
- The server itself is collected locally (Linux commands).
- Output: /var/www/html/devices-detail.json in the unified schema,
  served by the same loopback server / Tailscale Serve path.
- A failed or offline device keeps its last good data; failures only
  update collection status fields, never wipe stored metrics.
"""
import base64
import json
import os
import socket
import subprocess
import sys
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=float(os.environ.get("MONITOR_TZ_OFFSET", "8"))))
OUT_DIR = os.environ.get("MONITOR_OUT_DIR", "/var/www/html")
OUT = os.path.join(OUT_DIR, "devices-detail.json")
KEY = os.path.expanduser(os.environ.get("MONITOR_SSH_KEY", "~/.ssh/id_ed25519"))
INV_MAX_AGE = timedelta(hours=24)

# Devices to collect. "local" = this Linux server; "windows" = SSH in
# over Tailscale and run the embedded read-only PowerShell; "pending" =
# placeholder until SSH is enabled. Edit IPs/users for your own tailnet,
# or override with MONITOR_DEVICES_JSON (a JSON list in this shape).
DEVICES = [
    {"key": "server", "name": "Server (Linux)", "kind": "local"},
    {"key": "laptop-a", "name": "Laptop A (Windows)", "kind": "windows",
     "ip": "100.64.0.2", "user": "Administrator"},
    {"key": "laptop-b", "name": "Laptop B (Windows)", "kind": "windows",
     "ip": "100.64.0.3", "user": "user"},
    {"key": "desktop", "name": "Desktop (macOS)", "kind": "pending",
     "note": "SSH not enabled yet; will be collected once it is"},
]
if os.environ.get("MONITOR_DEVICES_JSON"):
    DEVICES = json.loads(os.environ["MONITOR_DEVICES_JSON"])

PS_RESOURCE = r"""
$ErrorActionPreference = 'SilentlyContinue'
$cpu = (Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'").PercentProcessorTime
$os = Get-CimInstance Win32_OperatingSystem
$memTotal = [int64]$os.TotalVisibleMemorySize * 1024
$memFree = [int64]$os.FreePhysicalMemory * 1024
$disks = @()
foreach ($d in (Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3")) {
  if ($d.Size -gt 0) {
    $disks += [ordered]@{
      id = $d.DeviceID
      label = $d.VolumeName
      isSystem = ($d.DeviceID -eq $env:SystemDrive)
      totalBytes = [int64]$d.Size
      usedBytes = [int64]($d.Size - $d.FreeSpace)
      usedPercent = [math]::Round(($d.Size - $d.FreeSpace) * 100.0 / $d.Size, 1)
    }
  }
}
$topCpu = @()
foreach ($p in (Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | Where-Object { $_.IDProcess -gt 0 -and $_.Name -ne '_Total' -and $_.Name -ne 'Idle' } | Sort-Object PercentProcessorTime -Descending | Select-Object -First 5)) {
  $topCpu += [ordered]@{ name = $p.Name; cpuPercent = [double]$p.PercentProcessorTime; memBytes = [int64]$p.WorkingSetPrivate }
}
$topMem = @()
foreach ($p in (Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 5)) {
  $topMem += [ordered]@{ name = $p.ProcessName; memBytes = [int64]$p.WorkingSet64 }
}
$cs = Get-CimInstance Win32_ComputerSystem
[ordered]@{
  platform = 'windows'
  hostname = $env:COMPUTERNAME
  cpu = [ordered]@{ usedPercent = [double]$cpu; cores = $cs.NumberOfLogicalProcessors }
  memory = [ordered]@{
    totalBytes = $memTotal
    usedBytes = $memTotal - $memFree
    usedPercent = [math]::Round(($memTotal - $memFree) * 100.0 / $memTotal, 1)
  }
  disks = $disks
  topCpu = $topCpu
  topMem = $topMem
} | ConvertTo-Json -Depth 4 -Compress

"""

PS_INVENTORY = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$swPaths = @(
  'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
  'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
  'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
$software = @()
foreach ($s in (Get-ItemProperty $swPaths | Where-Object { $_.DisplayName -and -not $_.SystemComponent -and $_.ReleaseType -notin @('Update', 'Hotfix', 'Security Update') })) {
  $installDate = ''
  if ($s.InstallDate -match '^\d{8}$') {
    $installDate = $s.InstallDate.Substring(0, 4) + '-' + $s.InstallDate.Substring(4, 2) + '-' + $s.InstallDate.Substring(6, 2)
  }
  $software += [PSCustomObject]@{
    name = $s.DisplayName
    version = $s.DisplayVersion
    publisher = $s.Publisher
    installDate = $installDate
  }
}
$software = @($software | Sort-Object name -Unique)
$services = @()
foreach ($v in (Get-CimInstance Win32_Service | Where-Object { $_.StartMode -in @('Auto', 'Manual') })) {
  $services += [ordered]@{
    name = $v.Name
    displayName = $v.DisplayName
    state = $v.State
    startMode = $v.StartMode
  }
}
$startup = @()
foreach ($c in (Get-CimInstance Win32_StartupCommand)) {
  $startup += [ordered]@{
    name = $c.Name
    command = $c.Command
    location = $c.Location
  }
}
$containers = @()
if (Get-Command docker -ErrorAction SilentlyContinue) {
  foreach ($line in (docker ps -a --format '{{.Names}}|{{.Image}}|{{.Status}}' 2>$null)) {
    $parts = $line -split '\|'
    if ($parts.Count -ge 3) {
      $containers += [ordered]@{ name = $parts[0]; image = $parts[1]; status = $parts[2] }
    }
  }
}
$os = Get-CimInstance Win32_OperatingSystem
[ordered]@{
  platform = 'windows'
  hostname = $env:COMPUTERNAME
  osCaption = $os.Caption
  osVersion = $os.Version
  software = $software
  services = $services
  startup = $startup
  containers = $containers
} | ConvertTo-Json -Depth 4 -Compress

"""


def enc_command(script_text):
    """Encode PowerShell script text as UTF-16LE base64 for
    PowerShell -EncodedCommand."""
    return base64.b64encode(script_text.encode("utf-16-le")).decode("ascii")


ENC_RESOURCE = enc_command(PS_RESOURCE)
ENC_INVENTORY = enc_command(PS_INVENTORY)


def now_local():
    return datetime.now(TZ)


def fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M") if dt else ""


def parse_saved(s):
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=CST)
    except ValueError:
        return None


def _decode(b):
    if b is None:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="replace")


class _Result:
    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def run(cmd, timeout):
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    return _Result(r.returncode, _decode(r.stdout), _decode(r.stderr))


def ssh_ps(ip, user, enc, timeout):
    cmd = [
        "ssh", "-i", KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new", "-T",
        f"{user}@{ip}",
        "powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc,
    ]
    r = run(cmd, timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "ssh failed")[:160])
    lines = [ln for ln in r.stdout.splitlines() if ln.strip().startswith("{")]
    if not lines:
        raise RuntimeError("no JSON in remote output")
    return json.loads(lines[-1])


def tailscale_online():
    try:
        r = run(["tailscale", "status", "--json"], 20)
        data = json.loads(r.stdout)
    except Exception:
        return {}
    out = {}
    nodes = []
    if data.get("Self"):
        nodes.append(data["Self"])
    nodes.extend((data.get("Peer") or {}).values())
    for n in nodes:
        for ip in n.get("TailscaleIPs", []):
            if ip.startswith("100."):
                out[ip] = bool(n.get("Online"))
    return out


def _os_caption():
    try:
        for line in open("/etc/os-release"):
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "Linux"


def linux_collect():
    stat1 = open("/proc/stat").readline().split()[1:]
    t1 = sum(int(x) for x in stat1)
    i1 = int(stat1[3]) + int(stat1[4])
    import time
    time.sleep(1)
    stat2 = open("/proc/stat").readline().split()[1:]
    t2 = sum(int(x) for x in stat2)
    i2 = int(stat2[3]) + int(stat2[4])
    cpu_pct = 0.0
    if t2 > t1:
        cpu_pct = round((1 - (i2 - i1) / (t2 - t1)) * 100, 1)
    mem = {}
    for line in open("/proc/meminfo"):
        parts = line.split()
        if parts[0] in ("MemTotal:", "MemAvailable:"):
            mem[parts[0]] = int(parts[1]) * 1024
    total = mem.get("MemTotal:", 0)
    avail = mem.get("MemAvailable:", 0)
    st = os.statvfs("/")
    dtotal = st.f_blocks * st.f_frsize
    dfree = st.f_bavail * st.f_frsize
    top = []
    try:
        r = run(["ps", "-eo", "comm,%mem,rss", "--sort=-rss"], 10)
        for line in r.stdout.splitlines()[1:6]:
            p = line.rsplit(None, 2)
            if len(p) == 3:
                top.append({"name": p[0], "memBytes": int(p[2]) * 1024})
    except Exception:
        pass
    metrics = {
        "cpu": {"usedPercent": cpu_pct, "cores": os.cpu_count() or 0},
        "memory": {
            "totalBytes": total,
            "usedBytes": total - avail,
            "usedPercent": round((total - avail) * 100.0 / total, 1) if total else 0,
        },
        "disks": [{
            "id": "/", "label": "", "isSystem": True,
            "totalBytes": dtotal, "usedBytes": dtotal - dfree,
            "usedPercent": round((dtotal - dfree) * 100.0 / dtotal, 1) if dtotal else 0,
        }],
        "topCpu": [],
        "topMem": top,
    }
    inv = None
    try:
        r = run(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.Status}}"], 15)
        containers = []
        for line in r.stdout.splitlines():
            p = line.split("|")
            if len(p) >= 3:
                containers.append({"name": p[0], "image": p[1], "status": p[2]})
        r2 = run(["systemctl", "list-units", "--type=service", "--state=running",
                  "--no-legend", "--no-pager"], 15)
        services = []
        for line in r2.stdout.splitlines():
            parts = line.split(None, 4)
            if parts:
                services.append({"name": parts[0], "displayName": parts[0],
                                 "state": "Running", "startMode": ""})
        inv = {"osCaption": _os_caption(), "software": [], "softwareNote": "see services section",
               "services": services, "startup": [], "containers": containers}
    except Exception:
        inv = None
    return metrics, inv


def blank_entry(dev):
    return {
        "key": dev["key"], "name": dev["name"], "platform": "", "hostname": "",
        "online": False, "sshReachable": None, "collectionStatus": "pending",
        "collectionNote": dev.get("note", ""), "metricsAt": "", "inventoryAt": "",
        "metrics": None, "inventory": None,
    }


def main():
    prev = {}
    if os.path.exists(OUT):
        try:
            old = json.load(open(OUT, encoding="utf-8"))
            prev = {d["key"]: d for d in old.get("devices", [])}
        except Exception:
            prev = {}
    online_map = tailscale_online()
    result = []
    for dev in DEVICES:
        entry = prev.get(dev["key"]) or blank_entry(dev)
        entry["name"] = dev["name"]
        kind = dev["kind"]
        if kind == "pending":
            entry["collectionStatus"] = "pending"
            entry["collectionNote"] = dev["note"]
            result.append(entry)
            continue
        if kind == "local":
            try:
                metrics, inv = linux_collect()
                entry.update({
                    "platform": "linux", "hostname": socket.gethostname(),
                    "online": True, "sshReachable": True,
                    "collectionStatus": "ok", "collectionNote": "",
                    "metrics": metrics, "metricsAt": fmt(now_local()),
                })
                if inv:
                    entry["inventory"] = inv
                    entry["inventoryAt"] = fmt(now_local())
            except Exception as e:
                entry["collectionStatus"] = "error"
                entry["collectionNote"] = str(e)[:120]
            result.append(entry)
            continue
        # windows
        ip = dev["ip"]
        entry["online"] = bool(online_map.get(ip, False))
        if not entry["online"]:
            if entry.get("metrics"):
                entry["collectionStatus"] = "offline_cached"
                entry["collectionNote"] = "设备离线，显示最后一次采集"
            else:
                entry["collectionStatus"] = "offline"
                entry["collectionNote"] = "设备离线，暂无采集数据"
            result.append(entry)
            continue
        try:
            m = ssh_ps(ip, dev["user"], ENC_RESOURCE, 45)
            entry.update({
                "platform": "windows", "hostname": m.get("hostname", ""),
                "sshReachable": True, "collectionStatus": "ok", "collectionNote": "",
                "metrics": {
                    "cpu": m.get("cpu"), "memory": m.get("memory"),
                    "disks": m.get("disks", []),
                    "topCpu": m.get("topCpu", []), "topMem": m.get("topMem", []),
                },
                "metricsAt": fmt(now_local()),
            })
        except Exception as e:
            entry["sshReachable"] = False
            entry["collectionStatus"] = "ssh_error"
            entry["collectionNote"] = "在线但 SSH 采集失败：" + str(e)[:100]
            result.append(entry)
            continue
        last_inv = parse_saved(entry.get("inventoryAt"))
        if not last_inv or (now_local() - last_inv) > INV_MAX_AGE:
            try:
                inv = ssh_ps(ip, dev["user"], ENC_INVENTORY, 90)
                entry["inventory"] = {
                    "osCaption": inv.get("osCaption", ""),
                    "software": inv.get("software", []),
                    "services": inv.get("services", []),
                    "startup": inv.get("startup", []),
                    "containers": inv.get("containers", []),
                }
                entry["inventoryAt"] = fmt(now_local())
            except Exception:
                pass  # keep old inventory; retry next round
        result.append(entry)
    payload = {
        "devices": result,
        "collectedAt": fmt(now_local()),
        "source": "ssh pull (read-only powershell) + local linux",
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, OUT)
    ok = sum(1 for d in result if d["collectionStatus"] == "ok")
    print(f"detail: {ok}/{len(result)} ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
