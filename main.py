"""cbBTC 1-minute scalp-race bot for make.fun (agent-fun/bars-replay/v1).

Design ("drift holder with wiggle turnover"), all decisions on closed
1-minute bars; orders fill at the next bar's open:

The economics drive everything. A round trip pays ~12 bps of fixed fee and
slippage plus price impact that grows with order size, so turnover is the
enemy and size is kept moderate. But the race only pays entries with at
least 20 filled orders on its 240 bars, so the bot must keep turning over
even while it wants to sit still. It resolves the tension three ways:

- Core position ($700): the bot is long by default. Once it has 30 bars of
  tape, it buys unless the last 30 bars fell more than 25 bps, and it then
  simply holds: the only exit is a catastrophe trailing stop 260 bps under
  the peak close. Every tighter exit was tested and thrown away - on a
  tape whose ordinary chop is +/-100 bps over a few hours, regime brakes
  and trailing stops sell the dips and buy back the recoveries, paying a
  round trip each time to end up behind buy-and-hold. The dev window's
  whole peak-to-trough drawdown is 227 bps, so the 260 bps stop never
  fires there; it exists for a true crash in the race window.
- Wiggle slices ($100): while the core is held, a slice is sold only when
  the filled count is behind schedule, and bought back on weakness (10 bps
  under the slice's sell price) or when the schedule gets urgent. Selling
  into strength was tested and thrown away: it kept trimming the core in
  the middle of the drift it exists to capture. Each slice cycle is two
  fills at the minimum size, which is what keeps the count on schedule at
  the lowest possible churn cost.
- Recovery entries ($250): while flat outside a crash, a drop of 15 bps or
  more over 2 bars is bought for the bounce this thin pool's prices make
  after a jump; exit at +30 bps, a 30 bps trailing stop, or 90 bars.
- Pace probes ($100, the minimum buy): if the filled count still falls
  behind schedule (the 20-fill bar met inside a window's first 220 bars,
  then a slow maintenance cadence), a minimum-size probe with a tight
  +16 / -20 bps bracket keeps the count honest. It is the only
  deliberately near-breakeven piece, and it is sized at the minimum for
  that reason.

No clock, no files, no randomness: two runs on the same bars produce the
same orders byte for byte. All price comparisons are integer bps.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
BPS = 10_000
QUOTE = 1_000_000

CORE_NOTIONAL = 700_000_000  # $700
RECOVERY_NOTIONAL = 250_000_000  # $250
PROBE_NOTIONAL = 100_000_000  # $100, the minimum buy
SLICE_NOTIONAL = 100_000_000  # $100, the minimum, per wiggle slice
SLICE_SELL_VALUE = 105_000_000  # aim a slice sale at $105: the $100 minimum is
# checked on the sale's value at the decision close, and integer truncation
# would otherwise land it a hair under the floor and get it rejected
MAX_SLIPPAGE_BPS = 500

MEAN_LOOKBACK = 120
ENTRY_LOOKBACK = 30
ENTRY_MIN_BPS = -25  # buy the core unless the last 30 bars fell harder than this
CORE_TRAIL_BPS = 260  # catastrophe stop only; ordinary chop never reaches it

DIP_LOOKBACK = 2
DIP_MIN_BPS = 15
CRASH_FLOOR_BPS = -45  # 120-bar return under this: no dip buying
RECOVERY_TP_BPS = 30
RECOVERY_TRAIL_BPS = 30
RECOVERY_MAX_BARS = 90

SLICE_STRONG_BPS = 10  # a pace slice sells at once this far over the average entry
SLICE_REBUY_BELOW_BPS = 10  # buy it back this far under the slice sell price
SLICE_REBUY_MAX_BARS = 14
SLICE_MIN_POSITION = 300_000_000  # only slice a position worth at least $300

PACE_FILL_EVERY = 9  # cadence that puts ~24 fills inside the first 216 bars
PACE_FAST_BARS = 216  # ... of any window; longer windows only need the gate
PACE_SLOW_EVERY = 60  # maintenance cadence after that
PACE_MIN_GAP = 8  # bars since the last fill before a probe may fire

PROBE_TP_BPS = 16
PROBE_SL_BPS = 20
PROBE_MAX_BARS = 14

REENTRY_COOLDOWN = 3


def ret_bps(now, past):
    if past <= 0:
        return 0
    return (now * BPS) // past - BPS


def pace_target(seq):
    """Filled orders the bot wants by this bar: the race bar (20 fills in
    240 bars) met with margin inside the first 216 bars of any window,
    then a slow maintenance cadence so a long dev window is not churned
    to death."""
    fast = min(seq + PACE_FILL_EVERY, PACE_FAST_BARS) // PACE_FILL_EVERY
    slow = max(0, seq - PACE_FAST_BARS) // PACE_SLOW_EVERY
    return fast + slow


class Bot:
    def __init__(self):
        self.closes = []
        self.order_no = 0
        self.pending = {}  # client_id -> role
        self.kind = None  # "core" | "recovery" | "probe" for the open position
        self.entry_price = 0  # weighted average entry fill price of the position
        self.entry_qty = 0
        self.held_since = -1
        self.peak = 0
        self.fills = 0
        self.last_fill_seq = -10**9
        self.cooldown_until = -1
        self.slice_out = False
        self.slice_sell_price = 0
        self.slice_since = -1
        self.slice_qty = 0

    # -- order helpers -------------------------------------------------
    def _send(self, side, role, amount_key, amount):
        self.order_no += 1
        cid = f"x{self.order_no}"
        self.pending[cid] = role
        return {
            "side": side,
            "client_id": cid,
            "symbol": SYMBOL,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
            amount_key: amount,
        }

    def buy(self, role, notional):
        return self._send("buy", role, "notional_quote_units", notional)

    def sell_qty(self, role, qty):
        return self._send("sell", role, "qty", qty)

    # -- main entry ----------------------------------------------------
    def on_batch(self, state, batch):
        seq = state.seq
        for fill in batch["fills"]:
            role = self.pending.pop(fill["client_id"], None)
            if fill["status"] != "filled":
                continue
            self.fills += 1
            self.last_fill_seq = seq
            if fill["side"] == "buy":
                price = int(fill["price"])
                qty = int(fill["qty"])
                if role in ("core", "recovery", "probe"):
                    self.kind = role
                    self.entry_price = price
                    self.entry_qty = qty
                    self.held_since = seq
                    self.peak = state.close(SYMBOL) or price
                elif role == "rebuy":
                    # A slice returns: fold it into the average entry.
                    total = self.entry_qty + qty
                    if total > 0:
                        self.entry_price = (self.entry_price * self.entry_qty + price * qty) // total
                    self.entry_qty = total
                    self.slice_out = False
            else:  # sell
                if role == "slice":
                    self.slice_out = True
                    self.slice_sell_price = int(fill["price"])
                    self.slice_since = seq
                    self.slice_qty = int(fill["qty"])
                    self.entry_qty -= int(fill["qty"])
                elif role == "exit":
                    self.kind = None
                    self.entry_price = 0
                    self.entry_qty = 0
                    self.slice_out = False
                    self.cooldown_until = seq + REENTRY_COOLDOWN

        bar = None
        for b in batch["bars"]:
            if b["symbol"] == SYMBOL:
                bar = b
        if bar is None:
            return []
        close = int(bar["c"])
        self.closes.append(close)
        if len(self.closes) > 400:
            del self.closes[: len(self.closes) - 400]

        holding = state.positions.get(SYMBOL)
        if holding is not None:
            if close > self.peak:
                self.peak = close
            return self._holding_orders(state, holding, close, seq)
        if self.pending:
            return []
        return self._flat_orders(state, close, seq)

    # -- while holding ---------------------------------------------------
    def _holding_orders(self, state, holding, close, seq):
        if self.kind is None:
            return [self.sell_qty("exit", holding.qty)]
        held = seq - self.held_since
        # Exits first.
        if self.kind == "core":
            if close * BPS <= self.peak * (BPS - CORE_TRAIL_BPS):
                return [self.sell_qty("exit", holding.qty)]
        elif self.kind == "recovery":
            if close * BPS >= self.entry_price * (BPS + RECOVERY_TP_BPS):
                return [self.sell_qty("exit", holding.qty)]
            if close * BPS <= self.peak * (BPS - RECOVERY_TRAIL_BPS) and held >= 3:
                return [self.sell_qty("exit", holding.qty)]
            if held >= RECOVERY_MAX_BARS:
                return [self.sell_qty("exit", holding.qty)]
        else:  # probe
            if close * BPS >= self.entry_price * (BPS + PROBE_TP_BPS):
                return [self.sell_qty("exit", holding.qty)]
            if close * BPS <= self.entry_price * (BPS - PROBE_SL_BPS):
                return [self.sell_qty("exit", holding.qty)]
            if held >= PROBE_MAX_BARS:
                return [self.sell_qty("exit", holding.qty)]
        # Turnover: buy a slice back, or sell one when the count is behind.
        # Urgency is tiered: one fill behind, only well-priced cycles run
        # (sell into strength, buy back on weakness); further behind, stale
        # cycles are allowed; three or more behind, the cycle runs at once.
        if self.kind == "core":
            behind = pace_target(seq) - self.fills
            if self.slice_out:
                cheap = close * BPS <= self.slice_sell_price * (BPS - SLICE_REBUY_BELOW_BPS)
                due = seq - self.slice_since >= SLICE_REBUY_MAX_BARS
                if (cheap or (due and behind >= 2) or behind >= 3) and state.cash >= SLICE_NOTIONAL:
                    return [self.buy("rebuy", SLICE_NOTIONAL)]
            elif behind >= 1:
                pos_value = state.value(SYMBOL, holding.qty)
                strong = close * BPS >= self.entry_price * (BPS + SLICE_STRONG_BPS)
                stale = seq - self.last_fill_seq >= 16
                if pos_value >= SLICE_MIN_POSITION and (strong or (stale and behind >= 2) or behind >= 3):
                    qty = self._qty_for_value(SLICE_SELL_VALUE, close)
                    if 0 < qty < holding.qty:
                        return [self.sell_qty("slice", qty)]
        return []

    @staticmethod
    def _qty_for_value(quote_units, price):
        # qty (scale 8) whose value at `price` (scale 5) is ~quote_units (scale 6):
        # value = qty * price * 10^6 / 10^13  ->  qty = quote_units * 10^7 / price
        return quote_units * 10**7 // price

    # -- while flat ------------------------------------------------------
    def _flat_orders(self, state, close, seq):
        if seq < self.cooldown_until:
            return []
        closes = self.closes
        look = min(len(closes) - 1, MEAN_LOOKBACK)
        trend = ret_bps(close, closes[-1 - look]) if look >= 30 else 0
        # Core entry: long by default once there is a little tape, unless
        # the tape is falling hard.
        if len(closes) > ENTRY_LOOKBACK:
            if ret_bps(close, closes[-1 - ENTRY_LOOKBACK]) > ENTRY_MIN_BPS:
                if state.cash >= CORE_NOTIONAL:
                    return [self.buy("core", CORE_NOTIONAL)]
        # Recovery entry: a sharp 2-bar drop outside a crash.
        if len(closes) > 10 and len(closes) > DIP_LOOKBACK and trend > CRASH_FLOOR_BPS:
            if ret_bps(close, closes[-1 - DIP_LOOKBACK]) <= -DIP_MIN_BPS:
                if state.cash >= RECOVERY_NOTIONAL:
                    return [self.buy("recovery", RECOVERY_NOTIONAL)]
        # Bring a stranded slice home as a small position of its own.
        if self.slice_out and state.cash >= SLICE_NOTIONAL:
            self.slice_out = False
            return [self.buy("recovery", SLICE_NOTIONAL)]
        # Pace probe.
        behind = self.fills < pace_target(seq)
        if behind and seq - self.last_fill_seq >= PACE_MIN_GAP and state.cash >= PROBE_NOTIONAL:
            return [self.buy("probe", PROBE_NOTIONAL)]
        return []


_bot = Bot()


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


makefun_bars.run(on_batch)
