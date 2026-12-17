#!/usr/bin/env bash
# Run on YOUR Ubuntu machine. Copies the files to the server and installs or updates.
# Usage: ./deploy.sh root@SERVER_IP [your.domain.com]
# Run it again any time you get a new sparsity-perps.html or sparsity_feed.py.
set -euo pipefail
HOST="${1:?Usage: ./deploy.sh root@SERVER_IP [your.domain.com]}"
DOMAIN="${2:-}"
DIR="$(cd "$(dirname "$0")" && pwd)"
ssh "$HOST" "mkdir -p /tmp/sparsity-install"
scp "$DIR/sparsity_feed.py" "$DIR/sparsity-perps.html" "$DIR/install.sh" "$HOST:/tmp/sparsity-install/"
ssh -t "$HOST" "sudo bash /tmp/sparsity-install/install.sh $DOMAIN"
