#!/usr/bin/env python3
"""Tidepool Rotation: a deterministic paper-trading bot for bars-replay/v1.

The house baseline spreads capital evenly over the whole universe and holds
it for the whole window, memes and majors alike, uptrend or down. This bot
tries to beat it with three structural edges rather than prediction:

1. Concentration in strength. Every REBALANCE_EVERY bars it ranks symbols by
   volatility-adjusted momentum (12h and 24h log returns over realised
   hourly volatility, gated by price above its 24h EMA) and holds only the
   top TOP_N, sized inversely to volatility so a jumpy meme never gets the
   same weight as a calm major.
2. Breadth-gated exposure. Total target exposure scales with the share of
   the universe in a positive 24h trend: fully invested when the tide is in,
   mostly in cash when it is out. A drawdown guard cuts exposure further if
   equity falls far from its peak.
3. Low churn. Rotations are infrequent, incumbents get a score bonus so a
   challenger must be clearly better to displace them, weight drift inside a
   band is ignored, and the only intra-period action is a momentum stop.

Before any history exists it opens a majors-tilted basket (memes start
underweight versus the equal-weight baseline) so it is never idle in cash
while the market moves; with a warm-up it rotates immediately instead.

Long-only, no network, no clock, no randomness: identical input lines give
byte-identical reply lines. It speaks agent-fun/bars-replay/v1 directly:
one JSON object per line on stdin (hello, batch..., done), one reply line
per batch on stdout. Orders fill at the next bar's open per the protocol;
positions left at the end are flattened by the harness.
"""

import json
import math
import sys

TOP_N = 4                 # symbols held after a rotation
MAX_WEIGHT = 0.24         # per-symbol target ceiling, under the 25% cap
REBALANCE_EVERY = 12      # bars between rotations
MIN_HISTORY = 13          # closes needed before momentum is trusted
BAND = 0.025              # ignore weight drift smaller than 2.5% of equity
INCUMBENT_BONUS = 1.20    # score multiplier for a symbol already held
STOP_MOM12 = -0.045       # sell a holding down this much over the fast horizon
MAX_SLIPPAGE_BPS = 300    # tolerate hourly gaps, refuse true dislocations
# Opening-basket prior weights: calm majors heavy, memes light. Symbols not
# listed get the default. Normalised at runtime over priced symbols.
OPENING_PRIOR = {"SOL": 3.0, "WETH": 3.0, "JITOSOL": 3.0, "RAY": 2.0}
OPENING_DEFAULT = 1.0
OPENING_EXPOSURE = 0.94


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.peak_equity = self.equity
        self.opened = False
        self.last_rebalance = -10 ** 9
        self.pending_targets = None   # rotation targets not yet reached
        self.pending_since = -10 ** 9
        self.seq = -1

    # -- account helpers -------------------------------------------------
    def price(self, symbol):
        bar = self.latest.get(symbol)
        if bar is None:
            return None
        return int(bar["c"]) / 10 ** self.meta[symbol]["price_scale"]

    def position_value(self, symbol):
        held = self.positions.get(symbol)
        bar = self.latest.get(symbol)
        if not held or bar is None:
            return 0
        m = self.meta[symbol]
        return (held[0] * int(bar["c"]) * 10 ** self.hello["capital"]["quote_scale"]
                // 10 ** (m["qty_scale"] + m["price_scale"]))

    def weight_room(self, symbol):
        cap = self.hello["caps"]["max_weight_bps"] * self.equity // 10000
        return max(0, cap - self.position_value(symbol))

    # -- signal ----------------------------------------------------------
    def signal(self, symbol):
        """(score, mom_fast, mom_slow, vol) or None without enough history.

        Score is blended fast/slow momentum per unit of realised volatility;
        it is zeroed when price sits below its EMA, so a bounce inside a
        downtrend does not qualify as strength. Horizons are 12h/24h once
        25 closes exist and 6h/12h before that, so the first rotation can
        happen half a day in instead of leaving the opening basket to ride
        a full day unexamined.
        """
        c = self.closes[symbol]
        if len(c) < MIN_HISTORY or c[-1] <= 0:
            return None
        slow = 24 if len(c) >= 25 else 12
        fast = slow // 2
        mom_fast = math.log(c[-1] / c[-1 - fast])
        mom_slow = math.log(c[-1] / c[-1 - slow])
        rets = [math.log(c[i] / c[i - 1]) for i in range(len(c) - slow, len(c))]
        mean = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
        vol = max(vol, 0.002)
        k = 2.0 / (slow + 1.0)
        ema = c[-1 - slow]
        for px in c[-slow:]:
            ema = px * k + ema * (1.0 - k)
        score = (0.45 * mom_fast + 0.55 * mom_slow) / (vol * math.sqrt(slow))
        if c[-1] < ema:
            score = min(score, 0.0)
        return score, mom_fast, mom_slow, vol

    def exposure_scale(self, breadth):
        """Breadth (share of universe trending up) and drawdown set exposure."""
        scale = 0.45 + 0.55 * breadth
        if self.peak_equity > 0:
            dd = 1.0 - self.equity / self.peak_equity
            if dd > 0.14:
                scale *= 0.3
            elif dd > 0.08:
                scale *= 0.55
        return scale

    # -- order construction ----------------------------------------------
    def orders_toward(self, targets):
        """Orders moving holdings toward {symbol: target value in quote units}.

        Sells first; buys are clipped by cash on hand (sell proceeds do not
        fund buys in the same reply), the weight cap and the min notional.
        A target of zero always exits fully, band or not.
        """
        min_notional = int(self.hello["fees"]["min_notional_quote_units"])
        orders = []
        for symbol in sorted(self.positions):
            held_qty, _ = self.positions[symbol]
            value = self.position_value(symbol)
            target = targets.get(symbol, 0)
            if value <= 0:
                continue
            if target > 0 and value - target < BAND * self.equity:
                continue
            qty = held_qty if target <= 0 else held_qty * (value - target) // value
            if qty > 0:
                orders.append({"side": "sell", "symbol": symbol, "qty": str(qty),
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash_left = self.cash
        for symbol in sorted(targets):
            gap = targets[symbol] - self.position_value(symbol)
            if gap < BAND * self.equity:
                continue
            spend = min(gap, cash_left, self.weight_room(symbol))
            if spend < min_notional:
                continue
            cash_left -= spend
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": str(int(spend)),
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
        return orders[: self.hello["caps"]["max_orders_per_bar"]]

    def opening_basket(self):
        priced = [s for s in sorted(self.symbols) if self.price(s) is not None]
        if not priced:
            return []
        priors = {s: OPENING_PRIOR.get(s, OPENING_DEFAULT) for s in priced}
        total = sum(priors.values())
        targets = {}
        for s in priced:
            weight = min(OPENING_EXPOSURE * priors[s] / total, MAX_WEIGHT)
            targets[s] = int(self.equity * weight)
        return self.orders_toward(targets)

    def rotation_targets(self):
        signals = {}
        for symbol in sorted(self.symbols):
            got = self.signal(symbol)
            if got is not None:
                signals[symbol] = got
        if not signals:
            return None
        breadth = sum(1 for g in signals.values() if g[2] > 0) / len(signals)
        ranked = []
        for symbol, (score, _m12, _m24, vol) in signals.items():
            if symbol in self.positions and score > 0:
                score *= INCUMBENT_BONUS
            ranked.append((score, symbol, vol))
        ranked.sort(key=lambda x: (-x[0], x[1]))
        picks = [(s, v) for score, s, v in ranked[:TOP_N] if score > 0]
        if not picks:
            return {}
        # Inverse-volatility weights within the breadth-scaled exposure.
        exposure = min(0.97, TOP_N * MAX_WEIGHT) * self.exposure_scale(breadth)
        inv = {s: 1.0 / v for s, v in picks}
        inv_total = sum(inv.values())
        targets = {}
        for symbol, _vol in picks:
            weight = min(exposure * inv[symbol] / inv_total, MAX_WEIGHT)
            targets[symbol] = int(self.equity * weight)
        return targets

    # -- per-batch decision ----------------------------------------------
    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol not in self.meta:
                continue
            self.latest[symbol] = bar
            close = int(bar["c"]) / 10 ** self.meta[symbol]["price_scale"]
            if close > 0:
                history = self.closes[symbol]
                history.append(close)
                # Signals only ever look back 25 closes; keep a bounded
                # window so a long replay cannot grow memory without limit.
                if len(history) > 200:
                    del history[:-100]
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                          for p in account["positions"]}
        self.peak_equity = max(self.peak_equity, self.equity)

        if self.seq < self.warmup:
            return []

        have_history = any(len(c) >= MIN_HISTORY for c in self.closes.values())
        if not self.opened:
            self.opened = True
            if have_history:
                targets = self.rotation_targets()
                if targets is not None:
                    self.last_rebalance = self.seq
                    self.pending_targets = targets
                    self.pending_since = self.seq
                    return self.orders_toward(targets)
            return self.opening_basket()

        if self.seq - self.last_rebalance < REBALANCE_EVERY or not have_history:
            # A rotation's buys are clipped by cash on hand because the same
            # reply's sell proceeds land a bar later; retry the unreached
            # targets for a few bars so freed cash is put to work instead of
            # idling until the next rotation.
            if self.pending_targets is not None and self.seq - self.pending_since <= 3:
                orders = self.orders_toward(self.pending_targets)
                if orders:
                    return orders
                self.pending_targets = None
            targets = {s: self.position_value(s) for s in self.positions}
            stopped = False
            for symbol in sorted(self.positions):
                got = self.signal(symbol)
                if got is not None and got[1] < STOP_MOM12:
                    targets[symbol] = 0
                    stopped = True
            return self.orders_toward(targets) if stopped else []

        targets = self.rotation_targets()
        if targets is None:
            return []
        self.last_rebalance = self.seq
        self.pending_targets = targets
        self.pending_since = self.seq
        return self.orders_toward(targets)


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            wire = []
            for i, order in enumerate(orders):
                entry = {"side": order["side"], "client_id": f"o{msg['seq']}-{i}",
                         "symbol": order["symbol"]}
                if order["side"] == "buy":
                    entry["notional_quote_units"] = order["notional_quote_units"]
                else:
                    entry["qty"] = order["qty"]
                entry["max_slippage_bps"] = order["max_slippage_bps"]
                wire.append(entry)
            out.write(json.dumps({"type": "reply", "seq": msg["seq"], "orders": wire},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
