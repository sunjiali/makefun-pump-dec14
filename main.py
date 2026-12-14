"""Conservative pump.fun paper bot for the agent-fun/replay/v2 hello/batch/orders protocol.

Idea: trade few, proven coins only. A mint must already have real SOL in its
curve, several distinct buyers, buy-heavy flow and fresh but not parabolic
momentum before we touch it. Position size is a fraction of the harness size
cap, half is banked at the first take-profit, the rest rides a trailing stop.
A drawdown circuit breaker shrinks then stops new buys, a pace check relaxes
the entry filters only if the 20-coin guardrail is at risk late in the
window, and everything is flattened near the end of the 6-hour slot window.
Deterministic: no clock, no randomness, candidates sorted before ordering.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters, strict tier first; looser tiers only on pace shortfall ---
TIERS = (
    # rq_min, rq_max (SOL), trades, buyers, buy_share, age_max, mom_min, mom_max
    (1.2, 48.0, 6, 5, 0.55, 2400, 1.045, 1.75),
    (0.8, 55.0, 4, 3, 0.52, 6000, 1.030, 1.90),
    (1.3, 70.0, 3, 2, 0.50, 12000, 1.000, 2.20),
)
AGE_MIN = 20            # slots after first sighting before a mint can qualify
MOM_SLOTS = 70          # momentum lookback, in slots
PEAK_DD_MAX = 0.22      # skip mints already >22% below their peak price
SIZE_FRAC = 0.85        # fraction of the per-order size cap we actually use
SIZE_MAX = int(0.42 * SOL)
SIZE_MIN = int(0.035 * SOL)
BUY_SLIPPAGE_BPS = 800
SELL_SLIPPAGE_BPS = 1000

# --- exits ---
STOP_RATIO = 0.86       # hard stop: -14% versus unit cost
BANK_RATIO = 1.50       # sell half here, let the rest run
TRAIL_ARM = 1.28        # trailing stop arms once up 28%
TRAIL_DROP = 0.14       # ... and fires 14% below the peak ratio
TIME_STOP = 1500        # slots (~10 min) to prove itself
TIME_MIN_RATIO = 1.06
MAX_HOLD = 5200         # slots, hard cap on holding time

# --- window / risk ---
WINDOW_SLOTS = 54_000   # 6 hours at ~2.5 slots per second
NO_BUY_AFTER = 50_000
FLATTEN_AT = 52_800
MAX_BUYS = 60
DD_HALVE = -0.35        # SOL of marked PnL: halve size below this
DD_STOP = -0.70         # SOL of marked PnL: stop opening below this


class MintStats:
    __slots__ = ("first_slot", "trades", "buyers", "buy_vol", "sell_vol",
                 "peak_price", "hist")

    def __init__(self, slot):
        self.first_slot = slot
        self.trades = 0
        self.buyers = set()
        self.buy_vol = 0
        self.sell_vol = 0
        self.peak_price = 0.0
        self.hist = deque()


class PositionMeta:
    __slots__ = ("entry_slot", "peak_ratio", "banked")

    def __init__(self, slot):
        self.entry_slot = slot
        self.peak_ratio = 1.0
        self.banked = False


stats = {}
meta = {}
bought = set()          # mints we have sent a buy for (distinct-coin pace)
rejected_at = {}        # mint -> slot of last refused buy (retry cooldown)
first_slot = None
buys_sent = 0


def curve_price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def note_events(state, batch):
    """Fold this batch's events into per-mint flow stats; return touched mints."""
    slot = batch["slot"]
    touched = []
    for e in batch["events"]:
        mint = e["mint"]
        st = stats.get(mint)
        if st is None:
            st = stats[mint] = MintStats(slot)
        if e["event"] == "TradeEvent":
            st.trades += 1
            amount = int(e.get("quote_amount") or e.get("sol_amount") or 0)
            if e.get("is_buy"):
                st.buy_vol += amount
                if e.get("user"):
                    st.buyers.add(e["user"])
            else:
                st.sell_vol += amount
            touched.append(mint)
        price = curve_price(state.curves.get(mint))
        if price > 0:
            if price > st.peak_price:
                st.peak_price = price
            if not st.hist or slot - st.hist[-1][0] >= 10:
                st.hist.append((slot, price))
                while st.hist and slot - st.hist[0][0] > 3000:
                    st.hist.popleft()
    return touched


def momentum(st, slot, price):
    old = None
    for s0, p0 in st.hist:
        if s0 <= slot - MOM_SLOTS:
            old = p0
        else:
            break
    if old is None or old <= 0:
        return None
    return price / old


def marked_pnl_sol(state):
    capital = int(state.hello["capital"]["lamports"])
    value = state.cash
    for mint, holding in state.positions.items():
        price = curve_price(state.curves.get(mint))
        value += int(holding.token_amount * price * 0.97)
    return (value - capital) / SOL


def pick_tier(elapsed):
    """0 = strict. Loosen only when the distinct-coin pace falls behind."""
    expected = 26.0 * elapsed / 48_000
    shortfall = expected - len(bought)
    if elapsed > 40_000 and len(bought) < 20:
        return 2
    if shortfall > 4 or (elapsed > 30_000 and len(bought) < 14):
        return 1
    return 0


def exit_orders(state, slot, elapsed, pending_mints):
    orders = []
    for mint in sorted(state.positions):
        holding = state.positions[mint]
        m = meta.get(mint)
        if m is None:
            m = meta[mint] = PositionMeta(slot)
        curve = state.curves.get(mint)
        if curve is None or curve.complete or mint in pending_mints:
            continue
        unit_cost = holding.cost_lamports / holding.token_amount
        ratio = curve_price(curve) / unit_cost if unit_cost > 0 else 1.0
        if ratio > m.peak_ratio:
            m.peak_ratio = ratio
        hold = slot - m.entry_slot
        sell_all = (
            ratio <= STOP_RATIO
            or (m.peak_ratio >= TRAIL_ARM and ratio <= m.peak_ratio * (1 - TRAIL_DROP))
            or (hold >= TIME_STOP and ratio < TIME_MIN_RATIO)
            or hold >= MAX_HOLD
            or elapsed >= FLATTEN_AT
        )
        if sell_all:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            pending_mints.add(mint)
        elif not m.banked and ratio >= BANK_RATIO:
            half = holding.token_amount // 2
            if half > 0:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": half,
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
                pending_mints.add(mint)
                m.banked = True
    for mint in list(meta):
        if mint not in state.positions and mint not in pending_mints:
            del meta[mint]
    return orders


def entry_orders(state, slot, elapsed, touched, pending_mints, room):
    global buys_sent
    if elapsed >= NO_BUY_AFTER or buys_sent >= MAX_BUYS or room <= 0:
        return []
    pnl = marked_pnl_sol(state)
    if pnl <= DD_STOP and len(bought) >= 20:
        return []                       # circuit breaker: protect the bankroll
    size_scale = 0.5 if pnl <= DD_HALVE else 1.0
    rq_min, rq_max, trades_min, buyers_min, share_min, age_max, mom_lo, mom_hi = \
        TIERS[pick_tier(elapsed)]
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    cands = []
    for mint in dict.fromkeys(touched):
        if mint in state.positions or mint in pending_mints or mint in bought:
            continue
        if slot - rejected_at.get(mint, -10**9) < 500:
            continue
        st = stats[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        age = slot - st.first_slot
        if age < AGE_MIN or age > age_max:
            continue
        rq = curve.real_quote_reserves / SOL
        if rq < rq_min or rq > rq_max:
            continue
        if st.trades < trades_min or len(st.buyers) < buyers_min:
            continue
        total = st.buy_vol + st.sell_vol
        if total <= 0 or st.buy_vol / total < share_min:
            continue
        price = curve_price(curve)
        if st.peak_price > 0 and price < st.peak_price * (1 - PEAK_DD_MAX):
            continue
        mom = momentum(st, slot, price)
        if mom is None or mom < mom_lo or mom > mom_hi:
            continue
        cands.append((curve.real_quote_reserves, mint))
    cands.sort(key=lambda c: (-c[0], c[1]))
    orders = []
    for _rq, mint in cands:
        if len(orders) >= room or len(orders) >= caps["max_orders_per_batch"]:
            break
        cap = state.max_buy_lamports(mint)
        amount = int(min(cap * SIZE_FRAC, SIZE_MAX) * size_scale)
        if amount < SIZE_MIN or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx
        bought.add(mint)
        buys_sent += 1
    return orders


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    elapsed = slot - first_slot
    for f in batch["fills"]:
        if f["status"] == "filled":
            continue
        if f["side"] == "buy":
            bought.discard(f["mint"])   # refused buys do not count for pace
            rejected_at[f["mint"]] = slot
        elif f["mint"] in meta:
            meta[f["mint"]].banked = False
    touched = note_events(state, batch)
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    orders = exit_orders(state, slot, elapsed, pending_mints)
    room = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    orders += entry_orders(state, slot, elapsed, touched, pending_mints, room)
    return orders[: state.hello["caps"]["max_orders_per_batch"]]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
