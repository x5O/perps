#!/usr/bin/env bash
# Pulls the latest version from GitHub and installs it. Runs every 30 seconds via
# sparsity-update.timer, or by hand: sudo /opt/sparsity/update.sh
set -eu
# one run at a time: the timer and a manual run must not fetch at once
exec 9>/run/sparsity-update.lock
flock -n 9 || exit 0
APP=/opt/sparsity
SRCDIR=$APP/src
cd "$SRCDIR"
# API keys (LLM narrative) live in /etc/sparsity/env, loaded by the service
U=/etc/systemd/system/sparsity.service
if [ ! -f /etc/sparsity/env ]; then
  printf '%s\n' "# One per line, for example:" "# OPENROUTER_API_KEY=sk-or-..." "# OPENROUTER_MODEL=deepseek/deepseek-chat" > /etc/sparsity/env
  chmod 600 /etc/sparsity/env
fi
if [ -f "$U" ] && ! grep -q '^EnvironmentFile=' "$U"; then
  sed -i 's#^\[Service\]#[Service]\nEnvironmentFile=-/etc/sparsity/env#' "$U"
  systemctl daemon-reload
  systemctl restart sparsity
  echo "Service now reads API keys from /etc/sparsity/env"
fi
# keep the timer at 30 seconds (older installs used 5 minutes)
T=/etc/systemd/system/sparsity-update.timer
if [ -f "$T" ] && ! grep -q '^OnUnitActiveSec=30s' "$T"; then
  sed -i 's/^OnBootSec=.*/OnBootSec=30s/; s/^OnUnitActiveSec=.*/OnUnitActiveSec=30s\nAccuracySec=1s/' "$T"
  systemctl daemon-reload
  systemctl restart sparsity-update.timer
  echo "Update check now runs every 30 seconds"
fi
OLD="$(git rev-parse HEAD)"
git fetch --quiet --depth 1 origin main
NEW="$(git rev-parse origin/main)"
[ "$OLD" = "$NEW" ] && exit 0
git reset --quiet --hard origin/main
CHANGED="$(git diff --name-only "$OLD" "$NEW" 2>/dev/null || echo all)"
install -m 644 -o sparsity -g sparsity sparsity-perps.html sparsity_feed.py "$APP/"
install -m 755 update.sh "$APP/update.sh"
if echo "$CHANGED" | grep -qE 'sparsity_feed.py|all'; then
  systemctl restart sparsity
  echo "Updated to ${NEW:0:7}, feed restarted"
else
  echo "Updated to ${NEW:0:7}"
fi
