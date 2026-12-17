# Sparsity Perps

Perp trading desk for crypto and Hyperliquid equity perps: chart with the trade plan drawn on it,
perp engine (positioning, structure, flow, narrative), fundamentals, HL top traders, macro regime.

| File | What it is |
|---|---|
| `sparsity-perps.html` | The whole page |
| `sparsity_feed.py` | Feed server: macro, headlines, fundamentals, HL cohort scan, exchange relay. Serves the page at `/` |
| `install.sh` | Server install: service, HTTPS (Caddy), password, auto-update |
| `update.sh` | Pulls this repo and installs it. Runs every 30 seconds on the server |

## Server setup (once)

1. Create a fine-grained GitHub token: Settings, Developer settings, Fine-grained tokens.
   Repository access: only `x5O/perps`. Permissions: Contents, read-only.
2. On the server:

   ```
   cd /root && git clone https://github.com/x5O/perps.git && cd perps
   SEC_UA="Your Name you@mail.com" bash install.sh
   ```

   `git clone` asks for a username (your GitHub name) and a password (paste the token).
   `install.sh` asks for the token once more and keeps it for the auto-updates.

After that, anything pushed to `main` is live within 30 seconds. A change to `sparsity-perps.html`
only needs a page refresh; a change to `sparsity_feed.py` restarts the feed by itself.

## LLM narrative

The narrative section asks an LLM to research the asset. Put one key in `/etc/sparsity/env`, then restart:

```
sudo nano /etc/sparsity/env
#   OPENROUTER_API_KEY=sk-or-...           (OpenRouter, default model deepseek/deepseek-chat, web search plugin)
#   OPENROUTER_MODEL=deepseek/deepseek-chat
#   XAI_API_KEY=...                        (Grok, searches X directly; used first if set)
#   ANTHROPIC_API_KEY=...                  (Claude with web search)
sudo systemctl restart sparsity
```

Each coin, side and horizon is researched at most once per 30 minutes (`SPARSITY_LLM_TTL`).

## Liquidation map

Without extra keys the map uses the real liquidation prices of every HL position the server can see
(600 biggest accounts, top 150 by 30d PnL, everyone caught trading the coin). For the full exact ladder
of every open position, add a Hyperdash Data API key to `/etc/sparsity/env`:

```
HYPERDASH_API_KEY=...
# HYPERDASH_BASE=https://data.hyperdash.com   (change if Hyperdash documents another host)
```

## Useful commands on the server

```
systemctl status sparsity                 # is the feed running
journalctl -u sparsity -f                 # live log
sudo /opt/sparsity/update.sh              # pull now instead of waiting
journalctl -u sparsity-update -n 20       # what the last updates did
cd /opt/sparsity/src && sudo RESET_PASSWORD=1 bash install.sh   # new site password
cd /opt/sparsity/src && sudo RESET_TOKEN=1 bash install.sh      # new GitHub token
```

## Notes

- Equity fundamentals come from SEC EDGAR, which asks callers to identify themselves (`SEC_UA`).
- Yahoo and CoinGecko sometimes rate-limit data-center IPs. If macro readings stop, check the live log.
- If the browser cannot reach Binance, Hyperliquid or Coinbase directly, the page relays those calls through the server.
