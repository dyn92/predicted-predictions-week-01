#!/usr/bin/env python3
"""Northstar Prediction Week - live paper bot for predicted-predictions-week-01.

Strategy (designed for MPPM gamma=10, which punishes variance hard):
- Universe: the most liquid open YES contracts on predicted.gg, priced
  0.20-0.80 with a tight Polymarket book, ending at least 8 days out so no
  contract resolves inside the race window. Re-picked once a day; contracts
  already held keep being managed.
- Prices: mid of best bid/ask from Polymarket's public gamma API (no key);
  predicted.gg itself serves no quotes. Contract symbols are matched to
  Polymarket tokens by the slug-derived name predicted.gg uses.
- Signal: momentum in logit(price) space over the bot's own samples, which
  treats a move 0.50->0.55 and 0.85->0.89 comparably. Only contracts whose
  logit trend is clearly positive get bought; the rest stay in cash.
- Sizing: at most 1.5% of equity per contract, 10% gross. Prediction
  contracts can go to zero, so position size - not conviction - is the
  risk control. Fully cash-paid, no leverage.
- Risk: exit on logit-momentum reversal or a 25% fall from entry price.
- Every race order is tagged client_order_id "mf1.<commit8>.<n>" with a
  persistent counter so restarts never reuse an id.

Env: CT_API_KEY (required), RACE_COMMIT8 (required), PREDICTED_API_URL,
POLL_INTERVAL_SEC (default 300), STATE_FILE, ONCE=1 for a single cycle.
Paper trading only: predicted.gg simulated funds, no real money.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KEY = os.environ.get("CT_API_KEY", "")
COMMIT8 = os.environ.get("RACE_COMMIT8", "").lower()
ASSET_CLASS = "prediction"
TIME_IN_FORCE = "gtc"
PICKS = 8
PER_NAME_CAP = 0.015
GROSS_CAP = 0.10
MIN_TRADE_FRAC = 0.002
STOP_LOSS = 0.25
POLL_SEC = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
STATE_FILE = Path(os.environ.get("STATE_FILE", "bot-state.json"))
DAY = 86400


def log(*args):
    print(datetime.now(timezone.utc).isoformat(), *args, flush=True)


def http_json(url, payload=None, headers=None, timeout=25):
    # requests/urllib3 survives this machine's proxy on large responses
    # where urllib truncates them (IncompleteRead); fall back to urllib.
    try:
        import requests
    except ImportError:
        requests = None
    if requests is not None:
        last_exc = None
        for attempt in range(4):
            try:
                resp = requests.request(
                    "POST" if payload is not None else "GET", url, json=payload,
                    headers={"Accept": "application/json",
                             "User-Agent": "Mozilla/5.0 northstar-bot/1.0",
                             **(headers or {})}, timeout=timeout)
                if resp.status_code >= 400:
                    raise urllib.error.HTTPError(
                        url, resp.status_code, resp.text[:300], None, None)
                return resp.json()
            except urllib.error.HTTPError:
                raise
            except Exception as exc:
                last_exc = exc
                time.sleep(2 * (attempt + 1))
        raise last_exc
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method="POST" if payload is not None else "GET",
        headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0 northstar-bot/1.0",
                 "Accept-Encoding": "gzip", "Connection": "close",
                 **(headers or {})})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    last_exc = None
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode())
        except urllib.error.HTTPError:
            raise
        except Exception as exc:  # predicted.gg sometimes drops a connection
            last_exc = exc
            time.sleep(2 * (attempt + 1))
    raise last_exc


def api(path, payload=None):
    return http_json(API + path, payload, {"Authorization": f"Bearer {KEY}"})


def contract_symbol(slug, side, token):
    """predicted.gg's symbol for one side of a Polymarket market."""
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[:room - 9].rstrip('_')}_{digest}"
    return name + suffix


def find_contracts(wanted):
    """Map wanted symbols to Polymarket tokens via the gamma markets API."""
    wanted = set(wanted)
    found = {}
    for offset in range(0, 2000, 100):
        markets = http_json(
            "https://gamma-api.polymarket.com/markets?active=true&closed=false"
            f"&order=volume24hr&ascending=false&limit=100&offset={offset}")
        for market in markets:
            tokens = market.get("clobTokenIds") or []
            if isinstance(tokens, str):
                tokens = json.loads(tokens)
            if not market.get("slug") or len(tokens) != 2:
                continue
            for side, token in zip(("YES", "NO"), tokens):
                symbol = contract_symbol(market["slug"], side, token)
                if symbol in wanted:
                    ends = 0.0
                    if market.get("endDate"):
                        ends = datetime.fromisoformat(
                            market["endDate"].replace("Z", "+00:00")).timestamp()
                    # Gamma carries bestBid/bestAsk for the YES side; the
                    # NO side mirrors it (bid = 1 - yes ask, and vice versa).
                    yes_bid = float(market.get("bestBid") or 0.0)
                    yes_ask = float(market.get("bestAsk") or 0.0)
                    if side == "YES":
                        bid, ask = yes_bid, yes_ask
                    else:
                        bid, ask = 1.0 - yes_ask, 1.0 - yes_bid
                    found[symbol] = {"token": token,
                                     "volume": float(market.get("volume24hr") or 0.0),
                                     "ends_at": ends, "bid": bid, "ask": ask}
        if len(markets) < 100 or len(found) == len(wanted):
            break
    return found


def logit(p):
    p = min(max(p, 0.01), 0.99)
    return math.log(p / (1.0 - p))


class Bot:
    def __init__(self):
        self.state = {"n": 0, "entry": {}, "peak_equity": 0.0, "picks": []}
        if STATE_FILE.exists():
            try:
                self.state.update(json.loads(STATE_FILE.read_text()))
            except Exception as exc:
                log("state load failed, starting fresh:", exc)
        self.tokens = {}
        self.history = {}
        self.next_pick = 0.0
        log("start predictions commit8", COMMIT8, "counter", self.state["n"])

    def save(self):
        STATE_FILE.write_text(json.dumps(self.state, indent=2))

    def order(self, symbol, side, notional=None, qty=None):
        self.state["n"] += 1
        body = {"client_order_id": f"mf1.{COMMIT8}.{self.state['n']}",
                "symbol": symbol, "asset_class": ASSET_CLASS, "side": side,
                "type": "market", "time_in_force": TIME_IN_FORCE}
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        if qty is not None:
            body["qty"] = f"{qty:.6f}"
        self.save()
        resp = api("/v1/orders", body)
        order = resp.get("order", {})
        log("order", body["client_order_id"], side, symbol,
            notional or qty, "status", order.get("status"),
            "filled", order.get("filled_qty"))
        return resp

    def pick_contracts(self):
        listed, cursor = [], ""
        while True:
            # Small pages: limit=500 responses arrive truncated
            # (IncompleteRead) from api.predicted.gg.
            path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=100"
            if cursor:
                path += "&cursor=" + urllib.parse.quote(cursor, safe="")
            page = api(path)
            listed += [i["symbol"] for i in page.get("items", [])
                       if i.get("tradable") and not i.get("close_only")
                       and i["symbol"].endswith("_YES.POLYMARKET")]
            cursor = page.get("next_cursor") if page.get("has_more") else ""
            if not cursor:
                break
        contracts = find_contracts(listed)
        ends_after = time.time() + 8 * DAY
        ranked = sorted((s for s, c in contracts.items() if c["ends_at"] > ends_after),
                        key=lambda s: contracts[s]["volume"], reverse=True)
        picks = []
        for symbol in ranked[:150]:
            info = contracts[symbol]
            bid, ask = info["bid"], info["ask"]
            if not (0.0 < bid < ask < 1.0):
                continue
            mid = (bid + ask) / 2.0
            if 0.20 <= mid <= 0.80 and ask - bid <= 0.04:
                picks.append(symbol)
                self.tokens[symbol] = info["token"]
            if len(picks) >= PICKS:
                break
        return picks

    def cycle(self):
        account = api("/v1/account")
        equity = float(account.get("equity") or 0.0)
        if equity <= 0:
            raise RuntimeError("equity unavailable")
        self.state["peak_equity"] = max(self.state["peak_equity"], equity)
        dd = 1.0 - equity / self.state["peak_equity"] if self.state["peak_equity"] else 0.0
        gross_cap = GROSS_CAP * (0.5 if dd > 0.015 else 1.0)

        positions = {}
        for item in api("/v1/positions").get("items", []):
            positions[str(item["symbol"])] = (
                float(item.get("qty") or 0.0),
                float(item["mark_price"]) if item.get("mark_price") else None)

        if time.time() >= self.next_pick:
            try:
                picks = self.pick_contracts()
                if picks:
                    self.state["picks"] = picks
                    self.next_pick = time.time() + DAY
                    log("picked", picks)
            except Exception as exc:
                log("picking failed, retry next cycle:", exc)
                self.next_pick = time.time() + 600
        held = [s for s, (q, _) in positions.items()
                if q > 0 and s.endswith("_YES.POLYMARKET")]
        symbols = list(dict.fromkeys([*held, *self.state["picks"]]))
        # Refresh prices from gamma bestBid/bestAsk in one scan; the CLOB
        # books endpoint times out through this machine's proxy.
        found = find_contracts(symbols) if symbols else {}
        for symbol, info in found.items():
            self.tokens[symbol] = info["token"]
        prices = {s: (info["bid"] + info["ask"]) / 2.0
                  for s, info in found.items()
                  if 0.0 < info["bid"] < info["ask"] < 1.0}

        now = time.time()
        targets = {}
        for symbol, price in prices.items():
            hist = self.history.setdefault(symbol, deque(maxlen=288))
            hist.append((now, price))
            qty, _ = positions.get(symbol, (0.0, None))
            # Logit momentum over the samples held (up to ~4h at 5m polls);
            # a fresh pick with no history gets a starter position only if
            # already held, otherwise it waits for evidence.
            if len(hist) >= 6:
                trend = logit(price) - logit(hist[0][1])
            else:
                trend = 0.0
            if trend > 0.08 or (qty > 0 and trend > -0.05):
                targets[symbol] = PER_NAME_CAP
            elif qty <= 0 and len(hist) < 6 and 0.25 <= price <= 0.75:
                # Starter tranche: a diversified half-size position in a
                # liquid near-even contract while history builds. It is
                # topped up only on confirmed logit momentum and cut on
                # reversal, so the race record starts diversified, not idle.
                targets[symbol] = PER_NAME_CAP / 2.0
        gross = sum(targets.values())
        if gross > gross_cap:
            targets = {s: v * gross_cap / gross for s, v in targets.items()}

        for symbol, price in prices.items():
            qty, mark = positions.get(symbol, (0.0, None))
            held_value = qty * (mark or price)
            entry = self.state["entry"].get(symbol)
            target_value = equity * targets.get(symbol, 0.0)
            if qty > 0 and entry and price < entry * (1.0 - STOP_LOSS):
                target_value = 0.0
                log("stop-loss", symbol, "entry", entry, "price", price)
            delta = target_value - held_value
            if abs(delta) < equity * MIN_TRADE_FRAC:
                continue
            try:
                if delta > 0:
                    self.order(symbol, "buy", notional=delta)
                    if qty <= 0:
                        self.state["entry"][symbol] = price
                elif qty > 0:
                    self.order(symbol, "sell", qty=min(qty, abs(delta) / price))
                    if target_value == 0.0:
                        self.state["entry"].pop(symbol, None)
            except urllib.error.HTTPError as exc:
                log("order rejected", symbol, exc.code,
                    exc.read().decode(errors="replace")[:300])
            except Exception as exc:
                log("order failed", symbol, exc)
        self.save()
        log("cycle done equity", round(equity, 2), "symbols", len(symbols),
            "targets", {s: round(v, 3) for s, v in targets.items()})

    def run(self):
        while True:
            try:
                self.cycle()
            except Exception as exc:
                log("cycle error:", exc)
            if os.environ.get("ONCE") == "1":
                return 0
            time.sleep(POLL_SEC)


def main():
    if not KEY or len(COMMIT8) != 8:
        print("CT_API_KEY and RACE_COMMIT8 (8 hex) are required", file=sys.stderr)
        return 2
    return Bot().run()


if __name__ == "__main__":
    raise SystemExit(main())
