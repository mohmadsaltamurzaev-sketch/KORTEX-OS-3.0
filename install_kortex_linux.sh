#!/usr/bin/env bash
set -euo pipefail
if [ "$EUID" -ne 0 ]; then
  echo "Запустите с правами root: sudo bash install_kortex_linux.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p /opt/kortex-os/assets
cp "$SCRIPT_DIR/kortex_os.html" /opt/kortex-os/index.html
[ -d "$SCRIPT_DIR/assets" ] && cp -r "$SCRIPT_DIR/assets/." /opt/kortex-os/assets/
if [ -f "$SCRIPT_DIR/system/kortexd.py" ]; then
  cp "$SCRIPT_DIR/system/kortexd.py" /opt/kortex-os/kortexd.py
  chmod +x /opt/kortex-os/kortexd.py
fi

apt-get update -y
apt-get install -y xorg openbox python3 curl || true
apt-get install -y chromium || apt-get install -y chromium-browser || true

cat << 'EOF' > /usr/local/bin/kortex-session
#!/usr/bin/env bash
xset -dpms; xset s off; xset s noblank
if [ -f /opt/kortex-os/kortexd.py ] && ! curl -fsS http://127.0.0.1:7777/api/info >/dev/null 2>&1; then
  nohup python3 /opt/kortex-os/kortexd.py >/dev/null 2>&1 &
  sleep 1
fi
openbox-session &
sleep 1
BROWSER=$(command -v chromium || command -v chromium-browser || command -v google-chrome)
exec "$BROWSER" --kiosk "file:///opt/kortex-os/index.html" --allow-file-access-from-files --disable-features=BlockInsecurePrivateNetworkRequests,Translate,TranslateUI --no-first-run --noerrdialogs --disable-infobars --disable-session-crashed-bubble
EOF
chmod +x /usr/local/bin/kortex-session

mkdir -p /usr/share/xsessions
cat << 'EOF' > /usr/share/xsessions/kortex-os.desktop
[Desktop Entry]
Name=KORTEX OS 3.0
Exec=/usr/local/bin/kortex-session
Type=Application
EOF
echo "[OK] KORTEX OS 3.0 установлена. Выберите сессию KORTEX OS 3.0 на экране входа."
