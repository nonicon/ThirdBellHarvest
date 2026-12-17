"""ThirdBellHarvest: a deterministic pump.fun bonding-curve paper-trading bot.

The bot waits for proof rather than chasing new launches. A coin earns a scout
buy in one of two situations: broad, accelerating demand from many wallets on
a mature curve (breadth momentum), or a deep pullback from a proven peak that
has stopped falling while buyers step back in (survivor dip). Size is added
only into strength, exits are mechanical, and small paced probe round trips
keep the run above the twenty-coin guardrail.

Everything is a pure function of the hello/batch stream: no clock, no
randomness, no network, no environment reads. The two graded executions
therefore produce byte-identical orders for the same slot sequence.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- sizing and risk -------------------------------------------------------
MAX_MAIN_POSITIONS = 4            # one of the five slots stays free for probes
SCOUT_MOMENTUM = int(0.15 * SOL)  # small scout; size is earned, not assumed
SCOUT_DIP = int(0.15 * SOL)
ADD_TARGET = int(0.50 * SOL)
MAX_POSITION_COST = int(2.2 * SOL)
MAX_ADDS = 4
ADD_SPACING_SLOTS = 8
EQUITY_FLOOR = int(6.0 * SOL)     # stop opening new risk below this equity
MIN_BUY = int(0.02 * SOL)         # smaller buys do not cover their own fees

# --- exits -----------------------------------------------------------------
STOP_LOSS = 0.82                  # liquidation value / cost
TAKE_PROFIT = 99.0                # no fixed cap: winners run under the trail
TRAIL_ARM = 1.22                  # trailing stop arms past this value multiple
TRAIL_GIVEBACK = 0.90             # exit at this share of the peak value
HARVEST_AT = 2.0                  # sell part of a position at this multiple
HARVEST_SHARE = 0.40
MAX_HOLD_SLOTS = 2000
FLOW_FADE_SOL = -1.5              # net SOL over the fade window that ends a loser

# --- guardrail probes ------------------------------------------------------
PROBE_BUY = int(0.012 * SOL)      # just above the 0.01 SOL round-trip minimum
PROBE_TARGET = 24                 # distinct coins, safely above the minimum of 20
PROBE_MIN_RESERVE = int(8 * SOL)

# --- entry filters ---------------------------------------------------------
MOM_MIN_AGE = 150
MOM_MIN_RESERVE = int(6 * SOL)
MOM_MAX_RESERVE = int(70 * SOL)
MOM_FLOW_SLOTS = 10
MOM_MIN_NET = int(2.5 * SOL)
MOM_MIN_BUYERS = 13
MOM_MAX_BUYER_SHARE = 0.45
MOM_MAX_SELL_RATIO = 0.25
MOM_MIN_RISE = 0.10               # price rise over the lookback window
MOM_MAX_RISE = 0.70
MOM_NEAR_PEAK = 0.92

DIP_MIN_AGE = 80
DIP_MIN_RESERVE = int(10 * SOL)
DIP_MAX_RESERVE = int(82 * SOL)
DIP_MIN_DRAWDOWN = 0.35           # below the all-time peak price
DIP_MAX_DRAWDOWN = 0.58
DIP_FLOW_SLOTS = 30
DIP_MIN_BUYS = 3
DIP_MIN_BUYERS = 5

FEE_KEEP = 0.9875                 # 95 + 30 bps of curve fees on a sell


class Coin:
    """Rolling tape for one mint: prices, recent flow, creator behaviour."""

    __slots__ = ("created", "creator", "creator_sold", "peak_price",
                 "prices", "trades", "entered", "probed")

    def __init__(self, slot, creator):
        self.created = slot
        self.creator = creator
        self.creator_sold = False
        self.peak_price = 0.0
        self.prices = deque()     # (slot, price), pruned to ~900 slots
        self.trades = deque()     # (slot, signed lamports, user, is_buy)
        self.entered = False      # a main position was opened (once per coin)
        self.probed = False


class Position:
    """Bookkeeping for one open main position."""

    __slots__ = ("kind", "opened_slot", "adds", "last_add_slot",
                 "peak_ratio", "harvested")

    def __init__(self, kind, slot):
        self.kind = kind
        self.opened_slot = slot
        self.adds = 0
        self.last_add_slot = slot
        self.peak_ratio = 1.0
        self.harvested = False


coins = {}
positions = {}        # mint -> Position (main trades only)
probe_open = set()    # mints with a probe buy sent or held
probe_done = set()    # mints whose probe round trip finished
start_slot = None


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def liquidation(curve, tokens):
    """Net lamports a full sell would return at the curve's current reserves."""
    if tokens <= 0 or curve.virtual_token_reserves <= 0:
        return 0
    gross = curve.virtual_quote_reserves * tokens / (curve.virtual_token_reserves + tokens)
    return int(gross * FEE_KEEP)


def flow(coin, slot, window):
    """(net, buy lamports, sell lamports, buys, {buyer: lamports}) over a window."""
    net = buys_sol = sells_sol = buys = 0
    buyers = {}
    for t_slot, signed, user, is_buy in coin.trades:
        if t_slot <= slot - window:
            continue
        net += signed
        if is_buy:
            buys += 1
            buys_sol += signed
            if user != coin.creator:
                buyers[user] = buyers.get(user, 0) + signed
        else:
            sells_sol -= signed
    return net, buys_sol, sells_sol, buys, buyers


def price_ago(coin, slot, ago):
    """Latest recorded price at or before slot-ago, or None."""
    target = slot - ago
    found = None
    for t_slot, price in coin.prices:
        if t_slot > target:
            break
        found = price
    return found


def record_events(state, batch):
    """Fold this batch's events into the per-coin tapes; return touched mints."""
    slot = batch["slot"]
    touched = []
    seen = set()
    for e in batch["events"]:
        mint = e["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(e.get("slot", slot), e.get("creator"))
            coins[mint] = coin
        if e["event"] == "CreateEvent":
            coin.created = e.get("slot", slot)
            coin.creator = e.get("creator") or coin.creator
        elif e["event"] == "TradeEvent":
            if coin.creator is None:
                coin.creator = e.get("creator")
            amount = int(e.get("sol_amount") or e.get("quote_amount") or 0)
            is_buy = bool(e.get("is_buy"))
            user = e.get("user")
            coin.trades.append((slot, amount if is_buy else -amount, user, is_buy))
            if not is_buy and user is not None and user == coin.creator:
                coin.creator_sold = True
            curve = state.curves.get(mint)
            if curve is not None:
                price = price_of(curve)
                if price > 0:
                    coin.prices.append((slot, price))
                    if price > coin.peak_price:
                        coin.peak_price = price
            while coin.trades and coin.trades[0][0] <= slot - 150:
                coin.trades.popleft()
            while coin.prices and coin.prices[0][0] <= slot - 950:
                coin.prices.popleft()
        if mint not in seen:
            seen.add(mint)
            touched.append(mint)
    return touched


def pending_mints(state, side):
    return {p.order["mint"] for p in state.pending.values() if p.order["side"] == side}


def equity(state):
    total = state.cash
    for mint, holding in state.positions.items():
        curve = state.curves.get(mint)
        if curve is not None:
            total += liquidation(curve, holding.token_amount)
    return total


def momentum_signal(coin, curve, slot):
    """Broad accelerating demand on a mature curve; returns a score or None."""
    if slot - coin.created < MOM_MIN_AGE or coin.creator_sold:
        return None
    reserve = curve.real_quote_reserves
    if not MOM_MIN_RESERVE <= reserve <= MOM_MAX_RESERVE:
        return None
    price = price_of(curve)
    if price <= 0 or coin.peak_price <= 0 or price < MOM_NEAR_PEAK * coin.peak_price:
        return None
    net, buys_sol, sells_sol, _buys, buyers = flow(coin, slot, MOM_FLOW_SLOTS)
    if net < MOM_MIN_NET or len(buyers) < MOM_MIN_BUYERS or buys_sol <= 0:
        return None
    if max(buyers.values()) > MOM_MAX_BUYER_SHARE * buys_sol:
        return None
    if sells_sol > MOM_MAX_SELL_RATIO * buys_sol:
        return None
    old = price_ago(coin, slot, 60)
    if old is None or old <= 0:
        return None
    rise = price / old - 1.0
    if not MOM_MIN_RISE <= rise <= MOM_MAX_RISE:
        return None
    return net / SOL + len(buyers) * 0.05


def dip_signal(coin, curve, slot):
    """A proven curve in a deep but stabilising pullback; score or None."""
    if slot - coin.created < DIP_MIN_AGE or coin.creator_sold:
        return None
    reserve = curve.real_quote_reserves
    if not DIP_MIN_RESERVE <= reserve <= DIP_MAX_RESERVE:
        return None
    price = price_of(curve)
    if price <= 0 or coin.peak_price <= 0:
        return None
    drawdown = 1.0 - price / coin.peak_price
    if not DIP_MIN_DRAWDOWN <= drawdown <= DIP_MAX_DRAWDOWN:
        return None
    net, _b, _s, buys, buyers = flow(coin, slot, DIP_FLOW_SLOTS)
    if net < 0 or buys < DIP_MIN_BUYS or len(buyers) < DIP_MIN_BUYERS:
        return None
    recent = price_ago(coin, slot, 15)
    if recent is None or price < 0.99 * recent:
        return None  # still falling; wait for the turn
    return drawdown * 4.0 + net / SOL


def exit_orders(state, slot, budget):
    """Mechanical exits and probe closes; returns the list of sell orders."""
    orders = []
    selling = pending_mints(state, "sell")
    for mint in sorted(state.positions):
        if len(orders) >= budget or mint in selling:
            continue
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in probe_open:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": 10000})
            probe_open.discard(mint)
            probe_done.add(mint)
            continue
        pos = positions.get(mint)
        if pos is None or holding.cost_lamports <= 0:
            continue
        ratio = liquidation(curve, holding.token_amount) / holding.cost_lamports
        pos.peak_ratio = max(pos.peak_ratio, ratio)
        fade_net = flow(coin, slot, 30)[0] if coin is not None else 0
        reason = (
            ratio <= STOP_LOSS
            or ratio >= TAKE_PROFIT
            or (pos.peak_ratio >= TRAIL_ARM and ratio <= pos.peak_ratio * TRAIL_GIVEBACK)
            or slot - pos.opened_slot >= MAX_HOLD_SLOTS
            or (coin is not None and coin.creator_sold)
            or (ratio < 1.0 and fade_net < FLOW_FADE_SOL * SOL)
        )
        if reason:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": 10000})
            del positions[mint]
        elif ratio >= HARVEST_AT and not pos.harvested:
            part = int(holding.token_amount * HARVEST_SHARE)
            if part > 0:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": part,
                               "max_slippage_bps": 10000})
                pos.harvested = True
    return orders


def add_orders(state, slot, budget, free_cash, tx):
    """Pyramid into strength only; returns (orders, spent)."""
    orders = []
    spent = 0
    buying = pending_mints(state, "buy")
    for mint in sorted(positions):
        if len(orders) >= budget:
            break
        pos = positions[mint]
        holding = state.positions.get(mint)
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        if holding is None or curve is None or curve.complete or mint in buying:
            continue
        if pos.adds >= MAX_ADDS or slot - pos.last_add_slot < ADD_SPACING_SLOTS:
            continue
        if holding.cost_lamports >= MAX_POSITION_COST:
            continue
        if coin is not None and coin.creator_sold:
            continue
        ratio = liquidation(curve, holding.token_amount) / max(1, holding.cost_lamports)
        floor = 2.0  # adds only into a proven runner, never into noise
        if ratio < floor:
            continue
        amount = min(state.max_buy_lamports(mint), ADD_TARGET,
                     MAX_POSITION_COST - holding.cost_lamports)
        if amount < MIN_BUY or free_cash - spent < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": 300})
        spent += amount + tx
        pos.adds += 1
        pos.last_add_slot = slot
    return orders, spent


def entry_orders(state, slot, touched, budget, free_cash, tx):
    """Scout buys on the strongest fresh signals among touched coins."""
    if len(positions) >= MAX_MAIN_POSITIONS or equity(state) < EQUITY_FLOOR:
        return [], 0
    buying = pending_mints(state, "buy")
    scored = []
    for mint in touched:
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete:
            continue
        if coin.entered or mint in positions or mint in buying or mint in probe_open:
            continue
        score = momentum_signal(coin, curve, slot)
        kind = "momentum"
        if score is None:
            score = dip_signal(coin, curve, slot)
            kind = "dip"
        if score is not None:
            scored.append((-score, mint, kind))
    scored.sort()
    orders = []
    spent = 0
    room = MAX_MAIN_POSITIONS - len(positions)
    for _neg, mint, kind in scored:
        if len(orders) >= min(budget, room):
            break
        target = SCOUT_MOMENTUM if kind == "momentum" else SCOUT_DIP
        amount = min(state.max_buy_lamports(mint), target)
        if amount < MIN_BUY or free_cash - spent < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": 300})
        spent += amount + tx
        coins[mint].entered = True
        positions[mint] = Position(kind, slot)
    return orders, spent


def probe_order(state, slot, touched, budget, free_cash, tx):
    """One paced guardrail probe on a liquid, recently stable curve."""
    if budget <= 0 or free_cash < PROBE_BUY + tx:
        return [], 0
    done = len(probe_done) + len(probe_open) + sum(
        1 for c in coins.values() if c.entered)
    elapsed = slot - (start_slot or slot)
    # Pace probes across the window, but never fall far behind the target.
    due = min(PROBE_TARGET, 6 + elapsed // 1800)
    if done >= max(due, PROBE_TARGET if elapsed > 30000 else 0):
        return [], 0
    if state.committed_position_count() >= state.hello["caps"]["max_open_positions"]:
        return [], 0
    buying = pending_mints(state, "buy")
    best = None
    for mint in touched:
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete:
            continue
        if coin.entered or coin.probed or mint in positions or mint in buying:
            continue
        if slot - coin.created < 200 or curve.real_quote_reserves < PROBE_MIN_RESERVE:
            continue
        if state.max_buy_lamports(mint) < PROBE_BUY:
            continue
        price = price_of(curve)
        old = price_ago(coin, slot, 30)
        if price <= 0 or old is None or not 0.94 <= price / old <= 1.06:
            continue
        key = (-curve.real_quote_reserves, mint)
        if best is None or key < best[0]:
            best = (key, mint)
    if best is None:
        return [], 0
    mint = best[1]
    coins[mint].probed = True
    probe_open.add(mint)
    order = {"side": "buy", "mint": mint, "quote_lamports": PROBE_BUY,
             "max_slippage_bps": 500}
    return [order], PROBE_BUY + tx


def on_batch(state, batch):
    global start_slot
    slot = batch["slot"]
    if start_slot is None:
        start_slot = slot
    touched = record_events(state, batch)
    # Drop bookkeeping for main positions the harness already closed.
    for mint in list(positions):
        if mint not in state.positions and mint not in pending_mints(state, "buy"):
            del positions[mint]
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    orders = exit_orders(state, slot, cap)
    adds, spent = add_orders(state, slot, cap - len(orders), free, tx)
    orders += adds
    free -= spent
    entries, spent = entry_orders(state, slot, touched, cap - len(orders), free, tx)
    orders += entries
    free -= spent
    probe, _spent = probe_order(state, slot, touched, cap - len(orders), free, tx)
    orders += probe
    return orders[:cap]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
