#!/usr/bin/env python3
"""(mt309 note-mt309-z18) The daily free-space check for an unattended run: chonk's disks, imac2's (the server's saves)
and pogwin's (OBS). One JSON line; exit 1 when a disk is under its floor or a machine does not answer.
  tools/mt/disk_check.py [--floor-gb 100] [--imac imac.local] [--pogwin pogwin]"""
import argparse
import json
import os
import shutil
import subprocess
import sys


def gb(n): return round(n / 2**30, 1)


def ssh(host, cmd, stdin=None):
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, cmd], input=stdin,
                       capture_output=True, text=True, timeout=60)
    if r.returncode: raise RuntimeError((r.stderr or r.stdout).strip()[:200])
    return r.stdout


def df_lines(out):
    """free/total GB per mount from `df -k -P` output."""
    rows = {}
    for line in out.splitlines()[1:]:
        f = line.split()
        if len(f) >= 6 and f[0].startswith("/dev/"):
            rows[" ".join(f[5:])] = dict(free_gb=gb(int(f[3]) * 1024), total_gb=gb(int(f[1]) * 1024))
    return rows


def chonk():
    rows = {}
    for m in ["/"] + [os.path.join("/Volumes", v) for v in ("Expansion",) if os.path.ismount(os.path.join("/Volumes", v))]:
        u = shutil.disk_usage(m); rows[m] = dict(free_gb=gb(u.free), total_gb=gb(u.total))
    return rows


def imac(host):
    rows = df_lines(ssh(host, "df -k -P"))
    return {m: v for m, v in rows.items() if m == "/System/Volumes/Data" or m.startswith("/Volumes/")}


def pogwin(host):
    ps = ("Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Used -ne $null } | "
          "ForEach-Object { '{0} {1} {2}' -f $_.Name, $_.Free, ($_.Used + $_.Free) }\n")
    rows = {}
    for line in ssh(host, "powershell -NoProfile -Command -", ps).splitlines():
        f = line.split()
        if len(f) == 3 and f[1].isdigit() and int(f[2]) > 0:
            rows[f[0] + ":"] = dict(free_gb=gb(int(f[1])), total_gb=gb(int(f[2])))
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--floor-gb", type=float, default=100)
    p.add_argument("--imac", default="imac.local")
    p.add_argument("--pogwin", default="pogwin")
    a = p.parse_args()
    out, low, errors = {}, [], {}
    for name, fn in (("chonk", chonk), ("imac2", lambda: imac(a.imac)), ("pogwin", lambda: pogwin(a.pogwin))):
        try:
            out[name] = fn()
            low += [f"{name} {m}: {v['free_gb']} GB free" for m, v in out[name].items() if v["free_gb"] < a.floor_gb]
        except Exception as e:
            errors[name] = str(e)[:200]
    print(json.dumps(dict(ok=not low and not errors, low=low, errors=errors, floor_gb=a.floor_gb, disks=out)))
    sys.exit(0 if not low and not errors else 1)


if __name__ == "__main__":
    main()
