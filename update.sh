#!/usr/bin/env bash
# Pulls the latest version from GitHub and installs it. Runs every 5 minutes via
# sparsity-update.timer, or by hand: sudo /opt/sparsity/update.sh
set -eu
APP=/opt/sparsity
SRCDIR=$APP/src
cd "$SRCDIR"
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
if echo "$CHANGED" | grep -q install.sh; then
  echo "install.sh changed. Run: cd $SRCDIR && sudo bash install.sh"
fi
