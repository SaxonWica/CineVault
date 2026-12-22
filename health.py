"""Disk health of a catalogue drive: which physical disk holds it and what that disk says about itself.

Two sources, both read-only:
- Windows' storage API (PowerShell Get-PhysicalDisk / Get-StorageReliabilityCounter): health status, and with
  administrator rights temperature, power-on hours and error counts. Always there, but coarse: a disk usually
  stays "Healthy" until it is nearly dead.
- smartmontools' smartctl (free, installed separately), when found: the SMART attributes that warn early
  (reallocated, pending and uncorrectable sectors). Needs administrator rights on Windows; USB enclosures that
  hide SMART are tried again as SAT.

A drive on a share of this computer (\\\\saxonnuc\\JK4TBSERIESB) is followed to the share's local folder, so the
disk is found when CineVault runs on the machine the disks are attached to. Shares of other computers cannot
be checked.
"""
import base64
import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# SMART attributes that predict failure (ATA ids) and what to call them.
WATCH_ATTRS = {5: "Reallocated sectors", 187: "Reported uncorrectable errors", 196: "Reallocation events",
               197: "Pending sectors", 198: "Uncorrectable sectors"}
INFO_ATTRS = {199: "Cable (CRC) errors", 10: "Spin retries"}
HOT_C = 55


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _own_names():
    names = {"localhost", "127.0.0.1", "."}
    try:
        host = socket.gethostname()
        names |= {host.lower(), socket.getfqdn().lower()}
        names |= {i[4][0] for i in socket.getaddrinfo(host, None)}
    except OSError:
        pass
    return names


def share_path(share):
    """The local folder of a share of this computer, from the registry (readable without administrator rights)."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Services\LanmanServer\Shares") as k:
            i = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(k, i)
                except OSError:
                    return None
                i += 1
                if name.lower() == share.lower():
                    for line in value if isinstance(value, list) else [value]:
                        if line.lower().startswith("path="):
                            return line[5:]
    except OSError:
        return None


def local_path(root):
    """(local path, problem): a share of this computer becomes its local folder; another computer's share or a
    mapped network letter cannot be followed to a disk."""
    if root.startswith("\\\\"):
        parts = root.strip("\\").split("\\")
        if len(parts) < 2:
            return None, "Not a share path."
        host, share = parts[0], parts[1]
        if host.lower() not in _own_names():
            return None, f"This drive is a share of {host}. Disk health can only be read on the computer the disk is attached to."
        p = share_path(share)
        if not p:
            return None, f"Could not find the folder of the share {share} on this computer."
        return os.path.join(p, *parts[2:]), None
    try:
        if ctypes.windll.kernel32.GetDriveTypeW(os.path.splitdrive(root)[0] + "\\") == 4:   # DRIVE_REMOTE
            return None, f"{root} is a network drive. Disk health can only be read on the computer the disk is attached to."
    except Exception:
        pass
    return root, None


def volume_guid(path):
    """\\\\?\\Volume{...}\\ of the volume a local path is on (also for disks mounted in a folder)."""
    k = ctypes.windll.kernel32
    buf = ctypes.create_unicode_buffer(1024)
    if not k.GetVolumePathNameW(path, buf, 1024):
        return None
    mount = buf.value if buf.value.endswith("\\") else buf.value + "\\"
    out = ctypes.create_unicode_buffer(100)
    if not k.GetVolumeNameForVolumeMountPointW(mount, out, 100):
        return None
    return out.value


PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$vol = '%VOL%'
$p = Get-Partition | Where-Object { $_.AccessPaths -contains $vol } | Select-Object -First 1
if (-not $p) { '{"error":"partition"}'; exit }
$d = Get-Disk -Number $p.DiskNumber
$pd = Get-PhysicalDisk | Where-Object { $_.DeviceId -eq [string]$p.DiskNumber } | Select-Object -First 1
$rc = $null
if ($pd) { try { $rc = $pd | Get-StorageReliabilityCounter } catch {} }
[ordered]@{
  number = $p.DiskNumber; model = $d.FriendlyName; serial = "$($d.SerialNumber)".Trim(); bus = [string]$d.BusType
  size = $d.Size; health = [string]$pd.HealthStatus; operational = ($pd.OperationalStatus -join ', ')
  media = [string]$pd.MediaType
  temperature = $rc.Temperature; power_on_hours = $rc.PowerOnHours
  read_errors = $rc.ReadErrorsUncorrected; write_errors = $rc.WriteErrorsUncorrected; wear = $rc.Wear
} | ConvertTo-Json -Compress
"""


def windows_disk(vol):
    script = PS_SCRIPT.replace("%VOL%", vol.replace("'", "''"))
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                           creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": f"Windows did not answer: {e}"}
    out = r.stdout.strip().splitlines()
    try:
        return json.loads(out[-1]) if out else {"error": (r.stderr or "no answer").strip()[:300]}
    except ValueError:
        return {"error": (r.stdout + r.stderr).strip()[:300]}


def find_smartctl(configured=None):
    for p in (configured, shutil.which("smartctl"),
              os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "smartmontools", "bin", "smartctl.exe"),
              os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "smartmontools", "bin", "smartctl.exe")):
        if p and os.path.isfile(p):
            return p
    return None


def _smartctl(exe, number, dtype=None):
    args = [exe, "-j", "-a"] + (["-d", dtype] if dtype else []) + [f"/dev/pd{number}"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                           creationflags=NO_WINDOW)
        return json.loads(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return {"_error": str(e)}


def _has_smart(j):
    return "smart_status" in j or "ata_smart_attributes" in j or "nvme_smart_health_information_log" in j


def smart(exe, number):
    """SMART facts from smartctl's JSON, or {'error': ...}."""
    j = _smartctl(exe, number)
    if not _has_smart(j):
        j2 = _smartctl(exe, number, "sat")          # USB bridges that need SAT pass-through
        if _has_smart(j2):
            j = j2
    if "_error" in j:
        return {"error": f"smartctl failed: {j['_error']}"}
    msgs = [m.get("string", "") for m in (j.get("smartctl") or {}).get("messages", [])]
    if not _has_smart(j):
        status = (j.get("smartctl") or {}).get("exit_status", 0)
        if status & 2:
            why = ("smartctl could not open the disk: CineVault needs to run as administrator to read SMART."
                   if not is_admin() else "smartctl could not open the disk.")
        else:
            why = "The disk (or its USB enclosure) does not pass SMART data through."
        return {"error": why, "messages": msgs[:3]}
    out = {"passed": (j.get("smart_status") or {}).get("passed"),
           "temperature": (j.get("temperature") or {}).get("current"),
           "power_on_hours": (j.get("power_on_time") or {}).get("hours"),
           "power_cycles": j.get("power_cycle_count"),
           "model": j.get("model_name"), "serial": j.get("serial_number"), "family": j.get("model_family"),
           "firmware": j.get("firmware_version"), "device_type": (j.get("device") or {}).get("type"),
           "counts": {}, "info": {}}
    for a in (j.get("ata_smart_attributes") or {}).get("table", []):
        raw = (a.get("raw") or {}).get("value")
        if raw is None:
            continue
        if a.get("id") in WATCH_ATTRS:
            out["counts"][WATCH_ATTRS[a["id"]]] = raw & 0xFFFFFFFF        # some vendors pack extra bytes above
        elif a.get("id") in INFO_ATTRS:
            out["info"][INFO_ATTRS[a["id"]]] = raw & 0xFFFFFFFF
        if a.get("when_failed") in ("now", "past"):
            out.setdefault("failed_attrs", []).append(f"{a.get('name')} ({a['when_failed']})")
    nv = j.get("nvme_smart_health_information_log")
    if nv:
        out["counts"]["Media errors"] = nv.get("media_errors", 0)
        if nv.get("critical_warning"):
            out["counts"]["Critical warnings"] = nv["critical_warning"]
        out["info"]["Life used"] = f"{nv.get('percentage_used', 0)}%"
        out["temperature"] = out["temperature"] or nv.get("temperature")
        out["power_on_hours"] = out["power_on_hours"] or nv.get("power_on_hours")
    return out


def relevel(h):
    """A stored check judged by today's rules (a past temperature limit used to count as failing)."""
    sm = (h or {}).get("smart")
    if h and sm and "error" not in sm and sm.get("failed_attrs"):
        h = dict(h)
        h["level"], h["reasons"] = verdict(h.get("windows"), sm)
    return h


def verdict(win, sm, previous=None):
    """('ok' | 'watch' | 'failing' | 'unknown', reasons)."""
    level, reasons = "ok", []

    def bump(to, why):
        nonlocal level
        order = ["unknown", "ok", "watch", "failing"]
        if order.index(to) > order.index(level):
            level = to
        reasons.append(why)

    if sm and "error" not in sm:
        if sm.get("passed") is False:
            bump("failing", "The disk's own SMART check says it is failing. Copy what matters off it now.")
        for a in sm.get("failed_attrs", []):
            if "temperature" in a.lower() and a.endswith("(past)"):
                # it got too hot at some time: a warning, not a disk wearing out
                bump("watch", f"The disk was hotter than its limit at some time ({a}). Give it more air.")
            else:
                bump("failing", f"SMART attribute past its limit: {a}.")
        prev = ((previous or {}).get("smart") or {}).get("counts") or {}
        for name, n in sm["counts"].items():
            if n:
                rose = prev.get(name) is not None and n > prev[name]
                bump("watch", f"{name}: {n}" + (f" (was {prev[name]} at the last check)" if rose else "") + ".")
    h = (win or {}).get("health")
    if h == "Unhealthy":
        bump("failing", "Windows reports the disk as Unhealthy.")
    elif h == "Warning":
        bump("watch", "Windows reports a warning for the disk.")
    temp = (sm or {}).get("temperature") if sm and "error" not in sm else None
    temp = temp or (win or {}).get("temperature")
    if temp and temp >= HOT_C:
        bump("watch", f"Running hot: {temp} °C.")
    for k, label in (("read_errors", "Uncorrected read errors"), ("write_errors", "Uncorrected write errors")):
        if (win or {}).get(k):
            bump("watch", f"{label} (Windows): {win[k]}.")
    if level == "ok" and not reasons and not (sm and "error" not in sm) and h not in ("Healthy",):
        level = "unknown"
    return level, reasons


def check(root, smartctl_path=None, previous=None):
    """Everything known about the disk under a drive root now."""
    out = {"root": root, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"), "admin": is_admin()}
    if sys.platform != "win32":
        out.update(level="unknown", problem="Disk health is only read on Windows.")
        return out
    path, problem = local_path(root)
    if problem:
        out.update(level="unknown", problem=problem)
        return out
    out["local_path"] = path
    vol = volume_guid(path)
    if not vol:
        out.update(level="unknown", problem=f"Could not find the volume of {path}.")
        return out
    win = windows_disk(vol)
    out["windows"] = win
    if win.get("error"):
        out.update(level="unknown", problem="Windows could not say which disk holds this drive"
                   + ("." if win["error"] == "partition" else f": {win['error']}"))
        return out
    exe = find_smartctl(smartctl_path)
    out["smartctl"] = bool(exe)
    out["smart"] = smart(exe, win["number"]) if exe else None
    out["level"], out["reasons"] = verdict(win, out["smart"], previous)
    return out


# Brand from the disk's model family or model name ("WDC WD40EZRZ-00GXCB0", "ST4000DM004-2CV104", "WD My Book").
BRANDS = [("western digital", "WD"), ("wdc", "WD"), ("wd", "WD"), ("seagate", "Seagate"), ("st", "Seagate"),
          ("toshiba", "Toshiba"), ("hgst", "HGST"), ("hitachi", "Hitachi"), ("samsung", "Samsung"),
          ("crucial", "Crucial"), ("kingston", "Kingston"), ("sandisk", "SanDisk"), ("intel", "Intel"),
          ("lacie", "LaCie"), ("maxtor", "Maxtor"), ("micron", "Micron"), ("sk hynix", "SK hynix")]


def brand_of(*names):
    import re
    for name in names:
        n = (name or "").strip().lower()
        for key, brand in BRANDS:
            if key == "st":
                if re.match(r"st\d", n):
                    return brand
            elif re.match(rf"{re.escape(key)}(?![a-z])", n) or (key == "wd" and re.match(r"wd\d", n)):
                return brand
    return None


def disk_facts(result):
    """{brand, model, serial, purchased} the check learned about the disk, for filling a drive's empty fields.
    SMART's model and serial are the disk's own; Windows' may be the USB enclosure's. purchased counts the
    power-on hours back from today, so it is the latest the disk can have been bought (it was not always on)."""
    from datetime import date, timedelta
    w = result.get("windows") or {}
    sm = result.get("smart") if result.get("smart") and "error" not in result["smart"] else {}
    model = (sm.get("model") or w.get("model") or "").strip()
    out = {"brand": brand_of(sm.get("family"), model, w.get("model")), "model": model or None,
           "serial": (sm.get("serial") or w.get("serial") or "").strip().rstrip(".") or None}
    hours = sm.get("power_on_hours") or w.get("power_on_hours")
    if hours:
        out["purchased"] = (date.today() - timedelta(hours=int(hours))).isoformat()
    return {k: v for k, v in out.items() if v}
