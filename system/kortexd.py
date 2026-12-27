#!/usr/bin/env python3
"""KORTEX OS 3.0 Native System Bridge & UI Daemon."""
import json
import mimetypes
import os
import pwd
import re
import shlex
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

WEB_ROOT = Path("/opt/kortex-os")
STATUS_FILE = Path("/run/kortex-install-status.json")
INSTALLER_BIN = Path("/usr/local/bin/kortex-install")

PROTECTED_RM_PATHS = {
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib32",
    "/lib64", "/media", "/mnt", "/opt", "/opt/kortex-os", "/proc",
    "/root", "/run", "/sbin", "/srv", "/sys", "/tmp", "/usr", "/var",
}

_cpu_prev = None
_net_prev = None
_install_lock = threading.Lock()
_install_proc = None
_store_lock = threading.Lock()
_store_status = {"busy": False, "last": "", "app": ""}
_cache_lock = threading.Lock()
_ui_lock = threading.Lock()
_ui_hits = 0
_sys_cache = {
    "drivers": [],
    "disks": [],
    "wifi": {"enabled": True, "ssid": "", "signal": 0, "ip": "", "iface": "", "rx_kbps": 0.0, "tx_kbps": 0.0},
    "volume": {"percent": 70, "muted": False},
    "battery": {"present": False, "percent": 100, "status": "AC"},
    "brightness": {"supported": False, "percent": 100},
}

STORE_PKG_MAP = {
    "chrome": {
        "bins": ["google-chrome-stable", "google-chrome"],
        "apt_pkg": "google-chrome-stable",
        "deb_url": "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb",
        "flatpak_id": "",
        "launch": "google-chrome --no-first-run",
    },
    "steam": {
        "bins": ["steam"],
        "apt_pkg": "steam-installer",
        "deb_url": "",
        "flatpak_id": "com.valvesoftware.Steam",
        "launch": "steam",
    },
    "telegram": {
        "bins": ["telegram-desktop", "Telegram"],
        "apt_pkg": "telegram-desktop",
        "deb_url": "",
        "flatpak_id": "org.telegram.desktop",
        "launch": "telegram-desktop",
    },
    "vlc": {
        "bins": ["vlc"],
        "apt_pkg": "vlc",
        "deb_url": "",
        "flatpak_id": "org.videolan.VLC",
        "launch": "vlc",
    },
    "vscode": {
        "bins": ["code"],
        "apt_pkg": "code",
        "deb_url": "https://code.visualstudio.com/sha/download?build=stable&os=linux-deb-x64",
        "flatpak_id": "com.visualstudio.code",
        "launch": "code",
    },
    "discord": {
        "bins": ["discord", "Discord"],
        "apt_pkg": "discord",
        "deb_url": "https://discord.com/api/download?platform=linux&format=deb",
        "flatpak_id": "com.discordapp.Discord",
        "launch": "discord",
    },
}


def run(cmd, timeout=10, extra_env=None):
    try:
        env = {**os.environ, "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"}
        if extra_env:
            env.update(extra_env)
        p = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            env=env,
        )
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return 1, "", str(e)


def get_x_user():
    if Path("/home/kortex").is_dir():
        return "kortex"
    for d in Path("/home").iterdir():
        if d.is_dir() and (d / ".xinitrc").exists():
            return d.name
    return "kortex"


def get_user_ids(username):
    try:
        pw = pwd.getpwnam(username)
        return pw.pw_uid, pw.pw_gid, pw.pw_dir
    except KeyError:
        return 0, 0, "/root"


def _chown_if_user_path(path: Path):
    user = get_x_user()
    uid, gid, home = get_user_ids(user)
    if str(path).startswith(home) and uid > 0:
        try:
            os.chown(path, uid, gid)
        except Exception:
            pass


def read_cpu_pct():
    global _cpu_prev
    try:
        line = Path("/proc/stat").read_text().splitlines()[0]
        nums = [int(x) for x in line.split()[1:]]
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums)
        if _cpu_prev is None:
            _cpu_prev = (total, idle)
            return 10
        dt = total - _cpu_prev[0]
        di = idle - _cpu_prev[1]
        _cpu_prev = (total, idle)
        if dt <= 0:
            return 6
        return max(1, min(100, round(100 * (1 - di / dt))))
    except Exception:
        return 12


def read_mem_info():
    total_kb, avail_kb = 4096 * 1024, 2048 * 1024
    try:
        for ln in Path("/proc/meminfo").read_text().splitlines():
            if ln.startswith("MemTotal:"):
                total_kb = int(ln.split()[1])
            elif ln.startswith("MemAvailable:"):
                avail_kb = int(ln.split()[1])
    except Exception:
        pass
    used_kb = max(0, total_kb - avail_kb)
    return round(total_kb / 1024), round(used_kb / 1024)


def read_cpu_model():
    try:
        for ln in Path("/proc/cpuinfo").read_text().splitlines():
            if ln.startswith("model name"):
                return ln.split(":", 1)[1].strip()
    except Exception:
        pass
    return os.uname().machine


def read_battery():
    try:
        for bat in sorted(Path("/sys/class/power_supply").glob("BAT*")):
            cap = (bat / "capacity").read_text().strip()
            st = (bat / "status").read_text().strip()
            return {"present": True, "percent": int(cap), "status": st}
    except Exception:
        pass
    return {"present": False, "percent": 100, "status": "AC"}


def get_backlight_dir():
    bl_root = Path("/sys/class/backlight")
    if not bl_root.exists():
        return None
    dirs = sorted(bl_root.iterdir())
    return dirs[0] if dirs else None


def read_brightness():
    d = get_backlight_dir()
    if not d:
        return {"supported": False, "percent": 100}
    try:
        cur = int((d / "brightness").read_text().strip())
        mx = max(1, int((d / "max_brightness").read_text().strip()))
        return {"supported": True, "percent": max(10, min(100, round(cur * 100 / mx)))}
    except Exception:
        return {"supported": False, "percent": 100}


def set_brightness(pct: int):
    d = get_backlight_dir()
    if not d:
        return False
    try:
        mx = max(1, int((d / "max_brightness").read_text().strip()))
        val = max(1, min(mx, round(mx * max(10, min(100, pct)) / 100)))
        (d / "brightness").write_text(str(val))
        return True
    except Exception:
        return False


def read_volume():
    user = get_x_user()
    uid, _, _ = get_user_ids(user)
    if shutil.which("pactl") and uid > 0:
        rc, out, _ = run(
            ["su", "-", user, "-c", f"XDG_RUNTIME_DIR=/run/user/{uid} pactl get-sink-volume @DEFAULT_SINK@"],
            timeout=3,
        )
        if rc == 0:
            m = re.search(r"(\d+)%", out)
            rc2, m_out, _ = run(
                ["su", "-", user, "-c", f"XDG_RUNTIME_DIR=/run/user/{uid} pactl get-sink-mute @DEFAULT_SINK@"],
                timeout=3,
            )
            muted = "yes" in m_out.lower() if rc2 == 0 else False
            if m:
                return {"percent": min(100, int(m.group(1))), "muted": muted}
    rc, out, _ = run(["amixer", "get", "Master"], timeout=3)
    if rc == 0:
        m = re.search(r"\[(\d+)%\]", out)
        muted = "[off]" in out
        if m:
            return {"percent": int(m.group(1)), "muted": muted}
    return {"percent": 70, "muted": False}


def set_volume(pct: int):
    pct = max(0, min(100, int(pct)))
    user = get_x_user()
    uid, _, _ = get_user_ids(user)
    if shutil.which("pactl") and uid > 0:
        rc, _, _ = run(
            [
                "su", "-", user, "-c",
                f"XDG_RUNTIME_DIR=/run/user/{uid} pactl set-sink-mute @DEFAULT_SINK@ 0 && "
                f"XDG_RUNTIME_DIR=/run/user/{uid} pactl set-sink-volume @DEFAULT_SINK@ {pct}%",
            ],
            timeout=3,
        )
        if rc == 0:
            return True
    run(["amixer", "sset", "Master", "unmute"], timeout=3)
    rc, _, _ = run(["amixer", "sset", "Master", f"{pct}%"], timeout=3)
    return rc == 0


def read_net_rates():
    global _net_prev
    now = time.monotonic()
    rx_total = 0
    tx_total = 0
    primary_iface = ""
    try:
        lines = Path("/proc/net/dev").read_text().splitlines()[2:]
        for ln in lines:
            if ":" not in ln:
                continue
            iface, rest = ln.split(":", 1)
            iface = iface.strip()
            if iface == "lo":
                continue
            vals = rest.split()
            if len(vals) < 10:
                continue
            rx_b = int(vals[0])
            tx_b = int(vals[8])
            if not primary_iface or iface.startswith(("wl", "wlan")):
                primary_iface = iface
            rx_total += rx_b
            tx_total += tx_b
    except Exception:
        pass

    rx_kbps = 0.0
    tx_kbps = 0.0
    if _net_prev is not None:
        dt = max(0.1, now - _net_prev[0])
        if rx_total >= _net_prev[1] and tx_total >= _net_prev[2]:
            rx_kbps = round((rx_total - _net_prev[1]) / 1024.0 / dt, 1)
            tx_kbps = round((tx_total - _net_prev[2]) / 1024.0 / dt, 1)
    _net_prev = (now, rx_total, tx_total)
    return primary_iface, rx_kbps, tx_kbps


def read_wifi():
    rc, radio, _ = run(["nmcli", "radio", "wifi"], timeout=3)
    enabled = radio.strip() == "enabled"
    ssid = ""
    signal = 0
    ip = ""
    if enabled:
        rc2, out, _ = run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"], timeout=4)
        if rc2 == 0:
            for ln in out.splitlines():
                if ln.startswith("yes:"):
                    parts = ln.split(":")
                    if len(parts) >= 3:
                        ssid = parts[1]
                        try:
                            signal = int(parts[2])
                        except ValueError:
                            signal = 80
                    break
    rc3, ip_out, _ = run(["hostname", "-I"], timeout=2)
    if rc3 == 0 and ip_out.strip():
        ip = ip_out.strip().split()[0]
    iface, rx_kbps, tx_kbps = read_net_rates()
    return {
        "enabled": enabled,
        "ssid": ssid,
        "signal": signal,
        "ip": ip,
        "iface": iface,
        "rx_kbps": rx_kbps,
        "tx_kbps": tx_kbps,
    }


def scan_wifi():
    run(["nmcli", "dev", "wifi", "rescan"], timeout=5)
    rc, out, _ = run(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"], timeout=6)
    if rc != 0:
        return []
    nets = {}
    for ln in out.splitlines():
        parts = re.split(r"(?<!\\):", ln)
        if len(parts) < 4:
            continue
        in_use = parts[0].strip() == "*"
        ssid = parts[1].replace("\\:", ":").strip()
        if not ssid:
            continue
        try:
            sig = int(parts[2])
        except ValueError:
            sig = 0
        sec = parts[3].strip() or "Open"
        prev = nets.get(ssid)
        if not prev or in_use or sig > prev["signal"]:
            nets[ssid] = {"in_use": in_use, "ssid": ssid, "signal": sig, "security": sec}
    return sorted(nets.values(), key=lambda x: (not x["in_use"], -x["signal"]))


def read_drivers():
    rc, out, _ = run(["lspci", "-k"], timeout=4)
    if rc != 0:
        return []
    items = []
    cur = None
    for ln in out.splitlines():
        if not ln.startswith("\t") and not ln.startswith(" "):
            if cur:
                items.append(cur)
            cur = {"name": ln.strip(), "driver": "kernel"}
        elif cur and "Kernel driver in use:" in ln:
            cur["driver"] = ln.split(":", 1)[1].strip()
    if cur:
        items.append(cur)
    return items[:14]


def _get_live_disk():
    for mnt in ("/run/live/medium", "/lib/live/mount/medium", "/"):
        rc, out, _ = run(["findmnt", "-n", "-o", "SOURCE", mnt], timeout=3)
        src = out.strip()
        if rc == 0 and src.startswith("/dev/"):
            rc2, pk, _ = run(["lsblk", "-no", "PKNAME", src], timeout=3)
            pk = pk.strip()
            if rc2 == 0 and pk:
                return f"/dev/{pk}"
            if re.match(r"^/dev/(nvme\d+n\d+|mmcblk\d+)p\d+$", src):
                return re.sub(r"p\d+$", "", src)
            if re.match(r"^/dev/(sd|vd|hd|xvd)[a-z]+\d+$", src):
                return re.sub(r"\d+$", "", src)
            return src
    return ""


def get_disks():
    live_disk = _get_live_disk()
    rc, out, _ = run(["lsblk", "-J", "-b", "-d", "-o", "NAME,SIZE,MODEL,TRAN,RM,RO,TYPE"], timeout=4)
    if rc == 0:
        try:
            info = json.loads(out)
            result = []
            for dev in info.get("blockdevices", []):
                if dev.get("type") != "disk":
                    continue
                name = dev.get("name", "")
                if not name or name.startswith(("loop", "ram", "zram")):
                    continue
                path = f"/dev/{name}"
                size = int(dev.get("size") or 0)
                if size < 1024 * 1024 * 512:
                    continue
                result.append({
                    "path": path,
                    "name": name,
                    "size_bytes": size,
                    "size_gb": round(size / (1024 ** 3), 1),
                    "model": (dev.get("model") or "Generic Disk").strip(),
                    "tran": (dev.get("tran") or "").strip(),
                    "removable": str(dev.get("rm")).lower() in ("1", "true"),
                    "readonly": str(dev.get("ro")).lower() in ("1", "true"),
                    "is_live_media": (path == live_disk),
                })
            return result
        except Exception:
            pass
    if INSTALLER_BIN.exists():
        rc, out, _ = run([str(INSTALLER_BIN), "--list-disks"], timeout=5)
        if rc == 0:
            try:
                return json.loads(out)
            except Exception:
                pass
    return []


def get_boot_mode():
    if Path("/run/live/medium").exists() or Path("/lib/live/mount/medium").exists():
        return "live"
    return "installed"


def read_procs():
    rc, out, _ = run(["ps", "-eo", "pid,comm,%cpu,%mem", "--sort=-%cpu"], timeout=4)
    procs = []
    if rc == 0:
        for ln in out.splitlines()[1:15]:
            parts = ln.split()
            if len(parts) >= 4:
                procs.append({
                    "pid": int(parts[0]),
                    "name": parts[1],
                    "cpu": parts[2] + "%",
                    "mem": parts[3] + "%",
                })
    st = os.statvfs("/")
    disk_total = round((st.f_blocks * st.f_frsize) / (1024 ** 3), 1)
    disk_free = round((st.f_bavail * st.f_frsize) / (1024 ** 3), 1)
    return {"procs": procs, "disk_total_gb": disk_total, "disk_free_gb": disk_free}


def _check_store_installed(app_id, meta):
    for b in meta.get("bins", []):
        if shutil.which(b):
            return True
    fid = meta.get("flatpak_id", "")
    if fid and shutil.which("flatpak"):
        rc, out, _ = run(["flatpak", "info", fid], timeout=4)
        if rc == 0 and out.strip():
            return True
    return False


def _install_store_app(app_id, meta):
    fid = meta.get("flatpak_id", "")
    deb_url = meta.get("deb_url", "")
    apt_pkg = meta.get("apt_pkg", "")

    run(["apt-get", "update", "-y"], timeout=90)

    # 1. Official .deb download (Google Chrome / VS Code / Discord)
    if deb_url:
        deb_file = f"/tmp/kortex_store_{app_id}.deb"
        rc_dl, _, err_dl = run(["curl", "-fsSL", "-o", deb_file, deb_url], timeout=240)
        if rc_dl == 0 and Path(deb_file).exists() and Path(deb_file).stat().st_size > 1024 * 100:
            rc_in, out_in, err_in = run(["apt-get", "install", "-y", "--no-install-recommends", deb_file], timeout=300)
            try:
                Path(deb_file).unlink()
            except Exception:
                pass
            if rc_in == 0:
                return True, f"{apt_pkg} установлен"
            last_err = (err_in or out_in)[:220]
        else:
            last_err = (err_dl or "Ошибка загрузки .deb")[:220]
    else:
        # 2. Debian apt repository (VLC / Telegram / Steam)
        rc_in, out_in, err_in = run(["apt-get", "install", "-y", "--no-install-recommends", apt_pkg], timeout=360)
        if rc_in == 0:
            return True, f"{apt_pkg} установлен через apt"
        last_err = (err_in or out_in)[:220]

    # 3. Flatpak / Flathub fallback when available
    if fid and shutil.which("flatpak"):
        run(["flatpak", "remote-add", "--if-not-exists", "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo"], timeout=30)
        rc_fp, out_fp, err_fp = run(["flatpak", "install", "-y", "--noninteractive", "flathub", fid], timeout=420)
        if rc_fp == 0:
            return True, f"{app_id} установлен через Flatpak"
        last_err = (err_fp or out_fp)[:220]

    return False, last_err


def _launch_store_app(app_id, meta):
    user = get_x_user()
    uid, _, _ = get_user_ids(user)
    env_str = f"DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/{uid}"
    for b in meta.get("bins", []):
        if shutil.which(b):
            cmd = meta["launch"]
            subprocess.Popen(
                ["su", "-", user, "-c", f"{env_str} nohup {cmd} >/dev/null 2>&1 &"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, f"Запуск {b}..."
    fid = meta.get("flatpak_id", "")
    if fid and shutil.which("flatpak"):
        subprocess.Popen(
            ["su", "-", user, "-c", f"{env_str} nohup flatpak run {shlex.quote(fid)} >/dev/null 2>&1 &"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, f"Запуск {fid} (Flatpak)..."
    return False, "Приложение ещё не установлено"


def start_install(payload):
    global _install_proc
    with _install_lock:
        if _install_proc and _install_proc.poll() is None:
            return False, "Установка уже выполняется"
        disk = str(payload.get("disk", "")).strip()
        user = str(payload.get("username", "kortex")).strip() or "kortex"
        pw = str(payload.get("password", "kortex"))
        host = str(payload.get("hostname", "kortex-laptop")).strip() or "kortex-laptop"
        if not disk.startswith("/dev/"):
            return False, "Не указан целевой диск"
        if STATUS_FILE.exists():
            try:
                STATUS_FILE.unlink()
            except Exception:
                pass
        _install_proc = subprocess.Popen(
            [str(INSTALLER_BIN), "--disk", disk, "--user", user, "--password", pw, "--hostname", host],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, "Установка запущена"


def fs_list_dir(raw_path: str):
    home = f"/home/{get_x_user()}"
    target = Path(raw_path.strip() or home)
    try:
        target = target.resolve()
    except Exception:
        target = Path(home)
    if not target.is_dir():
        target = Path(home) if Path(home).is_dir() else Path("/")

    entries = []
    try:
        for item in target.iterdir():
            name = item.name
            if name.startswith(".") and str(target) == "/":
                continue
            try:
                st = item.stat()
                is_dir = item.is_dir()
                entries.append({
                    "name": name,
                    "path": str(item),
                    "type": "dir" if is_dir else "file",
                    "size": 0 if is_dir else int(st.st_size),
                    "mtime": int(st.st_mtime),
                })
            except Exception:
                continue
    except Exception as e:
        return {"ok": False, "error": str(e), "path": str(target), "entries": []}

    entries.sort(key=lambda x: (0 if x["type"] == "dir" else 1, x["name"].lower()))
    vfs_stat = os.statvfs(str(target))
    free_gb = round((vfs_stat.f_bavail * vfs_stat.f_frsize) / (1024 ** 3), 1)
    total_gb = round((vfs_stat.f_blocks * vfs_stat.f_frsize) / (1024 ** 3), 1)
    return {
        "ok": True,
        "path": str(target),
        "home": home,
        "parent": str(target.parent) if str(target) != "/" else "/",
        "free_gb": free_gb,
        "total_gb": total_gb,
        "entries": entries[:500],
    }


def _refresh_cache_loop():
    drivers = read_drivers()
    disks = get_disks()
    with _cache_lock:
        _sys_cache["drivers"] = drivers
        _sys_cache["disks"] = disks
    while True:
        try:
            w = read_wifi()
            v = read_volume()
            b = read_battery()
            br = read_brightness()
            d = get_disks()
            with _cache_lock:
                _sys_cache["wifi"] = w
                _sys_cache["volume"] = v
                _sys_cache["battery"] = b
                _sys_cache["brightness"] = br
                _sys_cache["disks"] = d
        except Exception:
            pass
        time.sleep(3)


class KortexHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        return

    def _cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Kortex-UI")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 2 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        global _ui_hits
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query or "")

        if path == "/api/info":
            if self.headers.get("X-Kortex-UI") == "1":
                with _ui_lock:
                    _ui_hits += 1
            ram_total, ram_used = read_mem_info()
            uptime_sec = 0
            try:
                uptime_sec = int(float(Path("/proc/uptime").read_text().split()[0]))
            except Exception:
                pass
            with _cache_lock:
                snap = dict(_sys_cache)
            with _ui_lock:
                hits = _ui_hits
            return self.send_json(200, {
                "native": True,
                "version": "3.0.0",
                "ui_hits": hits,
                "home_dir": f"/home/{get_x_user()}",
                "boot_mode": get_boot_mode(),
                "firmware": "uefi" if Path("/sys/firmware/efi").exists() else "bios",
                "hostname": os.uname().nodename,
                "kernel": os.uname().release,
                "arch": os.uname().machine,
                "cpu_model": read_cpu_model(),
                "cpu_cores": os.cpu_count() or 2,
                "cpu_pct": read_cpu_pct(),
                "ram_total_mb": ram_total,
                "ram_used_mb": ram_used,
                "uptime_sec": uptime_sec,
                "battery": snap["battery"],
                "brightness": snap["brightness"],
                "volume": snap["volume"],
                "wifi": snap["wifi"],
                "drivers": snap["drivers"],
            })

        if path == "/api/ui_hits":
            with _ui_lock:
                hits = _ui_hits
            return self.send_json(200, {"hits": hits})

        if path == "/api/procs":
            return self.send_json(200, read_procs())

        if path == "/api/fs/list":
            req_path = (qs.get("path") or [""])[0]
            return self.send_json(200, fs_list_dir(req_path))

        if path == "/api/fs/read":
            req_path = (qs.get("path") or [""])[0]
            p = Path(req_path)
            if not req_path or not p.is_file():
                return self.send_json(404, {"ok": False, "error": "Файл не найден"})
            try:
                raw = p.read_bytes()[:512 * 1024]
                if b"\x00" in raw[:4096]:
                    return self.send_json(200, {"ok": True, "binary": True, "path": str(p), "name": p.name, "content": ""})
                return self.send_json(200, {"ok": True, "binary": False, "path": str(p), "name": p.name, "content": raw.decode("utf-8", errors="replace")})
            except Exception as e:
                return self.send_json(500, {"ok": False, "error": str(e)})

        if path == "/api/disks":
            if "refresh" in qs:
                disks = get_disks()
                with _cache_lock:
                    _sys_cache["disks"] = disks
            else:
                with _cache_lock:
                    disks = list(_sys_cache.get("disks") or [])
                if not disks:
                    disks = get_disks()
                    with _cache_lock:
                        _sys_cache["disks"] = disks
            return self.send_json(200, {"disks": disks, "boot_mode": get_boot_mode()})

        if path == "/api/install/status":
            if STATUS_FILE.exists():
                try:
                    return self.send_json(200, json.loads(STATUS_FILE.read_text(encoding="utf-8")))
                except Exception:
                    pass
            return self.send_json(200, {"state": "idle", "percent": 0, "step": "idle", "message": "", "logs": []})

        if path == "/api/wifi/scan":
            return self.send_json(200, {"networks": scan_wifi(), "wifi": read_wifi()})

        if path == "/api/store":
            installed = {app_id: _check_store_installed(app_id, meta) for app_id, meta in STORE_PKG_MAP.items()}
            return self.send_json(200, {"installed": installed, "busy": _store_status["busy"], "last": _store_status["last"], "app": _store_status["app"]})

        rel = path.lstrip("/") or "index.html"
        target = (WEB_ROOT / rel).resolve()
        if not str(target).startswith(str(WEB_ROOT.resolve())) or not target.is_file():
            self.send_response(404)
            self._cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if rel == "index.html":
            ua = (self.headers.get("User-Agent") or "").lower()
            if "curl" not in ua:
                with _ui_lock:
                    _ui_hits += 1

        data = target.read_bytes()
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self._cors_headers()
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        body = self.read_json()

        if path == "/api/fs/write":
            raw_p = str(body.get("path", "")).strip()
            content = str(body.get("content", ""))
            if not raw_p or raw_p in PROTECTED_RM_PATHS:
                return self.send_json(400, {"ok": False, "error": "Некорректный путь"})
            p = Path(raw_p)
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
                _chown_if_user_path(p)
                return self.send_json(200, {"ok": True, "path": str(p)})
            except Exception as e:
                return self.send_json(500, {"ok": False, "error": str(e)})

        if path == "/api/fs/mkdir":
            raw_p = str(body.get("path", "")).strip()
            if not raw_p or raw_p in PROTECTED_RM_PATHS:
                return self.send_json(400, {"ok": False, "error": "Некорректный путь"})
            p = Path(raw_p)
            try:
                p.mkdir(parents=True, exist_ok=True)
                _chown_if_user_path(p)
                return self.send_json(200, {"ok": True, "path": str(p)})
            except Exception as e:
                return self.send_json(500, {"ok": False, "error": str(e)})

        if path == "/api/fs/rm":
            raw_p = str(body.get("path", "")).strip()
            if not raw_p:
                return self.send_json(400, {"ok": False, "error": "Не указан путь"})
            try:
                p = Path(raw_p).resolve()
            except Exception:
                return self.send_json(400, {"ok": False, "error": "Некорректный путь"})
            if str(p) in PROTECTED_RM_PATHS:
                return self.send_json(403, {"ok": False, "error": "Системная директория защищена"})
            try:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p)
                elif p.exists() or p.is_symlink():
                    p.unlink()
                return self.send_json(200, {"ok": True})
            except Exception as e:
                return self.send_json(500, {"ok": False, "error": str(e)})

        if path == "/api/fs/open":
            raw_p = str(body.get("path", "")).strip()
            p = Path(raw_p)
            if not raw_p or not p.exists():
                return self.send_json(404, {"ok": False, "error": "Файл не найден"})
            user = get_x_user()
            uid, _, _ = get_user_ids(user)
            subprocess.Popen(
                ["su", "-", user, "-c", f"DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/{uid} nohup xdg-open {shlex.quote(str(p))} >/dev/null 2>&1 &"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return self.send_json(200, {"ok": True})

        if path == "/api/install":
            ok, msg = start_install(body)
            return self.send_json(200 if ok else 400, {"ok": ok, "message": msg})

        if path == "/api/wifi/toggle":
            en = bool(body.get("enabled", True))
            rc, _, err = run(["nmcli", "radio", "wifi", "on" if en else "off"], timeout=5)
            return self.send_json(200, {"ok": rc == 0, "wifi": read_wifi(), "error": err.strip()})

        if path == "/api/wifi/connect":
            ssid = str(body.get("ssid", "")).strip()
            pw = str(body.get("password", ""))
            if not ssid:
                return self.send_json(400, {"ok": False, "error": "Укажите имя сети SSID"})
            cmd = ["nmcli", "dev", "wifi", "connect", ssid]
            if pw:
                cmd += ["password", pw]
            rc, out, err = run(cmd, timeout=25)
            return self.send_json(200, {"ok": rc == 0, "output": (out + err).strip(), "wifi": read_wifi()})

        if path == "/api/brightness":
            pct = int(body.get("percent", 100))
            return self.send_json(200, {"ok": set_brightness(pct), "brightness": read_brightness()})

        if path == "/api/volume":
            pct = int(body.get("percent", 70))
            return self.send_json(200, {"ok": set_volume(pct), "volume": read_volume()})

        if path == "/api/kblayout":
            layout = "ru" if body.get("layout") == "ru" else "us"
            order = "ru,us" if layout == "ru" else "us,ru"
            user = get_x_user()
            run(["su", "-", user, "-c", f"DISPLAY=:0 setxkbmap -layout {order} -option grp:alt_shift_toggle"], timeout=3)
            return self.send_json(200, {"ok": True, "layout": layout})

        if path == "/api/exec":
            user = get_x_user()
            uid, gid, home = get_user_ids(user)
            cmd = str(body.get("cmd", "")).strip()
            cwd = str(body.get("cwd", home)).strip() or home
            if not Path(cwd).is_dir():
                cwd = home if Path(home).is_dir() else "/"
            if not cmd:
                return self.send_json(200, {"ok": True, "code": 0, "stdout": "", "stderr": "", "cwd": cwd})
            wrapped = f'{cmd}\n__rc=$?\nprintf "\\n__KORTEX_CWD__:%s\\n" "$PWD"\nexit $__rc'

            def drop_privs():
                if uid > 0:
                    os.setgid(gid)
                    os.setuid(uid)

            exec_env = {
                **os.environ,
                "HOME": home,
                "USER": user,
                "LOGNAME": user,
                "DISPLAY": ":0",
                "XDG_RUNTIME_DIR": f"/run/user/{uid}",
                "TERM": "xterm-256color",
            }
            try:
                p = subprocess.run(
                    ["/bin/bash", "-c", wrapped],
                    cwd=cwd,
                    env=exec_env,
                    preexec_fn=drop_privs,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=25,
                )
                out = p.stdout
                new_cwd = cwd
                m = re.search(r"\n?__KORTEX_CWD__:([^\n]+)\n?$", out)
                if m:
                    new_cwd = m.group(1).strip() or cwd
                    out = out[:m.start()]
                return self.send_json(200, {
                    "ok": p.returncode == 0,
                    "code": p.returncode,
                    "stdout": out[:16000],
                    "stderr": p.stderr[:8000],
                    "cwd": new_cwd,
                })
            except subprocess.TimeoutExpired:
                return self.send_json(200, {"ok": False, "code": 124, "stdout": "", "stderr": "Таймаут выполнения команды (25с)", "cwd": cwd})

        if path == "/api/store":
            action = str(body.get("action", ""))
            app_id = str(body.get("id", ""))
            meta = STORE_PKG_MAP.get(app_id)
            if not meta:
                return self.send_json(400, {"ok": False, "message": "Неизвестный пакет"})
            if action == "launch":
                ok, msg = _launch_store_app(app_id, meta)
                return self.send_json(200 if ok else 400, {"ok": ok, "message": msg})
            if action in ("install", "remove"):
                if _store_status["busy"]:
                    return self.send_json(409, {"ok": False, "message": "Пакетный менеджер занят"})

                def worker():
                    with _store_lock:
                        _store_status["busy"] = True
                        _store_status["app"] = app_id
                        _store_status["last"] = f"Выполняется {action} для {app_id}..."
                        try:
                            if action == "install":
                                _, msg = _install_store_app(app_id, meta)
                                _store_status["last"] = msg
                            else:
                                rc, out, err = run(["apt-get", "remove", "-y", meta["apt_pkg"]], timeout=120)
                                fid = meta.get("flatpak_id", "")
                                if rc != 0 and fid and shutil.which("flatpak"):
                                    rc, out, err = run(["flatpak", "uninstall", "-y", "--noninteractive", fid], timeout=120)
                                _store_status["last"] = "Удалено" if rc == 0 else (err or out)[:200]
                        finally:
                            _store_status["busy"] = False
                            _store_status["app"] = ""

                threading.Thread(target=worker, daemon=True).start()
                return self.send_json(200, {"ok": True, "message": f"Операция {action} для {app_id} запущена"})

        if path == "/api/power":
            action = str(body.get("action", ""))
            if action not in ("reboot", "poweroff"):
                return self.send_json(400, {"ok": False})

            def do_pow():
                time.sleep(0.6)
                subprocess.Popen(["systemctl", action])

            threading.Thread(target=do_pow, daemon=True).start()
            return self.send_json(200, {"ok": True})

        return self.send_json(404, {"ok": False, "error": "Unknown API route"})


def main():
    threading.Thread(target=_refresh_cache_loop, daemon=True).start()
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer(("127.0.0.1", 7777), KortexHandler)
    print("KORTEX OS 3.0 daemon listening on http://127.0.0.1:7777", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
