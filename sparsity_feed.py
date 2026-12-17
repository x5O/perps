#!/usr/bin/env python3
"""Sparsity Perps local feed.

Serves macro readings and headline headwind/tailwind scores to the
Sparsity Perps page. Standard library only. Run:

    python3 sparsity_feed.py            # listens on http://127.0.0.1:8787

Endpoints
  GET /macro                       readings + geo/equity/macro headline scores
  GET /narrative?coin=ENA          coin headline count, sentiment, flags
  GET /fundamentals?coin=ENA       DefiLlama TVL, fees, revenue + CoinGecko supply, FDV
  GET /hl?coin=ENA                 top traders of that coin (by realized PnL in it, found from its trade
                                   tape) plus what the overall top HL wallets hold in it
  GET /hl/top                      what the top Hyperliquid traders hold across coins
  GET /hl/oi?coin=xyz:TSLA         open interest history the feed recorded (HL has no OI history API)
  Equities: pass HIP-3 names like xyz:TSLA. Fundamentals then come from SEC filings,
  narrative from stock headlines. Set SPARSITY_SEC_UA="Your Name you@mail.com" (SEC asks for it).
  POST /narrative/llm              LLM research of the current narrative (Grok with X search, OpenRouter
                                   with web search, or Claude), cached 30 min per coin, side and horizon
  GET /logo?kind=equity&tk=TSLA    token or company logo, fetched once and cached on disk
  GET|POST /proxy?u=<url>          relays Binance, Hyperliquid and Coinbase calls when the browser
                                   cannot reach them directly (ad blockers, VPNs, CORS)
  GET /health                      ok
  GET /                            the Sparsity Perps page, if sparsity-perps.html sits next to this script

Data: Yahoo Finance chart API (futures, not cash), Google News RSS,
DefiLlama free API, CoinGecko public API, Hyperliquid info API and the
undocumented leaderboard file (cached once a day next to this script).

Options: python3 sparsity_feed.py [port] [cohort_size]
"""
import json, os, re, sys, time, threading
from pathlib import Path
import urllib.request, urllib.parse, urllib.error, webbrowser
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8787
COHORT = int(sys.argv[2]) if len(sys.argv) > 2 else 150
UA = {"User-Agent": "Mozilla/5.0"}
CACHE, LOCK = {}, threading.Lock()


def cached(key, ttl, fn):
    with LOCK:
        hit = CACHE.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    val = fn()
    with LOCK:
        CACHE[key] = (time.time(), val)
    return val


def get(url, timeout=10):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def getj(url, timeout=20):
    return json.loads(get(url, timeout))


def post(url, obj, timeout=15):
    req = urllib.request.Request(url, data=json.dumps(obj).encode(),
                                 headers=dict(UA, **{"Content-Type": "application/json"}))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


# ---------- fundamentals (DefiLlama free + CoinGecko public) ----------
LLAMA = "https://api.llama.fi"
GECKO = "https://api.coingecko.com/api/v3"


def llama_protocols():
    return cached("llama:protocols", 6 * 3600, lambda: getj(LLAMA + "/protocols", 60))


def llama_chains():
    return cached("llama:chains", 6 * 3600, lambda: getj(LLAMA + "/v2/chains", 30))


def gecko_coin(coin):
    def find():
        res = getj(GECKO + "/search?query=" + urllib.parse.quote(coin))
        hits = [c for c in res.get("coins", []) if (c.get("symbol") or "").upper() == coin]
        hits.sort(key=lambda c: c.get("market_cap_rank") or 10 ** 9)
        if not hits:
            return None
        cid = hits[0]["id"]
        return getj(GECKO + "/coins/%s?localization=false&tickers=false&community_data=false"
                    "&developer_data=false&sparkline=false" % cid)
    return cached("gecko:" + coin, 600, find)


def llama_fees(slug, dtype):
    def f():
        d = getj(LLAMA + "/summary/fees/%s?dataType=%s&excludeTotalDataChart=true"
                 "&excludeTotalDataChartBreakdown=true" % (urllib.parse.quote(slug), dtype))
        return {k: d.get(k) for k in ("total24h", "total7d", "total30d", "totalAllTime")}
    try:
        return cached("fees:%s:%s" % (slug, dtype), 1800, f)
    except Exception:
        return None


def fundamentals(coin, warn):
    if ":" in coin:
        return equity_fundamentals(coin, warn)
    coin = re.sub(r"[^A-Z0-9]", "", coin.upper())[:15]
    out = {"coin": coin}
    g = None
    try:
        g = gecko_coin(coin)
    except Exception as e:
        warn.append("CoinGecko: %s" % e)
    gid = None
    if g:
        md = g.get("market_data") or {}
        usd = lambda k: (md.get(k) or {}).get("usd") if isinstance(md.get(k), dict) else md.get(k)
        gid = g.get("id")
        out.update({
            "name": g.get("name"), "gecko_id": gid, "categories": (g.get("categories") or [])[:3],
            "mcap": usd("market_cap"), "fdv": usd("fully_diluted_valuation"), "volume24h": usd("total_volume"),
            "circ": md.get("circulating_supply"), "total": md.get("total_supply"), "max": md.get("max_supply"),
            "ath": usd("ath"), "ath_chg_pct": usd("ath_change_percentage"),
            "chg_30d_pct": md.get("price_change_percentage_30d"), "chg_1y_pct": md.get("price_change_percentage_1y"),
        })
    # DefiLlama protocol match: gecko id first, then symbol
    slug, tvl, cat = None, None, None
    try:
        prots = llama_protocols()
        cands = [p for p in prots if gid and p.get("gecko_id") == gid] or \
                [p for p in prots if (p.get("symbol") or "").upper() == coin]
        if cands:
            parent = next((p.get("parentProtocol") for p in cands if p.get("parentProtocol")), None)
            if parent:
                fam = [p for p in prots if p.get("parentProtocol") == parent]
                slug = parent.split("#", 1)[-1]
                tvl = sum(p.get("tvl") or 0 for p in fam)
                cat = max(fam, key=lambda p: p.get("tvl") or 0).get("category")
                out["protocols"] = [p.get("name") for p in sorted(fam, key=lambda p: -(p.get("tvl") or 0))][:4]
            else:
                top = max(cands, key=lambda p: p.get("tvl") or 0)
                slug, tvl, cat = top.get("slug"), top.get("tvl"), top.get("category")
                out["protocols"] = [top.get("name")]
    except Exception as e:
        warn.append("DefiLlama protocols: %s" % e)
    try:  # L1 tokens: chain TVL
        ch = next((c for c in llama_chains() if (gid and c.get("gecko_id") == gid) or
                   (c.get("tokenSymbol") or "").upper() == coin), None)
        if ch:
            out["chain"] = ch.get("name")
            out["chain_tvl"] = ch.get("tvl")
            if not slug:
                slug, cat = ch.get("name", "").lower(), "Chain"
    except Exception as e:
        warn.append("DefiLlama chains: %s" % e)
    out.update({"llama_slug": slug, "tvl": tvl, "category": cat})
    if slug:
        out["fees"] = llama_fees(slug, "dailyFees")
        out["revenue"] = llama_fees(slug, "dailyRevenue")
        out["holders_revenue"] = llama_fees(slug, "dailyHoldersRevenue")
    # ratios
    ann = lambda d: d["total30d"] * 365 / 30 if d and d.get("total30d") else None
    mc = out.get("mcap")
    af, ar, ah = ann(out.get("fees")), ann(out.get("revenue")), ann(out.get("holders_revenue"))
    tv = out.get("tvl") or out.get("chain_tvl")
    out["ratios"] = {
        "fees_annual": af, "revenue_annual": ar, "holders_annual": ah,
        "p_fees": mc / af if mc and af else None, "p_rev": mc / ar if mc and ar else None,
        "holders_yield_pct": ah / mc * 100 if mc and ah else None,
        "mcap_tvl": mc / tv if mc and tv else None,
        "fdv_mcap": out["fdv"] / mc if mc and out.get("fdv") else None,
        "circ_pct": out["circ"] / (out.get("max") or out.get("total")) * 100
        if out.get("circ") and (out.get("max") or out.get("total")) else None,
        "vol_mcap_pct": out["volume24h"] / mc * 100 if mc and out.get("volume24h") else None,
        "fee_momentum": (out["fees"]["total7d"] * 30 / 7) / out["fees"]["total30d"]
        if out.get("fees") and out["fees"].get("total7d") and out["fees"].get("total30d") else None,
    }
    return out


# ---------- equity fundamentals (SEC EDGAR + Yahoo price) ----------
SEC_UA = {"User-Agent": os.environ.get("SPARSITY_SEC_UA", "SparsityPerps research tool admin@localhost")}


def sec_get(url, timeout=30):
    req = urllib.request.Request(url, headers=SEC_UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def sec_tickers():
    def f():
        d = sec_get("https://www.sec.gov/files/company_tickers.json")
        return {v["ticker"].upper(): (int(v["cik_str"]), v["title"]) for v in d.values()}
    return cached("sec:tickers", 86400, f)


def quarters(entries):
    """Quarterly values from 10-Q/10-K facts. Handles 3-month entries and year-to-date
    entries (cash flow), and derives Q4 from the annual figure."""
    from datetime import date
    by_start = {}
    for e in entries:
        if "start" not in e or "end" not in e:
            continue
        by_start.setdefault(e["start"], {})[e["end"]] = e["val"]
    q, annual = {}, []
    for start, ends in by_start.items():
        d_start = date.fromisoformat(start)
        prev_end, prev_val = d_start, 0.0
        for end in sorted(ends):
            d_end = date.fromisoformat(end)
            if 80 <= (d_end - prev_end).days <= 100:  # a quarter, direct or as a year-to-date step
                q.setdefault(end, (prev_end, d_end, ends[end] - prev_val))
            if 350 <= (d_end - d_start).days <= 380:
                annual.append((d_start, d_end, ends[end]))
            prev_end, prev_val = d_end, ends[end]
    for a_start, a_end, val in annual:  # Q4 = full year minus the three quarters inside it
        key = a_end.isoformat()
        if key in q:
            continue
        inside = [x for x in q.values() if x[0] >= a_start and x[1] < a_end]
        if len(inside) == 3:
            q[key] = (max(x[1] for x in inside), a_end, val - sum(x[2] for x in inside))
    return sorted(q.values(), key=lambda x: x[1])


def ttm(qs, off=0):
    if len(qs) < 4 + off:
        return None
    last = qs[len(qs) - 4 - off: len(qs) - off]
    if (last[-1][1] - last[0][0]).days > 380:
        return None
    return sum(x[2] for x in last)


def fact(facts, names, unit="USD"):
    g = facts.get("facts", {}).get("us-gaap", {})
    for n in names:
        if n in g and unit in g[n].get("units", {}):
            return g[n]["units"][unit]
    return []


def equity_fundamentals(ticker, warn):
    tk = ticker.split(":")[-1].upper()
    out = {"coin": tk, "kind": "equity"}
    try:
        m = sec_tickers().get(tk) or sec_tickers().get(tk.replace(".", "-"))
    except Exception as e:
        warn.append("SEC tickers: %s" % e)
        m = None
    if not m:
        out.update(kind="index", note="No SEC filer for %s. Index, commodity or a non-US listing." % tk)
        return out
    cik, title = m
    out["name"] = title
    try:
        facts = cached("sec:facts:%d" % cik, 6 * 3600,
                       lambda: sec_get("https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json" % cik, 60))
    except Exception as e:
        warn.append("SEC facts: %s" % e)
        return out
    rev_q = quarters(fact(facts, ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                                  "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax"]))
    ni_q = quarters(fact(facts, ["NetIncomeLoss", "ProfitLoss"]))
    gp_q = quarters(fact(facts, ["GrossProfit"]))
    ocf_q = quarters(fact(facts, ["NetCashProvidedByUsedInOperatingActivities"]))
    cap_q = quarters(fact(facts, ["PaymentsToAcquirePropertyPlantAndEquipment"]))
    rev, rev_prev, ni, gp = ttm(rev_q), ttm(rev_q, 4), ttm(ni_q), ttm(gp_q)
    ocf, cap = ttm(ocf_q), ttm(cap_q)
    sh = facts.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares", [])
    shares = None
    if sh:
        last_end = max(e["end"] for e in sh)
        shares = sum(e["val"] for e in {(e["end"], e.get("frame") or e["accn"]): e for e in sh if e["end"] == last_end}.values())
    px = hi52 = None
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&range=5d" % urllib.parse.quote(tk.replace(".", "-"))
        meta = json.loads(get(url))["chart"]["result"][0]["meta"]
        px, hi52 = meta.get("regularMarketPrice"), meta.get("fiftyTwoWeekHigh")
    except Exception as e:
        warn.append("Yahoo price: %s" % e)
    mcap = px * shares if px and shares else None
    fcf = ocf - cap if ocf is not None and cap is not None else ocf
    out.update({
        "price": px, "shares": shares, "mcap": mcap,
        "rev_ttm": rev, "rev_yoy_pct": (rev / rev_prev - 1) * 100 if rev and rev_prev else None,
        "ni_ttm": ni, "gross_margin_pct": gp / rev * 100 if gp and rev else None,
        "net_margin_pct": ni / rev * 100 if ni is not None and rev else None,
        "fcf_ttm": fcf, "fcf_yield_pct": fcf / mcap * 100 if fcf is not None and mcap else None,
        "pe": mcap / ni if mcap and ni and ni > 0 else None, "ps": mcap / rev if mcap and rev else None,
        "from_52w_high_pct": (px / hi52 - 1) * 100 if px and hi52 else None,
        "last_quarter_end": rev_q[-1][1].isoformat() if rev_q else None,
    })
    return out


# ---------- Hyperliquid top-trader cohort ----------
HL_INFO = "https://api.hyperliquid.xyz/info"
LB_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
LB_FILE = Path(os.environ.get("SPARSITY_DATA", Path(__file__).parent)) / "hl_leaderboard.json"
PAGE = Path(__file__).with_name("sparsity-perps.html")
HLSNAP = {"status": "starting", "at": None, "positions": [], "cohort": [], "prev": {}, "error": "",
          "progress": None, "partial": False, "scanning": False}


def win(row, name):
    for w in row.get("windowPerformances") or []:
        if isinstance(w, (list, tuple)) and len(w) == 2 and w[0] == name:
            return w[1] or {}
    return {}


def load_leaderboard():
    if not LB_FILE.exists() or time.time() - LB_FILE.stat().st_mtime > 86400:
        if not HLSNAP["positions"]:
            HLSNAP["status"] = "downloading leaderboard"
        LB_FILE.write_bytes(get(LB_URL, 180))
    data = json.loads(LB_FILE.read_text())
    return data.get("leaderboardRows", data) if isinstance(data, dict) else data


def pick_cohort(rows, n):
    out = []
    for r in rows:
        try:
            av = float(r.get("accountValue") or 0)
            m = win(r, "month")
            pnl = float(m.get("pnl") or 0)
            roi = float(m.get("roi") or 0)
        except (TypeError, ValueError):
            continue
        if av >= 50_000 and pnl > 0:
            out.append({"addr": r.get("ethAddress"), "name": r.get("displayName"), "account": av,
                        "pnl_30d": pnl, "roi_30d": roi,
                        "pnl_all": float(win(r, "allTime").get("pnl") or 0)})
    out.sort(key=lambda x: -x["pnl_30d"])
    for i, x in enumerate(out[:n]):
        x["rank"] = i + 1
    return out[:n]


WHALES = int(os.environ.get("SPARSITY_WHALES", "600"))


def pick_whales(rows, n, skip):
    """The biggest accounts on Hyperliquid by account value, so large positions show up even
    when those wallets are not trading right now."""
    out = []
    for r in rows:
        a = r.get("ethAddress")
        if not a or a in skip:
            continue
        try:
            av = float(r.get("accountValue") or 0)
            pnl = float(win(r, "month").get("pnl") or 0)
        except (TypeError, ValueError):
            continue
        out.append({"addr": a, "name": r.get("displayName"), "account": av, "pnl_30d": pnl,
                    "pnl_all": float(win(r, "allTime").get("pnl") or 0), "whale": True})
    out.sort(key=lambda x: -x["account"])
    for i, x in enumerate(out[:n]):
        x["rank"] = None
        x["whale_rank"] = i + 1
    return out[:n]


def hl_dexes():
    """Main dex ("") plus every HIP-3 builder dex, where equity perps live."""
    def f():
        res = hl_post({"type": "perpDexs"}, 20)
        return [""] + [d["name"] for d in res if isinstance(d, dict) and d.get("name")]
    try:
        return cached("hl:dexes", 3600, f)
    except Exception:
        return [""]


def norm(c):
    """BTC, kPEPE -> PEPE, xyz:tsla -> xyz:TSLA"""
    c = (c or "").strip()
    if ":" in c:
        d, t = c.split(":", 1)
        return d.lower() + ":" + t.upper()
    return c[1:].upper() if c.startswith("k") and c[1:].isupper() else c.upper()


class Bucket:
    """Spaces calls by their Hyperliquid weight so every thread together stays under the
    1,200 weight/min per IP budget. clearinghouseState weighs 2, most other info calls 20."""
    def __init__(self, per_min):
        self.unit, self.next, self.lock = 60.0 / per_min, 0.0, threading.Lock()

    def wait(self, weight):
        with self.lock:
            now = time.time()
            self.next = max(self.next, now) + weight * self.unit
            delay = self.next - now - weight * self.unit
        if delay > 0:
            time.sleep(delay)


HL_BUCKET = Bucket(float(os.environ.get("SPARSITY_HL_WEIGHT", "1000")))


def hl_post(obj, weight=2):
    for attempt in range(3):
        HL_BUCKET.wait(weight)
        try:
            return post(HL_INFO, obj)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise RuntimeError("rate limited")


def active_dexes(max_dexes=int(os.environ.get("SPARSITY_HL_DEXES", "6")), min_oi=1_000_000):
    """Main dex plus the HIP-3 dexes that actually have open interest, biggest first."""
    def f():
        ranked = []
        for dex in hl_dexes()[1:]:
            try:
                meta, ctxs = hl_post({"type": "metaAndAssetCtxs", "dex": dex}, 20)
                oi = sum(float(c.get("openInterest") or 0) * float(c.get("markPx") or 0) for c in ctxs)
            except Exception:
                continue
            if oi >= min_oi:
                ranked.append((oi, dex))
        ranked.sort(reverse=True)
        return [""] + [d for _, d in ranked[:max_dexes]]
    try:
        return cached("hl:active_dexes", 3600, f)
    except Exception:
        return [""]


def wallet_positions(t, dex):
    st = hl_post({"type": "clearinghouseState", "user": t["addr"], "dex": dex})
    out = []
    for ap in st.get("assetPositions") or []:
        p = ap.get("position") or {}
        try:
            szi = float(p.get("szi") or 0)
        except ValueError:
            continue
        if not szi:
            continue
        lev = p.get("leverage") or {}
        c = p.get("coin") or ""
        if dex and ":" not in c:
            c = dex + ":" + c
        out.append({"addr": t["addr"], "name": t["name"], "rank": t["rank"], "pnl_30d": t["pnl_30d"],
                    "whale": t.get("whale", False), "account": t.get("account"),
                    "coin": norm(c), "dex": dex, "side": "long" if szi > 0 else "short",
                    "size": abs(szi), "notional": float(p.get("positionValue") or 0),
                    "entry": float(p.get("entryPx") or 0),
                    "liq": float(p["liquidationPx"]) if p.get("liquidationPx") else None,
                    "upnl": float(p.get("unrealizedPnl") or 0),
                    "lev": lev.get("value"), "lev_type": lev.get("type")})
    return out


def scan_once():
    from concurrent.futures import ThreadPoolExecutor, as_completed
    rows = load_leaderboard()
    cohort = pick_cohort(rows, COHORT)
    whales = pick_whales(rows, WHALES, {t["addr"] for t in cohort})
    dexes = active_dexes()
    jobs = [(t, d) for t in cohort + whales for d in dexes]
    first = not HLSNAP["positions"]
    pos, done, errors = [], 0, 0
    HLSNAP.update(scanning=True, progress="0/%d" % len(jobs), dexes=dexes)
    if first:
        HLSNAP["status"] = "scanning 0/%d wallets" % (len(cohort) + len(whales))
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(wallet_positions, t, d) for t, d in jobs]
        for fu in as_completed(futs):
            done += 1
            try:
                pos.extend(fu.result())
            except Exception:
                errors += 1
            HLSNAP["progress"] = "%d/%d" % (done, len(jobs))
            if first and done % 60 == 0:  # first run: publish partial results so the page is not empty
                HLSNAP.update(positions=list(pos), cohort=cohort, at=time.time(), status="live",
                              partial=True, error="")
            if first and HLSNAP["status"] != "live":
                nw = len(cohort) + len(whales)
                HLSNAP["status"] = "scanning %d/%d wallets" % (done * nw // max(len(jobs), 1), nw)
    if errors > len(jobs) // 2:
        raise RuntimeError("%d of %d wallet calls failed" % (errors, len(jobs)))
    prev = {c: v["net"] for c, v in aggregate_all([q for q in HLSNAP["positions"] if not q.get("whale")]).items()} \
        if HLSNAP["positions"] and not HLSNAP.get("partial") else HLSNAP.get("prev", {})
    HLSNAP.update(positions=pos, cohort=cohort, at=time.time(), prev=prev, status="live", error="",
                  partial=False, scanning=False, errors=errors)


OIH = {}
OI_FILE = LB_FILE.with_name("oi_history.json")


def oi_sample():
    now = time.time()
    for dex in hl_dexes():
        try:
            meta, ctxs = hl_post({"type": "metaAndAssetCtxs", "dex": dex}, 20)
        except Exception:
            continue
        for a, cx in zip(meta.get("universe") or [], ctxs):
            name = a.get("name") or ""
            if dex and ":" not in name:
                name = dex + ":" + name
            try:
                oi = float(cx.get("openInterest") or 0) * float(cx.get("markPx") or 0)
            except (TypeError, ValueError):
                continue
            arr = OIH.setdefault(norm(name), [])
            arr.append([int(now), round(oi), cx.get("funding"), cx.get("premium")])
            cut = now - 21 * 86400
            while arr and arr[0][0] < cut:
                arr.pop(0)
    try:
        OI_FILE.write_text(json.dumps(OIH))
    except Exception:
        pass


def oi_loop():
    try:
        OIH.update(json.loads(OI_FILE.read_text()))
    except Exception:
        pass
    while True:
        try:
            oi_sample()
        except Exception:
            pass
        time.sleep(900)


def scan_loop():
    while True:
        try:
            scan_once()
            time.sleep(600)
        except Exception as e:
            HLSNAP.update(status="error", error=str(e))
            time.sleep(60)  # retry sooner after a failed scan


def agg(ps, px=None):
    L = [p for p in ps if p["side"] == "long"]
    S = [p for p in ps if p["side"] == "short"]
    ln, sn = sum(p["notional"] for p in L), sum(p["notional"] for p in S)
    wavg = lambda arr, k: (sum(p[k] * p["notional"] for p in arr if p.get(k)) /
                           sum(p["notional"] for p in arr if p.get(k))) if any(p.get(k) for p in arr) else None
    levs = [float(p["lev"]) for p in ps if p.get("lev")]
    return {"longs": len(L), "shorts": len(S), "long_notional": ln, "short_notional": sn,
            "net": ln - sn, "long_pct": ln / (ln + sn) * 100 if ln + sn else None,
            "sl_ratio_notional": sn / ln if ln else None, "sl_ratio_count": len(S) / len(L) if L else None,
            "avg_entry_long": wavg(L, "entry"), "avg_entry_short": wavg(S, "entry"),
            "avg_liq_long": wavg(L, "liq"), "avg_liq_short": wavg(S, "liq"),
            "avg_lev": sum(levs) / len(levs) if levs else None,
            "upnl_long": sum(p["upnl"] for p in L), "upnl_short": sum(p["upnl"] for p in S)}


def aggregate_all(positions):
    by = {}
    for p in positions:
        by.setdefault(p["coin"], []).append(p)
    return {c: agg(v) for c, v in by.items()}


def coin_key(c):
    return norm(c)


# ---------- top traders per asset ----------
# Hyperliquid has no per-market leaderboard. For every coin you open, the feed watches its trade
# tape to learn which wallets trade it, scores the most active ones by realized PnL in that coin
# (from their fills), and reads the current positions of the best 25.
WATCH, TAPE, TIDS, ASSET, FILLS = {}, {}, {}, {}, {}
TOP_N = 25


def watch(coin):
    if coin:
        WATCH[coin] = time.time()


def watched(limit=6, hours=3):
    cut = time.time() - hours * 3600
    return [c for c, t in sorted(WATCH.items(), key=lambda x: -x[1]) if t > cut][:limit]


def tape_poll(coin):
    trades = hl_post({"type": "recentTrades", "coin": coin}, 20) or []
    book = TAPE.setdefault(coin, {})
    seen = TIDS.setdefault(coin, set())
    for t in trades:
        tid = t.get("tid") or t.get("hash")
        if tid in seen:
            continue
        seen.add(tid)
        try:
            ntl = float(t["px"]) * float(t["sz"])
        except (KeyError, ValueError):
            continue
        for addr in t.get("users") or []:
            row = book.setdefault(addr, [0.0, 0])
            row[0] += ntl
            row[1] = int(t.get("time") or 0)
    if len(seen) > 5000:
        TIDS[coin] = set(list(seen)[-2000:])
    if len(book) > 6000:
        keep = sorted(book.items(), key=lambda x: -x[1][0])[:4000]
        TAPE[coin] = dict(keep)


def tape_loop():
    while True:
        for coin in watched():
            try:
                tape_poll(coin)
            except Exception:
                pass
        time.sleep(10)


def lb_map():
    def f():
        out = {}
        for r in load_leaderboard():
            a = r.get("ethAddress")
            if not a:
                continue
            try:
                out[a.lower()] = {"pnl_30d": float(win(r, "month").get("pnl") or 0),
                                  "pnl_all": float(win(r, "allTime").get("pnl") or 0),
                                  "account": float(r.get("accountValue") or 0), "name": r.get("displayName")}
            except (TypeError, ValueError):
                continue
        return out
    try:
        return cached("hl:lbmap", 3600, f)
    except Exception:
        return {}


def coin_pnl(addr, coin):
    """Realized PnL, fill count and volume in one coin, from the wallet's last 2,000 fills."""
    hit = FILLS.get(addr)
    if not hit or time.time() - hit[0] > 3600:
        fills = hl_post({"type": "userFills", "user": addr}, 20) or []
        hit = (time.time(), fills)
        FILLS[addr] = hit
        if len(FILLS) > 3000:
            for k in sorted(FILLS, key=lambda k: FILLS[k][0])[:1000]:
                FILLS.pop(k, None)
    mine = [f for f in hit[1] if norm(f.get("coin") or "") == coin]
    if not mine:
        return 0.0, 0, 0.0, None
    pnl = sum(float(f.get("closedPnl") or 0) - float(f.get("fee") or 0) for f in mine)
    vol = sum(float(f.get("px") or 0) * float(f.get("sz") or 0) for f in mine)
    return pnl, len(mine), vol, min(int(f.get("time") or 0) for f in mine)


def asset_scan(coin):
    from concurrent.futures import ThreadPoolExecutor
    dex = coin.split(":")[0] if ":" in coin else ""
    tape = TAPE.get(coin, {})
    cands = [a for a, _ in sorted(tape.items(), key=lambda x: -x[1][0])[:120]]
    cands += [p["addr"] for p in HLSNAP["positions"] if p["coin"] == coin]
    cands = list(dict.fromkeys(a.lower() for a in cands))[:220]
    if not cands:
        ASSET[coin] = {"status": "collecting", "at": time.time(), "seen": 0}
        return
    lbm = lb_map()

    def pos_of(addr):
        st = hl_post({"type": "clearinghouseState", "user": addr, "dex": dex})
        for ap in st.get("assetPositions") or []:
            p = ap.get("position") or {}
            c = p.get("coin") or ""
            if dex and ":" not in c:
                c = dex + ":" + c
            if norm(c) != coin:
                continue
            szi = float(p.get("szi") or 0)
            if not szi:
                return None
            lev = p.get("leverage") or {}
            return {"side": "long" if szi > 0 else "short", "size": abs(szi),
                    "notional": float(p.get("positionValue") or 0), "entry": float(p.get("entryPx") or 0),
                    "liq": float(p["liquidationPx"]) if p.get("liquidationPx") else None,
                    "upnl": float(p.get("unrealizedPnl") or 0), "lev": lev.get("value")}
        return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        positions = dict(zip(cands, ex.map(lambda a: _safe(pos_of, a), cands)))
    # fills are the expensive part: score the 50 most relevant wallets
    # scoring wallets by realized PnL in this coin costs 20 weight per wallet; off unless asked for
    n_score = int(os.environ.get("SPARSITY_SCORE_WALLETS", "0"))
    rel = sorted(cands, key=lambda a: -((positions.get(a) or {}).get("notional", 0) + tape.get(a, [0])[0]))[:n_score]
    with ThreadPoolExecutor(max_workers=4) as ex:
        scores = dict(zip(rel, ex.map(lambda a: _safe(coin_pnl, a, coin), rel)))
    traders = []
    for a in cands:
        pos = positions.get(a)
        sc = scores.get(a)
        lb = lbm.get(a, {})
        row = {"addr": a, "name": lb.get("name"), "pnl_30d": lb.get("pnl_30d"), "account": lb.get("account"),
               "traded": tape.get(a, [0])[0], "coin_pnl": sc[0] if sc else None,
               "coin_fills": sc[1] if sc else None, "coin_vol": sc[2] if sc else None}
        if pos:
            row.update(pos)
        traders.append(row)
    scored = [t for t in traders if t["coin_pnl"] is not None and t["coin_fills"]]
    top = sorted([t for t in scored if t["coin_pnl"] > 0], key=lambda t: -t["coin_pnl"])[:TOP_N]
    worst = sorted([t for t in scored if t["coin_pnl"] < 0], key=lambda t: t["coin_pnl"])[:TOP_N]
    for i, t in enumerate(top):
        t["asset_rank"] = i + 1
    holders = [t for t in traders if t.get("side")]
    prev = ASSET.get(coin, {})
    a_top, a_worst, a_all = agg([t for t in top if t.get("side")]), agg([t for t in worst if t.get("side")]), agg(holders)
    if prev.get("top_agg"):
        a_top["net_change"] = a_top["net"] - prev["top_agg"]["net"]
    ASSET[coin] = {"status": "live", "at": time.time(), "coin": coin, "seen": len(tape), "checked": len(cands),
                   "scored": len(scored), "top_n": len(top), "top_agg": a_top, "worst_agg": a_worst, "all_agg": a_all,
                   "top": top[:12], "biggest": sorted(holders, key=lambda t: -t["notional"])[:8],
                   "holders_all": sorted(holders, key=lambda t: -t["notional"])}


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception:
        return None


def asset_loop():
    while True:
        for coin in watched():
            age = time.time() - ASSET.get(coin, {}).get("at", 0)
            if age > 180 or ASSET.get(coin, {}).get("status") != "live":
                _safe(asset_scan, coin)
        time.sleep(5)


def largest(coin, n=15):
    """Biggest open positions in one coin across every wallet the feed knows: top PnL wallets,
    the biggest accounts, and everyone seen trading this coin."""
    rows = {}
    for p in HLSNAP["positions"]:
        if p["coin"] == coin:
            rows[p["addr"].lower()] = dict(p, tag="whale" if p.get("whale") else "top 30d")
    for t in (ASSET.get(coin) or {}).get("holders_all", []):
        r = rows.get(t["addr"].lower())
        if r is None:
            rows[t["addr"].lower()] = dict(t, tag="active")
        if t.get("coin_pnl") is not None:
            rows[t["addr"].lower()]["coin_pnl"] = t["coin_pnl"]
    top = sorted(rows.values(), key=lambda r: -(r.get("notional") or 0))[:n]
    keep = ("addr", "name", "side", "notional", "size", "entry", "liq", "upnl", "lev", "tag", "coin_pnl",
            "pnl_30d", "account")
    return [{k: r.get(k) for k in keep} for r in top], agg(top[:10]), agg(top)


# ---------- liquidation map ----------
# Real liquidation prices of every position the feed can see in this coin: the biggest accounts,
# the top PnL wallets and everyone caught trading it. With HYPERDASH_API_KEY set, the full exact
# ladder of every open position comes from Hyperdash instead.
def oi_now(coin):
    pts = OIH.get(coin) or []
    return pts[-1][1] if pts else None


def hyperdash_levels(coin):
    key = os.environ.get("HYPERDASH_API_KEY")
    if not key:
        return None
    base = os.environ.get("HYPERDASH_BASE", "https://data.hyperdash.com").rstrip("/")

    def f():
        req = urllib.request.Request("%s/v1/markets/%s/liquidation-levels" % (base, urllib.parse.quote(coin)),
                                     headers=dict(UA, Authorization="Bearer " + key, **{"x-api-key": key}))
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read())
        rows = d.get("levels") or d.get("buckets") or d.get("data") or d if isinstance(d, (dict, list)) else []
        if isinstance(rows, dict):
            rows = rows.get("levels") or rows.get("buckets") or []
        out = []
        for b in rows:
            px = b.get("price") or b.get("px") or b.get("priceLevel") or b.get("bucket")
            lo = b.get("long_notional") or b.get("longNotional") or b.get("long") or 0
            sh = b.get("short_notional") or b.get("shortNotional") or b.get("short") or 0
            n = (b.get("long_count") or b.get("longCount") or 0) + (b.get("short_count") or b.get("shortCount") or 0)
            try:
                out.append([float(px), float(lo), float(sh), int(n)])
            except (TypeError, ValueError):
                continue
        return out
    try:
        return cached("hd:liq:" + coin, 60, f)
    except Exception:
        return None


def liqmap(coin):
    hd = hyperdash_levels(coin)
    if hd:
        return {"source": "hyperdash", "levels": sorted(hd), "wallets": None,
                "covered": sum(l[1] + l[2] for l in hd), "oi": oi_now(coin)}
    seen = {}
    for p in HLSNAP["positions"]:
        if p["coin"] == coin:
            seen[p["addr"].lower()] = p
    for t in (ASSET.get(coin) or {}).get("holders_all", []):
        seen[t["addr"].lower()] = t  # the asset scan is the fresher read
    pos = [p for p in seen.values() if p.get("liq") and p.get("notional")]
    if not pos:
        return {"source": "positions", "levels": [], "wallets": len(seen), "covered": 0, "oi": oi_now(coin)}
    ref = sorted(p["entry"] for p in pos if p.get("entry"))[len(pos) // 2] if any(p.get("entry") for p in pos) else pos[0]["liq"]
    step = ref * 0.0025
    bins = {}
    for p in pos:
        k = round(p["liq"] / step)
        b = bins.setdefault(k, [k * step, 0.0, 0.0, 0])
        b[1 if p["side"] == "long" else 2] += p["notional"]
        b[3] += 1
    return {"source": "positions", "levels": sorted(bins.values()), "step": step, "wallets": len(seen),
            "with_liq": len(pos), "covered": sum(p["notional"] for p in pos), "oi": oi_now(coin)}


def hl_coin(coin):
    coin = norm(re.sub(r"[^A-Za-z0-9:]", "", coin))
    ps = [p for p in HLSNAP["positions"] if p["coin"] == coin and not p.get("whale")]
    a = agg(ps)
    prev = HLSNAP["prev"].get(coin)
    a["net_change"] = a["net"] - prev if prev is not None else None
    top = sorted(ps, key=lambda p: -p["notional"])[:10]
    big, big10, big_all = largest(coin)
    a["largest"], a["largest_agg10"], a["largest_agg"] = big, big10, big_all
    return dict(a, coin=coin, status=HLSNAP["status"], at=HLSNAP["at"], cohort=len(HLSNAP["cohort"]),
                progress=HLSNAP.get("progress"), partial=HLSNAP.get("partial", False),
                holders=len({p["addr"] for p in ps}), top=top)


def hl_top():
    a = aggregate_all([p for p in HLSNAP["positions"] if not p.get("whale")])
    rows = [dict(v, coin=coin_key(c)) for c, v in a.items()]
    tot_l = sum(r["long_notional"] for r in rows)
    tot_s = sum(r["short_notional"] for r in rows)
    return {"status": HLSNAP["status"], "at": HLSNAP["at"], "cohort": len(HLSNAP["cohort"]),
            "progress": HLSNAP.get("progress"), "partial": HLSNAP.get("partial", False),
            "dexes": HLSNAP.get("dexes"),
            "wallets_in_market": len({p["addr"] for p in HLSNAP["positions"] if not p.get("whale")}),
            "total_long": tot_l, "total_short": tot_s,
            "most_long": sorted(rows, key=lambda r: -r["net"])[:10],
            "most_short": sorted(rows, key=lambda r: r["net"])[:10],
            "most_held": sorted(rows, key=lambda r: -(r["longs"] + r["shorts"]))[:10],
            "error": HLSNAP["error"]}


# ---------- macro (Yahoo futures) ----------
YAHOO = {
    "nq": "NQ=F", "es": "ES=F", "tnx": "^TNX", "dxy": "DX-Y.NYB",
    "vix": "^VIX", "jpy": "JPY=X", "gold": "GC=F", "oil": "CL=F",
}


def yahoo(sym):
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&range=5d" % urllib.parse.quote(sym)
    meta = json.loads(get(url))["chart"]["result"][0]["meta"]
    px = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    return px, prev


def macro_readings(warn):
    q = {}
    for k, s in YAHOO.items():
        try:
            q[k] = yahoo(s)
        except Exception as e:  # keep going, report
            warn.append("%s: %s" % (s, e))
    pct = lambda k: round((q[k][0] / q[k][1] - 1) * 100, 3) if k in q and q[k][0] and q[k][1] else None
    lvl = lambda k: round(q[k][0], 4) if k in q and q[k][0] else None
    tnx_bp = round((q["tnx"][0] - q["tnx"][1]) * 100, 1) if "tnx" in q and q["tnx"][1] else None
    return {
        "nq_chg_pct": pct("nq"), "es_chg_pct": pct("es"),
        "us10y": lvl("tnx"), "us10y_chg_bp": tnx_bp,
        "dxy": lvl("dxy"), "dxy_chg_pct": pct("dxy"),
        "vix": lvl("vix"), "usdjpy": lvl("jpy"), "usdjpy_chg_pct": pct("jpy"),
        "gold_chg_pct": pct("gold"), "oil_chg_pct": pct("oil"),
    }


# ---------- headlines (Google News RSS) ----------
def news(query, window="1d", n=25):
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": "%s when:%s" % (query, window), "hl": "en-US", "gl": "US", "ceid": "US:en"})
    root = ET.fromstring(get(url))
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = it.find("source")
        try:
            ts = parsedate_to_datetime(it.findtext("pubDate")).timestamp()
        except Exception:
            ts = None
        out.append({"title": title, "source": src.text if src is not None else "",
                    "url": it.findtext("link") or "", "ts": ts})
    out.sort(key=lambda x: x["ts"] or 0, reverse=True)
    return out[:n]


# word lists score from the point of view of risk assets (+ helps, - hurts)
WORDS = {
    "geo": {
        "-": ["war", "missile", "airstrike", "strikes on", "attack", "invasion", "invade", "sanction",
              "escalat", "blockade", "tariff", "nuclear", "drone", "hormuz", "red sea", "troops",
              "retaliat", "embargo", "coup", "martial law", "shutdown"],
        "+": ["ceasefire", "cease-fire", "truce", "peace", "de-escalat", "deal reached", "agreement",
              "tariff pause", "tariff relief", "tariffs lifted", "talks progress", "sanctions eased"],
    },
    "equity": {
        "-": ["miss", "plunge", "selloff", "sell-off", "slump", "downgrade", "cuts guidance",
              "guidance cut", "layoff", "bubble", "tumble", "rout", "sinks", "falls", "drops", "weak demand"],
        "+": ["beat", "record high", "rally", "surge", "raises guidance", "upgrade", "soar",
              "jumps", "climbs", "all-time high", "strong demand", "gains"],
    },
    "macro": {
        "-": ["hawkish", "rate hike", "hikes rates", "hot inflation", "inflation rises", "inflation jumps",
              "yields jump", "yields surge", "higher for longer", "sticky inflation", "intervention",
              "stagflation", "recession"],
        "+": ["rate cut", "cuts rates", "dovish", "inflation cools", "cooling inflation", "easing",
              "soft landing", "liquidity", "yields fall", "disinflation"],
    },
    "coin": {
        "-": ["hack", "exploit", "drain", "delist", "lawsuit", "sec sues", "unlock", "dump", "plunge",
              "outflow", "insolvent", "depeg", "sell pressure", "investigation"],
        "+": ["surge", "rally", "partnership", "listing", "lists", "etf", "approval", "integrat",
              "launch", "mainnet", "upgrade", "inflow", "record", "buyback", "adopt"],
    },
}
QUERIES = {
    "geo": "geopolitics OR war OR sanctions OR tariffs OR \"oil supply\" OR Middle East",
    "equity": "Nasdaq OR \"S&P 500\" OR stocks earnings OR Nvidia",
    "macro": "\"Federal Reserve\" OR inflation OR \"Treasury yields\" OR \"Bank of Japan\" OR ECB",
}
FLAGS = {"unlock": ["unlock"], "listing": ["listing", "lists ", "listed"], "hack": ["hack", "exploit", "drain"],
         "etf": ["etf"], "upgrade": ["mainnet", "upgrade", "fork"], "legal": ["lawsuit", "sec ", "investigation"],
         "delist": ["delist"]}


def tag(title, kind):
    t = title.lower()
    s = sum(1 for w in WORDS[kind]["+"] if w in t) - sum(1 for w in WORDS[kind]["-"] if w in t)
    return max(-1, min(1, s))


def scored(kind, warn):
    try:
        items = news(QUERIES[kind])
    except Exception as e:
        warn.append("%s news: %s" % (kind, e))
        return {"score": None, "n": 0, "headlines": []}
    for h in items:
        h["tag"] = tag(h["title"], kind)
    hits = [h for h in items if h["tag"]]
    score = round(sum(h["tag"] for h in hits) / max(len(hits), 1), 2) if hits else 0.0
    hits.sort(key=lambda h: (-(abs(h["tag"])), -(h["ts"] or 0)))
    return {"score": score, "n": len(items), "tagged": len(hits), "headlines": (hits or items)[:6]}


NAMES = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "ZEC": "Zcash", "ENA": "Ethena", "HYPE": "Hyperliquid",
         "XRP": "XRP", "DOGE": "Dogecoin", "SUI": "Sui", "AVAX": "Avalanche", "LINK": "Chainlink",
         "ARB": "Arbitrum", "OP": "Optimism", "TIA": "Celestia", "PEPE": "Pepe", "WIF": "dogwifhat",
         "TAO": "Bittensor", "AAVE": "Aave", "UNI": "Uniswap", "NEAR": "NEAR Protocol", "TON": "Toncoin",
         "BNB": "BNB", "ADA": "Cardano", "ONDO": "Ondo", "JUP": "Jupiter", "PENDLE": "Pendle"}


EQ_FLAGS = {"earnings": ["earnings", "results", "quarter"], "guidance": ["guidance", "outlook", "forecast"],
            "upgrade": ["upgrade", "price target raised", "raises target"], "downgrade": ["downgrade", "cuts target", "price target cut"],
            "legal": ["lawsuit", "probe", "investigation", "antitrust", "sec "], "recall": ["recall"],
            "offering": ["offering", "dilution", "share sale"], "buyback": ["buyback", "repurchase"],
            "acquisition": ["acquire", "acquisition", "merger", "takeover"], "split": ["stock split"]}


def narrative(coin, name, warn):
    equity = ":" in coin
    coin = re.sub(r"[^A-Z0-9]", "", coin.split(":")[-1].upper())[:15]
    if equity:
        try:
            title = (sec_tickers().get(coin) or (None, ""))[1]
        except Exception:
            title = ""
        name = (name or re.sub(r"(?i)[,.]?\s+(inc|corp|corporation|co|ltd|plc|holdings|group|company)\.?$", "", title) or coin)[:40]
        q = '"%s" stock' % coin if name.upper() == coin else '"%s" OR "%s" stock' % (name, coin)
    else:
        name = (name or NAMES.get(coin) or coin)[:40]
        q = '"%s" crypto' % name if name.upper() == coin else '"%s" OR "%s" crypto' % (name, coin)
    try:
        d2 = news(q, "2d", 40)
        d7 = news(q, "7d", 100)
    except Exception as e:
        warn.append("narrative news: %s" % e)
        return {"coin": coin, "strength": None}
    for h in d2:
        h["tag"] = tag(h["title"], "equity" if equity else "coin")
    sent = round(sum(h["tag"] for h in d2) / len(d2), 2) if d2 else 0.0
    text = " ".join(h["title"].lower() for h in d7)
    flags = [k for k, ws in (EQ_FLAGS if equity else FLAGS).items() if any(w in text for w in ws)]
    base = max(len(d7) - len(d2), 0) / 5 * 2  # expected 2d count from the prior 5 days
    mom = round(len(d2) / base, 2) if base else (None if not d2 else 9.9)
    if "hack" in flags or "delist" in flags:
        strength, why = "weak", "hack or delist headlines"
    elif equity and ("offering" in flags or "recall" in flags) and sent < 0:
        strength, why = "weak", "dilution or recall headlines"
    elif not d2:
        strength, why = "weak", "no coverage in 2 days, narrative absent"
    elif len(d2) >= 4 and sent > 0.15:
        strength, why = "strong", "%d headlines in 2d, sentiment %+.2f" % (len(d2), sent)
    elif sent < -0.2:
        strength, why = "weak", "negative coverage, sentiment %+.2f" % sent
    else:
        strength, why = "neutral", "%d headlines in 2d, sentiment %+.2f" % (len(d2), sent)
    return {"coin": coin, "name": name, "count_2d": len(d2), "count_7d": len(d7), "momentum": mom,
            "sentiment": sent, "flags": flags, "strength": strength, "why": why, "headlines": d2[:6]}


# ---------- logos: fetched once per ticker, kept on disk ----------
LOGO_DIR = LB_FILE.parent / "logos"


def logo_sources(tk, kind):
    if kind == "equity":
        return ["https://financialmodelingprep.com/image-stock/%s.png" % tk,
                "https://assets.parqet.com/logos/symbol/%s?format=png" % tk]
    out = []
    try:
        res = getj(GECKO + "/search?query=" + urllib.parse.quote(tk))
        hits = [c for c in res.get("coins", []) if (c.get("symbol") or "").upper() == tk]
        hits.sort(key=lambda c: c.get("market_cap_rank") or 10 ** 9)
        if hits:
            out.append(hits[0].get("large") or hits[0].get("thumb"))
    except Exception:
        pass
    out.append("https://cdn.jsdelivr.net/npm/cryptocurrency-icons@0.18.1/128/color/%s.png" % tk.lower())
    return [u for u in out if u]


def logo(tk, kind):
    tk = re.sub(r"[^A-Z0-9.]", "", tk.upper())[:15]
    kind = "equity" if kind == "equity" else "crypto"
    if not tk:
        return None, None
    LOGO_DIR.mkdir(parents=True, exist_ok=True)
    f = LOGO_DIR / ("%s-%s.img" % (kind, tk))
    miss = LOGO_DIR / ("%s-%s.miss" % (kind, tk))
    if f.exists():
        data = f.read_bytes()
        return data, sniff(data)
    if miss.exists() and time.time() - miss.stat().st_mtime < 86400:
        return None, None
    for u in logo_sources(tk, kind):
        try:
            data = get(u, 15)
        except Exception:
            continue
        ct = sniff(data)
        if ct and len(data) > 200:
            f.write_bytes(data)
            return data, ct
    miss.write_text("")
    return None, None


def sniff(b):
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    head = b[:300].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return "image/svg+xml"
    return None


# ---------- LLM narrative: real research instead of headline counting ----------
# Uses Grok (xAI, searches X and the web) if XAI_API_KEY is set, else any OpenRouter model with
# OpenRouter's web search (default DeepSeek) if OPENROUTER_API_KEY is set, else Claude (Anthropic API,
# web search) if ANTHROPIC_API_KEY is set. Keys live in /etc/sparsity/env on the server, never in the page.
LLMJOBS = {}
LLM_TTL = int(os.environ.get("SPARSITY_LLM_TTL", "1800"))  # one research run per coin/side/horizon per 30 min


def llm_provider():
    pref = os.environ.get("SPARSITY_LLM", "auto").lower()
    if pref in ("auto", "xai", "grok") and os.environ.get("XAI_API_KEY"):
        return "xai"
    if pref in ("auto", "openrouter", "deepseek") and os.environ.get("OPENROUTER_API_KEY"):
        return "openrouter"
    if pref in ("auto", "anthropic", "claude") and os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return None


NARR_SCHEMA = """Return ONLY one JSON object, no prose around it:
{
 "strength": "strong" | "neutral" | "weak",
 "conclusion": "3 to 4 sentences for the trader. What the market is actually trading on this asset right now, whether that is already priced in given the data below, how it bears on a %(side)s on a %(horizon)s horizon, and what would flip the view. Direct, specific, no hype, no hedging filler.",
 "narrative": "the live narrative in one sentence, or null if there is none",
 "catalysts": [{"what": "...", "date": "YYYY-MM-DD or null"}],
 "supply": "unlock, VC, insider selling or share dilution pressure in one sentence, or null",
 "sentiment": "who is talking about it (types of accounts, notable names) and whether they lean bull or bear, one sentence",
 "regional": "regional or timezone dynamics in one sentence, or null",
 "red_flags": ["short items, empty list if none"],
 "regime_change": true or false,
 "sources": [{"title": "...", "url": "https://..."}]
}
strong = a live story with fresh attention that the market is still acting on. weak = no story, a fading one, or a damaging one.
regime_change = true only for existential stories (a break, ban, split, hack of the core protocol, a trusted figure turning).
Give at most 5 sources, the posts or articles that matter most. Never invent a source, a date or a quote."""


def llm_prompt(q):
    kind = "stock (traded as a Hyperliquid equity perp)" if q.get("kind") == "equity" else "crypto asset"
    d = q.get("data") or {}
    lines = ["%s: %s" % (k, v) for k, v in d.items() if v not in (None, "")]
    return ("Research the current narrative for %s, a %s, as of today (%s UTC). Search X posts and news from the last "
            "7 days. Separate real catalysts from recycled SEO articles and ignore price-prediction spam.\n\n"
            "Market data the trader sees right now:\n%s\n\n%s") % (
        q.get("name") or q["coin"], kind, time.strftime("%Y-%m-%d %H:%M", time.gmtime()), "\n".join(lines) or "n/a",
        NARR_SCHEMA % {"side": q.get("side", "long"), "horizon": q.get("horizon", "swing")})


def http_json(url, body, headers, timeout=150):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers=dict({"Content-Type": "application/json"}, **headers), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %d: %s" % (e.code, e.read()[:300].decode("utf-8", "replace")))


def ask_anthropic(prompt):
    body = {"model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"), "max_tokens": 2000,
            "tools": [{"type": os.environ.get("ANTHROPIC_SEARCH_TOOL", "web_search_20250305"),
                       "name": "web_search", "max_uses": 6}],
            "messages": [{"role": "user", "content": prompt}]}
    r = http_json("https://api.anthropic.com/v1/messages", body,
                  {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
    return "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")


def ask_xai(prompt):
    body = {"model": os.environ.get("XAI_MODEL", "grok-4-fast"),
            "input": [{"role": "user", "content": prompt}],
            "tools": [{"type": "x_search"}, {"type": "web_search"}]}
    r = http_json("https://api.x.ai/v1/responses", body, {"Authorization": "Bearer " + os.environ["XAI_API_KEY"]})
    out = []
    for item in r.get("output", []) or []:
        for c in item.get("content", []) or []:
            if isinstance(c, dict) and c.get("text"):
                out.append(c["text"])
    return "".join(out) or r.get("output_text", "")


def ask_openrouter(prompt):
    body = {"model": os.environ.get("OPENROUTER_MODEL", "deepseek/deepseek-chat"),
            "plugins": [{"id": "web", "max_results": int(os.environ.get("OPENROUTER_WEB_RESULTS", "8"))}],
            "messages": [{"role": "user", "content": prompt}], "max_tokens": 2000}
    r = http_json("https://openrouter.ai/api/v1/chat/completions", body,
                  {"Authorization": "Bearer " + os.environ["OPENROUTER_API_KEY"],
                   "HTTP-Referer": "https://sparsitydata.com", "X-Title": "Sparsity Perps"})
    msg = (r.get("choices") or [{}])[0].get("message") or {}
    text = msg.get("content") or ""
    cites = [{"title": (a.get("url_citation") or {}).get("title") or "source",
              "url": (a.get("url_citation") or {}).get("url")} for a in msg.get("annotations") or []
             if a.get("type") == "url_citation"]
    return text, cites


def parse_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise RuntimeError("model returned no JSON")
    d = json.loads(m.group(0))
    if d.get("strength") not in ("strong", "neutral", "weak"):
        d["strength"] = "neutral"
    d["sources"] = [x for x in (d.get("sources") or []) if isinstance(x, dict) and
                    str(x.get("url", "")).startswith("http")][:5]
    return d


def llm_job(key, q, prov):
    try:
        cites = []
        if prov == "xai":
            text = ask_xai(llm_prompt(q))
        elif prov == "openrouter":
            text, cites = ask_openrouter(llm_prompt(q))
        else:
            text = ask_anthropic(llm_prompt(q))
        res = parse_json(text)
        if not res["sources"] and cites:  # fall back to the search plugin's own citations
            res["sources"] = [c for c in cites if str(c.get("url", "")).startswith("http")][:5]
        LLMJOBS[key] = {"status": "done", "at": time.time(), "provider": prov, "result": res,
                        "model": os.environ.get({"xai": "XAI_MODEL", "openrouter": "OPENROUTER_MODEL"}.get(prov, "ANTHROPIC_MODEL"))}
    except Exception as e:
        LLMJOBS[key] = {"status": "error", "at": time.time(), "provider": prov, "error": str(e)[:300]}


def llm_narrative(q):
    prov = llm_provider()
    if not prov:
        return {"status": "off", "reason": "Add OPENROUTER_API_KEY, XAI_API_KEY or ANTHROPIC_API_KEY to /etc/sparsity/env"}
    q["coin"] = norm(re.sub(r"[^A-Za-z0-9:]", "", q.get("coin", "")))[:20]
    if not q["coin"]:
        return {"status": "error", "error": "coin required"}
    key = "%s|%s|%s" % (q["coin"], q.get("side", "long"), q.get("horizon", "swing"))
    job = LLMJOBS.get(key)
    fresh = job and (job["status"] == "running" or time.time() - job["at"] < (LLM_TTL if job["status"] == "done" else 120))
    if not fresh or q.get("force"):
        if not (job and job["status"] == "running"):
            LLMJOBS[key] = job = {"status": "running", "at": time.time(), "provider": prov}
            threading.Thread(target=llm_job, args=(key, q, prov), daemon=True).start()
    return dict(job, key=key)


# ---------- exchange proxy: used when the browser cannot reach an exchange directly ----------
PROXY_HOSTS = {"fapi.binance.com", "api.binance.com", "api.hyperliquid.xyz", "api.exchange.coinbase.com"}


def proxy(method, target, body=None):
    t = urllib.parse.urlparse(target)
    if t.scheme != "https" or t.hostname not in PROXY_HOSTS:
        return 403, json.dumps({"error": "host not allowed"}).encode()
    def f():
        hdr = dict(UA)
        if body is not None:
            hdr["Content-Type"] = "application/json"
        req = urllib.request.Request(target, data=body, headers=hdr, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    key = "px:%s:%s:%s" % (method, target, body.decode() if body else "")
    return cached(key, 3, f)  # 3s cache keeps several tabs under the exchanges' rate limits


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _raw(self, code, body):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/narrative/llm":
            n = int(self.headers.get("Content-Length") or 0)
            try:
                q = json.loads(self.rfile.read(min(n, 20_000)) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            return self._send(200, llm_narrative(q))
        if u.path != "/proxy":
            return self._send(404, {"error": "unknown path"})
        target = (urllib.parse.parse_qs(u.query).get("u") or [""])[0]
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(n, 100_000)) if n else b""
        try:
            code, data = proxy("POST", target, body)
        except Exception as e:
            return self._send(502, {"error": str(e)})
        return self._raw(code, data)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        warn = []
        try:
            if u.path in ("/", "/index.html", "/sparsity-perps.html"):
                if not PAGE.exists():
                    return self._send(404, {"error": "put sparsity-perps.html next to sparsity_feed.py"})
                body = PAGE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            if u.path == "/logo":
                data, ct = logo((qs.get("tk") or [""])[0], (qs.get("kind") or ["crypto"])[0])
                if not data:
                    self.send_response(404)
                    self.send_header("Cache-Control", "max-age=3600")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Cache-Control", "max-age=604800")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            if u.path == "/proxy":
                try:
                    code, data = proxy("GET", (qs.get("u") or [""])[0])
                except Exception as e:
                    return self._send(502, {"error": str(e)})
                return self._raw(code, data)
            if u.path == "/health":
                return self._send(200, {"ok": True})
            if u.path == "/macro":
                r = cached("macro", 45, lambda: macro_readings(warn))
                heads = {k: cached("news:" + k, 300, lambda k=k: scored(k, warn)) for k in QUERIES}
                return self._send(200, dict(r, asof=time.time(), news=heads, warnings=warn))
            if u.path == "/fundamentals":
                coin = (qs.get("coin") or [""])[0]
                if not coin:
                    return self._send(400, {"error": "coin required"})
                d = cached("fund:" + norm(coin), 600, lambda: fundamentals(coin, warn))
                return self._send(200, dict(d, warnings=warn))
            if u.path == "/hl":
                coin = norm(re.sub(r"[^A-Za-z0-9:]", "", (qs.get("coin") or [""])[0]))
                watch(coin)
                out = hl_coin(coin)
                A = ASSET.get(coin)
                out["liqmap"] = liqmap(coin)
                out["asset"] = {k: v for k, v in A.items() if k != "holders_all"} if A else \
                    {"status": "collecting", "seen": len(TAPE.get(coin, {}))}
                return self._send(200, out)
            if u.path == "/hl/oi":
                return self._send(200, {"coin": norm((qs.get("coin") or [""])[0]),
                                        "points": OIH.get(norm((qs.get("coin") or [""])[0]), [])})
            if u.path == "/hl/top":
                return self._send(200, hl_top())
            if u.path == "/narrative":
                coin = (qs.get("coin") or [""])[0]
                name = (qs.get("name") or [""])[0]
                if not coin:
                    return self._send(400, {"error": "coin required"})
                d = cached("narr:" + norm(coin) + name, 600, lambda: narrative(coin, name, warn))
                return self._send(200, dict(d, warnings=warn))
            return self._send(404, {"error": "unknown path"})
        except Exception as e:
            return self._send(500, {"error": str(e), "warnings": warn})

    def log_message(self, fmt, *a):
        sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % a))


if __name__ == "__main__":
    print("Sparsity feed on http://127.0.0.1:%d  (Ctrl+C to stop)" % PORT)
    print("Scanning the top %d Hyperliquid wallets by 30d PnL every 5 minutes" % COHORT)
    threading.Thread(target=scan_loop, daemon=True).start()
    threading.Thread(target=oi_loop, daemon=True).start()
    threading.Thread(target=tape_loop, daemon=True).start()
    threading.Thread(target=asset_loop, daemon=True).start()
    url = "http://127.0.0.1:%d/" % PORT
    if PAGE.exists():
        print("Open %s in your browser" % url)
        if not os.environ.get("SPARSITY_SERVER"):
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    else:
        print("Put sparsity-perps.html next to this script to serve the page at %s" % url)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
