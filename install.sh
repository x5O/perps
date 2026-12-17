#!/usr/bin/env bash
# Sparsity Perps server install. Runs ON the server (Ubuntu 22.04 or 24.04).
# Usage: sudo bash install.sh [your.domain.com]
#   No domain: uses <ip>.sslip.io, which points at the server's IP, so HTTPS still works.
#   RESET_PASSWORD=1 sudo bash install.sh   makes a new password.
#   SEC_UA="Your Name you@mail.com" bash install.sh   identifies you to SEC EDGAR (equity fundamentals).
# Run from a git clone of the repo and it also sets up auto-updates from GitHub every 30 seconds.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo."; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"
APP=/opt/sparsity
ETC=/etc/sparsity
USER_NAME="${SPARSITY_USER:-sparsity}"
DOMAIN="${1:-}"

for f in sparsity_feed.py sparsity-perps.html; do
  [ -f "$SRC/$f" ] || { echo "Missing $f next to install.sh"; exit 1; }
done

echo "==> Packages"
export DEBIAN_FRONTEND=noninteractive
echo "    (waits if Ubuntu is still running its own updates)"
APT="apt-get -o DPkg::Lock::Timeout=900"
$APT update -y
$APT install -y python3 curl ufw gnupg apt-transport-https git

if ! command -v caddy >/dev/null; then
  echo "==> Caddy (HTTPS + password)"
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  $APT update -y
  $APT install -y caddy
fi

if [ -z "$DOMAIN" ]; then
  IP="$(curl -fsS4 --max-time 10 https://api.ipify.org || hostname -I | awk '{print $1}')"
  DOMAIN="${IP//./-}.sslip.io"
fi

echo "==> App files in $APP"
id sparsity >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin sparsity
mkdir -p "$APP/data" "$ETC"
install -m 644 "$SRC/sparsity_feed.py" "$SRC/sparsity-perps.html" "$APP/"
chown -R sparsity:sparsity "$APP"

if [ -d "$SRC/.git" ]; then
  echo "==> Auto-update from GitHub"
  REMOTE="$(git -C "$SRC" remote get-url origin | sed -E 's#https://[^@]*@#https://#')"
  if [ -f "$ETC/gh_token" ] && [ "${RESET_TOKEN:-0}" != "1" ]; then
    TOKEN="$(cat "$ETC/gh_token")"
  else
    echo "    Paste a GitHub token with read access to this repo (input is hidden), then Enter."
    echo "    Public repo? Just press Enter."
    read -rs TOKEN
    echo
    printf '%s' "$TOKEN" > "$ETC/gh_token"
    chmod 600 "$ETC/gh_token"
  fi
  if [ -n "$TOKEN" ]; then AUTH_URL="${REMOTE/https:\/\//https://x-access-token:$TOKEN@}"; else AUTH_URL="$REMOTE"; fi
  rm -rf "$APP/src"
  git clone --quiet --depth 1 --branch main "$AUTH_URL" "$APP/src"
  chmod 700 "$APP/src"
  install -m 755 "$APP/src/update.sh" "$APP/update.sh"
  cat > /etc/systemd/system/sparsity-update.service <<UNIT
[Unit]
Description=Pull Sparsity Perps updates from GitHub

[Service]
Type=oneshot
ExecStart=$APP/update.sh
UNIT
  cat > /etc/systemd/system/sparsity-update.timer <<UNIT
[Unit]
Description=Check GitHub for Sparsity Perps updates every 30 seconds

[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=1s

[Install]
WantedBy=timers.target
UNIT
  AUTOUPDATE=1
fi

if [ ! -f "$ETC/env" ]; then
  printf '%s\n' "# API keys for the LLM narrative, one per line, for example:" "# OPENROUTER_API_KEY=sk-or-..." "# OPENROUTER_MODEL=deepseek/deepseek-chat" > "$ETC/env"
  chmod 600 "$ETC/env"
fi

echo "==> Service"
cat > /etc/systemd/system/sparsity.service <<EOF
[Unit]
Description=Sparsity Perps feed and page
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=-/etc/sparsity/env
User=sparsity
WorkingDirectory=$APP
Environment=SPARSITY_SERVER=1
Environment=SPARSITY_DATA=$APP/data
Environment=PYTHONUNBUFFERED=1
Environment="SPARSITY_SEC_UA=${SEC_UA:-SparsityPerps research tool admin@localhost}"
ExecStart=/usr/bin/python3 $APP/sparsity_feed.py 8787 150
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$APP/data
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

echo "==> Password"
NEWPASS=""
if [ ! -f "$ETC/auth.hash" ] || [ "${RESET_PASSWORD:-0}" = "1" ]; then
  NEWPASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(15))')"
  caddy hash-password --plaintext "$NEWPASS" > "$ETC/auth.hash"
  chmod 600 "$ETC/auth.hash"
fi
HASH="$(cat "$ETC/auth.hash")"

cat > /etc/caddy/Caddyfile <<EOF
$DOMAIN {
	encode gzip
	basic_auth {
		$USER_NAME $HASH
	}
	reverse_proxy 127.0.0.1:8787
}
EOF
echo "$DOMAIN" > "$ETC/domain"

echo "==> Firewall"
if grep -q "Status: active" <<<"$(ufw status)"; then
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
  echo "    opened 80 and 443 in ufw"
else
  echo "    ufw is off, left as it is (other apps on this server keep their ports)"
fi

echo "==> Ports 80 and 443"
BUSY="$(ss -ltnpH '( sport = :80 or sport = :443 )' 2>/dev/null | grep -v caddy || true)"
if [ -n "$BUSY" ]; then
  echo "Something else already listens on port 80 or 443:"
  echo "$BUSY"
  echo "Caddy needs both. Stop that service, or put Sparsity behind your existing web server"
  echo "by proxying a domain to 127.0.0.1:8787. The feed service itself is installed and running."
  systemctl daemon-reload; systemctl enable --now sparsity >/dev/null; systemctl restart sparsity
  exit 1
fi

systemctl daemon-reload
systemctl enable --now sparsity >/dev/null
systemctl restart sparsity
if [ "${AUTOUPDATE:-0}" = "1" ]; then
  systemctl enable --now sparsity-update.timer >/dev/null
  echo "Auto-update: on, checks GitHub every 30 seconds"
fi
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl enable caddy >/dev/null
systemctl reload caddy || systemctl restart caddy

sleep 2
if systemctl is-active --quiet sparsity; then
  echo "Feed service: running"
else
  echo "Feed service failed:"; journalctl -u sparsity -n 30 --no-pager; exit 1
fi

echo
echo "Sparsity Perps is live at  https://$DOMAIN"
echo "User:      $USER_NAME"
if [ -n "$NEWPASS" ]; then
  echo "Password:  $NEWPASS"
  echo "Save it now. It is not shown again (RESET_PASSWORD=1 makes a new one)."
else
  echo "Password:  unchanged"
fi
echo "The first HTTPS load can take up to a minute while the certificate is issued."
