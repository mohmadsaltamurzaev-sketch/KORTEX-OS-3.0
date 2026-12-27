#!/usr/bin/env bash
set -euo pipefail

echo "======================================================"
echo "  KORTEX OS 3.0 — Сборщик загрузочного ISO (BIOS+UEFI)"
echo "======================================================"

if [ "$EUID" -ne 0 ]; then
  echo "[!] Запустите с правами root: sudo bash build_kortex_iso.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORK_DIR="${WORK_DIR:-$SCRIPT_DIR/kortex_iso_build}"
OUT_ISO="${OUT_ISO:-$SCRIPT_DIR/KORTEX_OS_3.0.iso}"

if [ ! -f "$SCRIPT_DIR/kortex_os.html" ]; then
  echo "[!] Файл kortex_os.html не найден рядом со скриптом."
  exit 1
fi

echo "[1/5] Установка инструментов сборки (mmdebstrap, debootstrap, squashfs-tools, xorriso, grub)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \
  mmdebstrap debootstrap squashfs-tools xorriso \
  grub-pc-bin grub-efi-amd64-bin grub2-common mtools dosfstools ca-certificates

rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR/chroot" "$WORK_DIR/image/live" "$WORK_DIR/image/boot/grub"

echo "[2/5] Скачивание базовой системы Debian Bookworm (amd64)..."
if command -v mmdebstrap >/dev/null 2>&1; then
  mmdebstrap --variant=minbase --arch=amd64 \
    --components="main,contrib,non-free,non-free-firmware" \
    bookworm "$WORK_DIR/chroot" http://deb.debian.org/debian/
else
  debootstrap --arch=amd64 --variant=minbase bookworm "$WORK_DIR/chroot" http://deb.debian.org/debian/
fi

echo "[3/5] Установка ядра, Wi-Fi/GPU драйверов, Chromium и KORTEX OS 3.0..."
mkdir -p "$WORK_DIR/chroot/opt/kortex-os/assets"
cp "$SCRIPT_DIR/kortex_os.html" "$WORK_DIR/chroot/opt/kortex-os/index.html"
if [ -d "$SCRIPT_DIR/assets" ]; then
  cp -r "$SCRIPT_DIR/assets/." "$WORK_DIR/chroot/opt/kortex-os/assets/"
fi

if [ -f "$SCRIPT_DIR/system/kortexd.py" ]; then
  cp "$SCRIPT_DIR/system/kortexd.py" "$WORK_DIR/chroot/opt/kortex-os/kortexd.py"
  chmod +x "$WORK_DIR/chroot/opt/kortex-os/kortexd.py"
fi

if [ -f "$SCRIPT_DIR/system/kortex-install" ]; then
  mkdir -p "$WORK_DIR/chroot/usr/local/bin"
  cp "$SCRIPT_DIR/system/kortex-install" "$WORK_DIR/chroot/usr/local/bin/kortex-install"
  chmod +x "$WORK_DIR/chroot/usr/local/bin/kortex-install"
fi

if [ -f "$SCRIPT_DIR/system/kortexd.service" ]; then
  mkdir -p "$WORK_DIR/chroot/etc/systemd/system"
  cp "$SCRIPT_DIR/system/kortexd.service" "$WORK_DIR/chroot/etc/systemd/system/kortexd.service"
fi

mkdir -p "$WORK_DIR/chroot/etc/X11/xorg.conf.d"
[ -f "$SCRIPT_DIR/system/40-libinput.conf" ] && cp "$SCRIPT_DIR/system/40-libinput.conf" "$WORK_DIR/chroot/etc/X11/xorg.conf.d/40-libinput.conf"
[ -f "$SCRIPT_DIR/system/00-keyboard.conf" ] && cp "$SCRIPT_DIR/system/00-keyboard.conf" "$WORK_DIR/chroot/etc/X11/xorg.conf.d/00-keyboard.conf"

mount --bind /dev "$WORK_DIR/chroot/dev"
mount --bind /dev/pts "$WORK_DIR/chroot/dev/pts"
mount --bind /run "$WORK_DIR/chroot/run"
mount -t proc none "$WORK_DIR/chroot/proc"
mount -t sysfs none "$WORK_DIR/chroot/sys"

cleanup_mounts() {
  set +e
  umount -lf "$WORK_DIR/chroot/sys" 2>/dev/null
  umount -lf "$WORK_DIR/chroot/proc" 2>/dev/null
  umount -lf "$WORK_DIR/chroot/run" 2>/dev/null
  umount -lf "$WORK_DIR/chroot/dev/pts" 2>/dev/null
  umount -lf "$WORK_DIR/chroot/dev" 2>/dev/null
}
trap cleanup_mounts EXIT

chroot "$WORK_DIR/chroot" /bin/bash -e << 'CHROOT_EOF'
export DEBIAN_FRONTEND=noninteractive
export LC_ALL=C
echo "kortex-os" > /etc/hostname

cat << 'HOSTS' > /etc/hosts
127.0.0.1	localhost
127.0.1.1	kortex-os
HOSTS

cat << 'SOURCES' > /etc/apt/sources.list
deb http://deb.debian.org/debian bookworm main contrib non-free non-free-firmware
deb http://deb.debian.org/debian-security bookworm-security main contrib non-free non-free-firmware
deb http://deb.debian.org/debian bookworm-updates main contrib non-free non-free-firmware
SOURCES

dpkg --add-architecture i386 || true
apt-get update -y
apt-get install -y --no-install-recommends \
  linux-image-amd64 live-boot systemd-sysv udev dbus dbus-x11 \
  network-manager wpasupplicant wireless-tools rfkill \
  firmware-linux-free firmware-iwlwifi firmware-atheros firmware-realtek firmware-brcm80211 firmware-misc-nonfree \
  xserver-xorg xserver-xorg-input-libinput xserver-xorg-video-all xserver-xorg-video-intel xserver-xorg-video-fbdev xserver-xorg-video-vesa \
  xinit openbox chromium mesa-utils libgl1-mesa-dri mesa-vulkan-drivers \
  pipewire pipewire-pulse wireplumber pipewire-alsa dbus-user-session pulseaudio-utils alsa-utils \
  flatpak fonts-dejavu-core fonts-jetbrains-mono \
  sudo curl python3 pciutils usbutils nano locales \
  parted gdisk dosfstools e2fsprogs squashfs-tools \
  grub2-common grub-pc-bin grub-efi-amd64-bin efibootmgr

flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo >/dev/null 2>&1 || true

mkdir -p /etc/initramfs-tools
cat << 'MODS' >> /etc/initramfs-tools/modules
squashfs
overlay
loop
usb-storage
uas
ehci-pci
uhci-hcd
ohci-hcd
xhci-pci
sd_mod
sr_mod
ahci
ata_piix
ata_generic
MODS
update-initramfs -u -k all || true

# Locales RU + EN
sed -i 's/^# *en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/' /etc/locale.gen
sed -i 's/^# *ru_RU.UTF-8 UTF-8/ru_RU.UTF-8 UTF-8/' /etc/locale.gen
locale-gen
echo 'LANG=ru_RU.UTF-8' > /etc/default/locale

# User & permissions
useradd -m -s /bin/bash -G sudo,audio,video,netdev,plugdev kortex || true
echo "kortex:kortex" | chpasswd
echo "root:kortex" | chpasswd
echo "kortex ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/kortex
chmod 440 /etc/sudoers.d/kortex

# Enable core services
systemctl enable NetworkManager || true
systemctl enable kortexd.service || true

# Auto-login on tty1
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat << 'AUTOLOGIN' > /etc/systemd/system/getty@tty1.service.d/override.conf
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin kortex --noclear %I $TERM
AUTOLOGIN

# Openbox config without borders on Chromium desktop shell
mkdir -p /home/kortex/.config/openbox
if [ -f /etc/xdg/openbox/rc.xml ]; then
  python3 - << 'PYOPENBOX'
from pathlib import Path
p = Path("/etc/xdg/openbox/rc.xml")
txt = p.read_text(encoding="utf-8")
rule = """<application class="Chromium*">
      <decor>no</decor>
      <maximized>true</maximized>
    </application>
    <application class="chromium*">
      <decor>no</decor>
      <maximized>true</maximized>
    </application>"""
txt = txt.replace("</applications>", f"  {rule}\n  </applications>")
Path("/home/kortex/.config/openbox/rc.xml").write_text(txt, encoding="utf-8")
PYOPENBOX
fi

mkdir -p /etc/X11
cat << 'XWRAP' > /etc/X11/Xwrapper.config
allowed_users=anybody
needs_root_rights=yes
XWRAP

# KORTEX OS 3.0 X11 startup
cat << 'XINITRC' > /home/kortex/.xinitrc
#!/usr/bin/env bash
export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
if command -v xset >/dev/null 2>&1; then
  xset -dpms
  xset s off
  xset s noblank
fi
setxkbmap -layout us,ru -option grp:alt_shift_toggle || true
if ! pgrep -u kortex -x pipewire >/dev/null 2>&1; then
  (pipewire >/dev/null 2>&1 & sleep 0.2; pipewire-pulse >/dev/null 2>&1 & sleep 0.2; wireplumber >/dev/null 2>&1 &)
fi
openbox-session &
sleep 3

for i in $(seq 1 40); do
  if curl -fsS --max-time 2 http://127.0.0.1:7777/api/info >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

clean_prefs() {
  local DDIR="/home/kortex/.config/chromium/Default"
  local PREFS="$DDIR/Preferences"
  mkdir -p "$DDIR"
  if [ -f "$PREFS" ]; then
    sed -i 's/"exited_cleanly":false/"exited_cleanly":true/g; s/"exit_type":"Crashed"/"exit_type":"Normal"/g' "$PREFS" 2>/dev/null || true
  else
    printf '{"translate":{"enabled":false},"browser":{"has_seen_welcome_page":true}}\n' > "$PREFS" 2>/dev/null || true
  fi
}

read_ui_hits() {
  curl -fsS --max-time 2 http://127.0.0.1:7777/api/ui_hits 2>/dev/null | sed -n 's/.*"hits":[[:space:]]*\([0-9]*\).*/\1/p'
}

CHROME_BASE_ARGS=(
  --kiosk "file:///opt/kortex-os/index.html"
  --allow-file-access-from-files
  --no-sandbox --test-type
  --disable-dev-shm-usage --password-store=basic
  --disable-features=BlockInsecurePrivateNetworkRequests,Translate,TranslateUI --lang=ru
  --no-first-run --no-default-browser-check --noerrdialogs
  --disable-session-crashed-bubble
)

for attempt in 1 2 3 4 5 6; do
  clean_prefs
  H0=$(read_ui_hits)
  [ -n "$H0" ] || H0=0

  GPU_FLAGS=""
  if [ "$attempt" -ge 2 ] || grep -q "nomodeset" /proc/cmdline 2>/dev/null || lspci -n 2>/dev/null | grep -qiE "1234:1111|15ad:0405|1b36:0100"; then
    GPU_FLAGS="--disable-gpu --disable-gpu-rasterization"
  fi

  chromium "${CHROME_BASE_ARGS[@]}" $GPU_FLAGS &
  CPID=$!

  OK=0
  for i in $(seq 1 110); do
    if ! kill -0 "$CPID" 2>/dev/null; then
      break
    fi
    H1=$(read_ui_hits)
    if [ -n "$H1" ] && [ "$H1" != "$H0" ]; then
      OK=1
      break
    fi
    sleep 0.5
  done

  if [ "$OK" = "1" ]; then
    wait "$CPID"
    break
  fi

  kill -9 "$CPID" 2>/dev/null || true
  pkill -9 chrom 2>/dev/null || true
  sleep 1
done
XINITRC
chmod +x /home/kortex/.xinitrc

cat << 'PROFILE' > /home/kortex/.bash_profile
if [ -f ~/.bashrc ]; then . ~/.bashrc; fi
if grep -q "kortex.console=1" /proc/cmdline 2>/dev/null; then
  echo ""
  echo "=== KORTEX OS 3.0 Console / Installer Mode ==="
  echo "Install to laptop disk: sudo kortex-install"
  echo "Launch desktop UI:      startx"
  echo ""
elif [ -z "${DISPLAY:-}" ] && [ "$(tty)" = "/dev/tty1" ]; then
  exec startx
fi
PROFILE

fc-cache -f || true
chown -R kortex:kortex /home/kortex

# Clean apt caches to reduce ISO size
apt-get clean
rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*
CHROOT_EOF

cleanup_mounts

echo "[4/5] Сжатие файловой системы SquashFS (zstd)..."
cp "$WORK_DIR/chroot/boot/vmlinuz-"* "$WORK_DIR/image/live/vmlinuz"
cp "$WORK_DIR/chroot/boot/initrd.img-"* "$WORK_DIR/image/live/initrd"
mksquashfs "$WORK_DIR/chroot" "$WORK_DIR/image/live/filesystem.squashfs" -comp zstd -Xcompression-level 12

mkdir -p "$WORK_DIR/image/boot/grub/fonts"
cp -r /usr/lib/grub/i386-pc "$WORK_DIR/image/boot/grub/i386-pc"
cp -r /usr/lib/grub/x86_64-efi "$WORK_DIR/image/boot/grub/x86_64-efi"
[ -f /usr/share/grub/unicode.pf2 ] && cp /usr/share/grub/unicode.pf2 "$WORK_DIR/image/boot/grub/fonts/unicode.pf2"

MOD_DATE="$(date -u +%Y%m%d%H%M%S00)"
ISO_UUID="${MOD_DATE:0:4}-${MOD_DATE:4:2}-${MOD_DATE:6:2}-${MOD_DATE:8:2}-${MOD_DATE:10:2}-${MOD_DATE:12:2}-${MOD_DATE:14:2}"

cat << EOF > "$WORK_DIR/early.cfg"
search --no-floppy --set=root --file /live/vmlinuz
search --no-floppy --fs-uuid --set=root ${ISO_UUID}
set prefix=(\$root)/boot/grub
EOF

grub-mkimage \
  -O i386-pc-eltorito \
  -c "$WORK_DIR/early.cfg" \
  -p /boot/grub \
  -d /usr/lib/grub/i386-pc \
  -o "$WORK_DIR/image/boot/grub/i386-pc/eltorito.img" \
  biosdisk iso9660 part_msdos part_gpt fat ext2 linux search search_fs_uuid search_fs_file configfile normal echo test all_video gfxterm

grub-mkimage \
  -O x86_64-efi \
  -c "$WORK_DIR/early.cfg" \
  -p /boot/grub \
  -d /usr/lib/grub/x86_64-efi \
  -o "$WORK_DIR/bootx64.efi" \
  iso9660 part_msdos part_gpt fat ext2 linux search search_fs_uuid search_fs_file configfile normal echo test efi_gop efi_uga all_video gfxterm

mkdir -p "$WORK_DIR/image/EFI/BOOT"
cp "$WORK_DIR/bootx64.efi" "$WORK_DIR/image/EFI/BOOT/BOOTX64.EFI"

dd if=/dev/zero of="$WORK_DIR/efi.img" bs=1M count=4 status=none
mkfs.vfat -F 12 -n KORTEX_EFI "$WORK_DIR/efi.img" >/dev/null
mmd -i "$WORK_DIR/efi.img" ::/EFI ::/EFI/BOOT
mcopy -i "$WORK_DIR/efi.img" "$WORK_DIR/bootx64.efi" ::/EFI/BOOT/BOOTX64.EFI

cat << 'GRUB' > "$WORK_DIR/image/boot/grub/grub.cfg"
insmod part_msdos
insmod part_gpt
insmod iso9660
insmod search_fs_file
insmod linux
if [ "${grub_platform}" = "efi" ]; then
    insmod efi_gop
    insmod efi_uga
fi
if [ ! -f /live/vmlinuz ]; then
    search --no-floppy --set=root --file /live/vmlinuz
fi

set default="0"
set timeout=4

menuentry "KORTEX OS 3.0 (Live USB & Laptop Installer)" {
    linux /live/vmlinuz boot=live rootdelay=3 quiet
    initrd /live/initrd
}

menuentry "KORTEX OS 3.0 (Safe Graphics / nomodeset)" {
    insmod all_video
    set gfxpayload=keep
    linux /live/vmlinuz boot=live rootdelay=3 nomodeset
    initrd /live/initrd
}

menuentry "KORTEX OS 3.0 (Console Installer / Recovery)" {
    linux /live/vmlinuz boot=live rootdelay=3 kortex.console=1
    initrd /live/initrd
}
GRUB

echo "[5/5] Генерация гибридного ISO (BIOS + UEFI) -> $OUT_ISO"
xorriso -as mkisofs \
  -r -J -joliet-long -l \
  -volid "KORTEX_OS_3" \
  --modification-date="${MOD_DATE}" \
  -b boot/grub/i386-pc/eltorito.img \
  -no-emul-boot -boot-load-size 4 -boot-info-table --grub2-boot-info \
  --grub2-mbr /usr/lib/grub/i386-pc/boot_hybrid.img \
  -partition_offset 16 \
  -iso_mbr_part_type 0x17 \
  --mbr-force-bootable \
  -append_partition 2 0xef "$WORK_DIR/efi.img" \
  -eltorito-alt-boot \
  -e --interval:appended_partition_2:all:: \
  -no-emul-boot \
  --sort-weight 1000 /live/vmlinuz \
  --sort-weight 900 /live/initrd \
  --sort-weight 800 /boot \
  --sort-weight -1000 /live/filesystem.squashfs \
  -o "$OUT_ISO" \
  "$WORK_DIR/image"

echo ""
echo "======================================================"
echo "  ГОТОВО! Образ создан: $OUT_ISO"
ls -lh "$OUT_ISO"
echo "  Запишите его на флешку через Rufus и загружайтесь."
echo "======================================================"
